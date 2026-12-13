"""Telegram-бот коллекций MTG: медиа на входе, CRUD коллекции на выходе.

Данные карт и распознавание живут в отдельном сервисе `api/` (пакет
`cardsapi`); бот работает с ним по HTTP (`CARDS_API_URL`) или, если адрес не
задан, с локальной карточной БД через тот же интерфейс. Соседние пакеты
добавляются в `sys.path` здесь, чтобы бот и тесты запускались из любого cwd.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
AUCTIONS_PYTHON = REPO_ROOT / "auctions"
CARDS_PYTHON = REPO_ROOT / "cards" / "python"
API_PYTHON = REPO_ROOT / "api"


def _ensure_importable(name: str, path: Path) -> None:
    if importlib.util.find_spec(name) is None:
        sys.path.insert(0, str(path))


_ensure_importable("topbot", AUCTIONS_PYTHON)
_ensure_importable("cardscan", CARDS_PYTHON)
_ensure_importable("cardsapi", API_PYTHON)
