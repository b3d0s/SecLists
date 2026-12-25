import os
from pathlib import Path

from .errors import SocialError


def home() -> Path:
    path = Path(os.environ.get("SOCIAL_MCP_HOME") or Path.home() / ".social-mcp")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def load_env() -> None:
    """Load <home>/.env. Variables that are already set win."""
    path = home() / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def get(name: str, default: str = "") -> str:
    return os.environ.get(name) or default


def require(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise SocialError(f"{name} is not set. Add it to {home() / '.env'} (see .env.example).")
    return value
