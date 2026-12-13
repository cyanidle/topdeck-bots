"""topbot — аукцион-бот TOPDeck.ru.

Карточные данные (каталог, вишлист, коллекция) живут в отдельном сервисе
`api/` (пакет `cardsapi`); путь к нему добавляется в `sys.path` здесь, чтобы
бот и тесты запускались из любого cwd.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
API_PYTHON = REPO_ROOT / "api"


def _ensure_importable(name: str, path: Path) -> None:
    if importlib.util.find_spec(name) is None:
        sys.path.insert(0, str(path))


_ensure_importable("cardsapi", API_PYTHON)

__all__ = ["config", "db", "matching", "messages", "notifier", "poller", "windows"]
__version__ = "0.1.0"
