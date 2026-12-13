from __future__ import annotations

import os
from dataclasses import dataclass

from topbot.config import load_env_file

from . import REPO_ROOT

DEFAULT_SET_CODES = REPO_ROOT / "cards" / "data" / "set-codes.txt"
DEFAULT_PHASH_INDEX = REPO_ROOT / "cards" / "data" / "scryfall" / "phash.tsv"

TEXT_KEYS = {
    "db_path": "CARDS_DB_PATH",
    "bind": "CARDS_BIND",
    "token": "CARDS_TOKEN",
    "scryfall_base": "SCRYFALL_BASE",
    "user_agent": "USER_AGENT",
    "set_codes_path": "SET_CODES_PATH",
    "phash_index_path": "PHASH_INDEX_PATH",
    "log_level": "LOG_LEVEL",
    "log_format": "LOG_FORMAT",
    "log_file": "LOG_FILE",
}
INT_KEYS = {
    "port": "CARDS_PORT",
    "scan_stride": "SCAN_STRIDE",
    "catalog_ttl_s": "CATALOG_TTL_S",
    "sets_ttl_s": "SETS_TTL_S",
}
BOOL_KEYS = {
    "scryfall_enabled": "SCRYFALL_ENABLED",
    "scan_enabled": "SCAN_ENABLED",
}


@dataclass
class Settings:
    db_path: str = "./data/cards.sqlite3"
    bind: str = "127.0.0.1"
    port: int = 8090
    token: str = ""
    scryfall_enabled: bool = True
    scryfall_base: str = "https://api.scryfall.com"
    scryfall_proxy: str = ""
    user_agent: str = "cardsapi/0.1 (+contact)"
    scan_enabled: bool = True
    set_codes_path: str = str(DEFAULT_SET_CODES)
    phash_index_path: str = str(DEFAULT_PHASH_INDEX)
    scan_stride: int = 2
    catalog_ttl_s: int = 7 * 86400
    sets_ttl_s: int = 30 * 86400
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
        if "SCRYFALL_PROXY" in raw:
            settings.scryfall_proxy = raw["SCRYFALL_PROXY"].strip()
        for name, key in INT_KEYS.items():
            if raw.get(key):
                setattr(settings, name, int(raw[key]))
        for name, key in BOOL_KEYS.items():
            if raw.get(key):
                setattr(settings, name, raw[key] not in ("0", "false", "no"))
        if settings.scan_stride < 1:
            raise ValueError(f"SCAN_STRIDE must be >= 1, got {settings.scan_stride}")
        return settings

    def redacted(self) -> dict[str, object]:
        shown = dict(self.__dict__)
        if shown.get("token"):
            shown["token"] = "***"
        return shown
