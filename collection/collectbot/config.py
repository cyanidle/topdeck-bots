from __future__ import annotations

import os
from dataclasses import dataclass

from topbot.config import load_env_file

from . import REPO_ROOT

TEXT_KEYS = {
    "bot_token": "BOT_TOKEN",
    "user_agent": "USER_AGENT",
    "cards_api_url": "CARDS_API_URL",
    "cards_api_token": "CARDS_API_TOKEN",
    "cards_db_path": "CARDS_DB_PATH",
    "scryfall_base": "SCRYFALL_BASE",
    "log_level": "LOG_LEVEL",
    "log_format": "LOG_FORMAT",
    "log_file": "LOG_FILE",
}


@dataclass
class Settings:
    bot_token: str = ""
    telegram_proxy: str = "http://127.0.0.1:1081"
    cards_api_url: str = ""
    cards_api_token: str = ""
    cards_db_path: str = str(REPO_ROOT / "api" / "data" / "cards.sqlite3")
    scryfall_enabled: bool = True
    scryfall_base: str = "https://api.scryfall.com"
    scryfall_proxy: str = "http://127.0.0.1:1081"
    user_agent: str = "collectbot/0.1 (+contact)"
    media_max_mb: int = 20
    scan_stride: int = 2
    log_level: str = "INFO"
    log_format: str = "text"
    log_file: str = ""

    @classmethod
    def from_env(cls, env_file: str = ".env", environ: dict[str, str] | None = None) -> "Settings":
        raw = load_env_file(env_file)
        raw.update(os.environ if environ is None else environ)
        settings = cls()
        for name, key in TEXT_KEYS.items():
            if raw.get(key):
                setattr(settings, name, raw[key])
        for name in ("telegram_proxy", "scryfall_proxy"):
            key = name.upper()
            if key in raw:
                setattr(settings, name, raw[key].strip())
        if raw.get("SCRYFALL_ENABLED"):
            settings.scryfall_enabled = raw["SCRYFALL_ENABLED"] not in ("0", "false", "no")
        if raw.get("MEDIA_MAX_MB"):
            settings.media_max_mb = int(raw["MEDIA_MAX_MB"])
        if raw.get("SCAN_STRIDE"):
            settings.scan_stride = int(raw["SCAN_STRIDE"])
            if settings.scan_stride < 1:
                raise ValueError(f"SCAN_STRIDE must be >= 1, got {settings.scan_stride}")
        return settings

    @property
    def remote(self) -> bool:
        return bool(self.cards_api_url)

    def source(self) -> str:
        return self.cards_api_url or f"local {self.cards_db_path}"

    def redacted(self) -> dict[str, object]:
        shown = dict(self.__dict__)
        for name in ("bot_token", "cards_api_token"):
            if shown.get(name):
                shown[name] = "***"
        return shown
