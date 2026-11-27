"""The Claude-powered reporting agent: a tool-use loop over a read-only SQL warehouse."""

from __future__ import annotations

import time
from typing import Any, Iterator

import anthropic

from app.agent.base import ConversationState, Event, build_final_turn
from app.agent.prompts import build_system_prompt
from app.agent.tools import TOOLS, ToolExecutor
from app.config import Settings
from app.db import Warehouse

FALLBACK_BETA = "server-side-fallback-2026-07-01"

STEP_LABELS = {
    "list_tables": "Listing tables",
    "describe_table": "Inspecting schema",
    "run_sql": "Running SQL",
    "present_results": "Preparing chart",
}


def _dump_block(block: Any) -> dict[str, Any]:
    """Convert an SDK content block back into request form, unchanged (thinking blocks included)."""
    if isinstance(block, dict):
        return block
    return block.model_dump(mode="json", exclude_none=True)


class ClaudeAgent:
    mode = "claude"

    def __init__(self, warehouse: Warehouse, settings: Settings, client: Any | None = None) -> None:
        self.warehouse = warehouse
        self.settings = settings
        self.model = settings.claude_model
        self.client = client or anthropic.Anthropic(api_key=settings.anthropic_api_key, max_retries=3)
        self._system_prompt: str | None = None

    @property
    def system_prompt(self) -> str:
        if self._system_prompt is None:
            self._system_prompt = build_system_prompt(self.warehouse)
        return self._system_prompt

    def _create(self, messages: list[dict[str, Any]], allow_tools: bool) -> Any:
        params: dict[str, Any] = {
            "model": self.model,
            "max_tokens": 16000,
            "system": self.system_prompt,
            "messages": messages,
            "tools": TOOLS,
            "tool_choice": {"type": "auto" if allow_tools else "none"},
            "thinking": {"type": "adaptive"},
            "output_config": {"effort": self.settings.claude_effort},
            # Automatic prompt caching: the system prompt + tools + earlier turns are reused across steps.
            "cache_control": {"type": "ephemeral"},
        }
        if self.settings.claude_fallbacks and self.settings.claude_fallbacks != "off":
            params["betas"] = [FALLBACK_BETA]
            params["fallbacks"] = self.settings.claude_fallbacks
        return self.client.beta.messages.create(**params)

    def run(self, question: str, conversation: ConversationState) -> Iterator[Event]:
        started = time.perf_counter()
        executor = ToolExecutor(self.warehouse, self.settings.rows_shown_to_model)
        messages: list[dict[str, Any]] = list(conversation.llm_messages) + [{"role": "user", "content": question}]
        steps: list[dict[str, Any]] = []
        answer = ""
        yield {"type": "status", "message": "Thinking about the question"}

        try:
            for step in range(self.settings.max_agent_steps):
                last_step = step == self.settings.max_agent_steps - 1
                response = self._create(messages, allow_tools=not last_step)
                messages.append({"role": "assistant", "content": [_dump_block(b) for b in response.content]})

                if response.stop_reason == "refusal":
                    answer = "I can't help with that request. Try asking about revenue, orders, customers or churn."
                    break
                if response.stop_reason == "pause_turn":
                    continue

                tool_uses = [b for b in response.content if getattr(b, "type", None) == "tool_use"]
                if not tool_uses:
                    answer = "\n\n".join(b.text for b in response.content if getattr(b, "type", None) == "text")
                    if response.stop_reason == "max_tokens":
                        answer += "\n\n_(Answer was cut short.)_"
                    break

                tool_results = []
                for tu in tool_uses:
                    args = dict(tu.input or {})
                    label = args.get("purpose") or STEP_LABELS.get(tu.name, tu.name)
                    yield {"type": "tool_call", "id": tu.id, "tool": tu.name, "label": label,
                           "sql": args.get("sql")}
                    outcome = executor.execute(tu.name, args)
                    step_info = {"tool": tu.name, "label": label, "ok": not outcome.is_error, **outcome.event}
                    steps.append({k: v for k, v in step_info.items() if k != "result"})
                    yield {"type": "tool_result", "id": tu.id, **step_info}
                    tool_results.append({"type": "tool_result", "tool_use_id": tu.id, "content": outcome.content,
                                         **({"is_error": True} if outcome.is_error else {})})
                # All results for one assistant turn go back in a single user message.
                messages.append({"role": "user", "content": tool_results})
            else:
                answer = answer or "I ran out of analysis steps before finishing. Try a more specific question."
        except anthropic.AuthenticationError:
            yield {"type": "error", "message": "The Anthropic API key was rejected. Check ANTHROPIC_API_KEY."}
            return
        except anthropic.RateLimitError:
            yield {"type": "error", "message": "Rate limited by the Anthropic API. Please retry in a moment."}
            return
        except anthropic.APIStatusError as exc:
            yield {"type": "error", "message": f"Anthropic API error ({exc.status_code}): {exc.message}"}
            return
        except anthropic.APIConnectionError:
            yield {"type": "error", "message": "Could not reach the Anthropic API. Check your network connection."}
            return

        # Only commit history once the turn completed, so the transcript stays append-only and valid.
        conversation.llm_messages = messages
        yield {"type": "answer", "text": answer}
        yield {"type": "final", "turn": build_final_turn(
            question=question, answer=answer, executor=executor, steps=steps, started=started,
            mode=self.mode, model=self.model)}
