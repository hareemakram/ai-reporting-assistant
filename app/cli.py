"""Terminal interface: python -m app.cli "What was revenue last month?"  (or no args for a REPL)."""

from __future__ import annotations

import sys
from types import SimpleNamespace

from app.main import services


def _table(result: dict, limit: int = 15) -> str:
    cols = result["columns"]
    rows = [["" if v is None else (f"{v:,.4f}" if isinstance(v, float) and abs(v) < 1 else f"{v:,.2f}" if isinstance(v, float) else str(v)) for v in r]
            for r in result["rows"][:limit]]
    widths = [max(len(c), *(len(r[i]) for r in rows)) if rows else len(c) for i, c in enumerate(cols)]
    line = lambda vals: "  ".join(v.ljust(w) for v, w in zip(vals, widths))  # noqa: E731
    out = [line(cols), line(["-" * w for w in widths])] + [line(r) for r in rows]
    if result["row_count"] > limit:
        out.append(f"... {result['row_count'] - limit} more rows")
    return "\n".join(out)


def ask(question: str, conv: SimpleNamespace) -> None:
    for event in services().agent.run(question, conv):
        if event["type"] == "tool_call":
            print(f"  · {event['label']}", file=sys.stderr)
        elif event["type"] == "error":
            print(f"Error: {event['message']}")
        elif event["type"] == "final":
            turn = event["turn"]
            print("\n" + turn["answer"].replace("**", "") + "\n")
            if turn["sql"]:
                print("SQL:\n" + turn["sql"] + "\n")
            if turn["result"]:
                print(_table(turn["result"]) + "\n")


def main() -> None:
    svc = services()
    conv = SimpleNamespace(id="cli", llm_messages=[], turns=[])
    print(f"AI Reporting Assistant ({svc.agent.mode} mode, model: {svc.agent.model})", file=sys.stderr)
    if len(sys.argv) > 1:
        ask(" ".join(sys.argv[1:]), conv)
        return
    print("Ask a question about the KPIs (Ctrl+D to quit).", file=sys.stderr)
    while True:
        try:
            q = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if q:
            ask(q, conv)


if __name__ == "__main__":
    main()
