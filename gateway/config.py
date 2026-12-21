import os
from dataclasses import dataclass, field


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default).strip() or default


@dataclass
class Settings:
    shared_token: str = field(default_factory=lambda: _env("MIMIR_SHARED_TOKEN", "dev-mimir-token-change-me"))
    # The brain's own token: tools only, and a few of them need his Discord tap
    # (app.py NEEDS_TAP). Bash in the brain can see it; it can't see the shared one.
    brain_token: str = field(default_factory=lambda: os.environ.get("MIMIR_BRAIN_TOKEN", "").strip())
    windows_agent_url: str = field(default_factory=lambda: _env("MIMIR_WINDOWS_AGENT_URL", "http://127.0.0.1:8765"))
    db_path: str = field(default_factory=lambda: _env("MIMIR_DB_PATH", os.path.join(os.path.dirname(__file__), "data", "mimir.db")))
    phone_tool_timeout: float = 30.0
    brain_url: str = field(default_factory=lambda: _env("MIMIR_BRAIN_URL", "http://127.0.0.1:4096"))
    brain_password: str = field(default_factory=lambda: os.environ.get("OPENCODE_SERVER_PASSWORD", "").strip())
    brain_dir: str = field(
        default_factory=lambda: _env(
            "MIMIR_BRAIN_DIR",
            os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "brain"),
        )
    )
    brain_agent: str = field(default_factory=lambda: _env("MIMIR_BRAIN_AGENT", "mimir"))
    brain_timeout: float = 300.0
    # "claude" = Claude Code on his Claude subscription, opencode/DeepSeek as fallback.
    brain_engine: str = field(default_factory=lambda: _env("MIMIR_BRAIN_ENGINE", "opencode"))
    claude_bin: str = field(default_factory=lambda: _env("MIMIR_CLAUDE_BIN", os.path.expanduser("~/.local/bin/claude")))
    claude_model: str = field(default_factory=lambda: _env("MIMIR_CLAUDE_MODEL", "sonnet"))
    # The PC's voice server (voice/voice_server.py). Empty disables voice.
    voice_url: str = field(default_factory=lambda: os.environ.get("MIMIR_VOICE_URL", "").strip())
    discord_token: str = field(default_factory=lambda: os.environ.get("DISCORD_BOT_TOKEN", "").strip())
    # The PC's network cards, comma-separated, for Wake-on-LAN (pc.wake).
    pc_macs: str = field(default_factory=lambda: os.environ.get("MIMIR_PC_MACS", "").strip())


settings = Settings()
