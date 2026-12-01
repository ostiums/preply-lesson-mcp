from dataclasses import dataclass
import os
from pathlib import Path
import sys
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit, urlunsplit


class PreplyError(Exception):
    """An actionable failure suitable for an MCP response."""


@dataclass(frozen=True)
class Config:
    profile_dir: Path
    cache_dir: Path
    origin: str = "https://preply.com"
    channel: str = "chrome"
    headless: bool = True
    timeout_ms: int = 30_000

    @classmethod
    def from_env(cls) -> "Config":
        base = (Path.home() / "Library/Application Support/Preply MCP" if sys.platform == "darwin"
                else Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "preply-mcp")
        return cls(
            profile_dir=Path(os.environ.get("PREPLY_PROFILE_DIR", base / "chrome")).expanduser().absolute(),
            cache_dir=Path(os.environ.get("PREPLY_CACHE_DIR", base / "exports")).expanduser().absolute(),
            headless=os.environ.get("PREPLY_HEADLESS", "1") != "0",
        )

    @property
    def home_url(self) -> str:
        return self.origin + "/en/home"

    @property
    def lessons_url(self) -> str:
        return self.origin + "/en/learner-progress/english"

    def lesson_url(self, value: str) -> str:
        parsed = urlsplit(urljoin(self.origin + "/", value))
        origin = urlsplit(self.origin)
        decoded = unquote(parsed.path)
        parts = decoded.strip("/").split("/")
        valid = (parsed.scheme == origin.scheme and parsed.netloc == origin.netloc
                 and not parsed.username and not parsed.password and all(key == "source" for key, _ in parse_qsl(parsed.query, keep_blank_values=True))
                 and not parsed.fragment and "lesson-insights" in parts
                 and parts.index("lesson-insights") < len(parts) - 1
                 and all(part not in {".", "..", ""} for part in parts)
                 and "\\" not in decoded and "%" not in decoded)
        if not valid:
            raise PreplyError("Use a lesson-insights URL returned by list_lessons on https://preply.com.")
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path.rstrip("/"), "", ""))
