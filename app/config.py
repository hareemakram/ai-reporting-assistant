"""Runtime configuration, read from environment variables (and an optional .env file)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    """Minimal .env loader so the project has no extra dependency for it."""
    if not path.exists():
        return
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv(ROOT_DIR / ".env")


def _bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    # Where the KPI warehouse (read-only for the agent) and app state live.
    db_path: Path = field(default_factory=lambda: Path(os.getenv("KPI_DB_PATH", ROOT_DIR / "data" / "kpis.db")))
    state_db_path: Path = field(
        default_factory=lambda: Path(os.getenv("STATE_DB_PATH", ROOT_DIR / "data" / "app_state.db"))
    )

    # "auto" uses Claude when an API key is configured, otherwise the offline engine.
    agent_mode: str = field(default_factory=lambda: os.getenv("AGENT_MODE", "auto").lower())
    anthropic_api_key: str | None = field(default_factory=lambda: os.getenv("ANTHROPIC_API_KEY") or None)
    claude_model: str = field(default_factory=lambda: os.getenv("CLAUDE_MODEL", "claude-opus-5-5"))
    claude_effort: str = field(default_factory=lambda: os.getenv("CLAUDE_EFFORT", "medium"))
    # Server-side refusal fallbacks ("default" lets the API pick; "off" disables).
    claude_fallbacks: str = field(default_factory=lambda: os.getenv("CLAUDE_FALLBACKS", "default"))
    max_agent_steps: int = field(default_factory=lambda: int(os.getenv("MAX_AGENT_STEPS", "10")))

    # SQL safety limits.
    sql_timeout_seconds: float = field(default_factory=lambda: float(os.getenv("SQL_TIMEOUT_SECONDS", "5")))
    max_result_rows: int = field(default_factory=lambda: int(os.getenv("MAX_RESULT_ROWS", "5000")))
    rows_shown_to_model: int = field(default_factory=lambda: int(os.getenv("ROWS_SHOWN_TO_MODEL", "60")))

    auto_seed: bool = field(default_factory=lambda: _bool("AUTO_SEED", True))

    @property
    def resolved_mode(self) -> str:
        if self.agent_mode in {"claude", "mock"}:
            return self.agent_mode
        return "claude" if self.anthropic_api_key else "mock"


def get_settings() -> Settings:
    return Settings()
