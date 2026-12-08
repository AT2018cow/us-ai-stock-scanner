"""Local settings shared by session capture and reading-report export."""

import json
from dataclasses import dataclass
from pathlib import Path


SETTINGS_FILENAME = "session-settings.json"


@dataclass(frozen=True)
class SessionSettings:
    root: Path
    universe: Path
    symbols: tuple[str, ...] | None
    feed: str = "sip"
    delay_minutes: int = 20
    refresh_minutes: int = 5
    volume_history: Path | None = None
    replay_discovery_version: str = "v1"

    @property
    def report_root(self) -> Path:
        return self.root / "reports"


def load_session_settings(path: Path) -> SessionSettings:
    data = json.loads(path.read_bytes())
    keys = {"root", "universe", "symbols", "all_symbols", "feed", "delay_minutes", "refresh_minutes",
            "volume_history", "replay_discovery_version"}
    if not isinstance(data, dict) or data.keys() - keys:
        raise ValueError("session settings must be a JSON object with known fields")

    def local_path(name: str, default=None) -> Path:
        value = data.get(name, default)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"session settings require a path for {name}")
        return (path.parent / value).resolve()

    names = data.get("symbols")
    all_symbols = data.get("all_symbols", False)
    if (type(all_symbols) is not bool or all_symbols == ("symbols" in data)
            or not all_symbols and (not isinstance(names, list) or not names
                                    or any(not isinstance(name, str) or not name.strip() or "," in name for name in names))):
        raise ValueError("session settings require symbols or all_symbols: true")
    feed = data.get("feed", "sip")
    delay = data.get("delay_minutes", 20)
    refresh = data.get("refresh_minutes", 5)
    version = data.get("replay_discovery_version", "v1")
    if (feed not in ("sip", "boats") or type(delay) is not int or not 0 <= delay <= 1440
            or type(refresh) is not int or not 5 <= refresh <= 1440 or refresh % 5):
        raise ValueError("invalid session feed, delay or five-minute refresh interval")
    if version not in ("v1", "v2"):
        raise ValueError("replay_discovery_version must be v1 or v2")
    return SessionSettings(local_path("root", "session_operations"), local_path("universe"),
                           None if all_symbols else tuple(name.strip().upper() for name in names),
                           feed, delay, refresh, local_path("volume_history") if "volume_history" in data else None,
                           version)


def saved_replay_version(output_root: Path) -> str:
    try:
        return load_session_settings(output_root / SETTINGS_FILENAME).replay_discovery_version
    except FileNotFoundError:
        return "v1"
