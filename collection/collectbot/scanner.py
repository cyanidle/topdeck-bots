from __future__ import annotations

import logging

from cardsapi.db import normalize_number

from .models import ScanCard

log = logging.getLogger(__name__)

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".tif", ".tiff"}
VIDEO_SUFFIXES = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm"}
SCAN_RESULT_LIMIT = 60


def report_cards(report: dict) -> list[ScanCard]:
    cards: list[ScanCard] = []
    for item in report.get("cards", []):
        cards.append(ScanCard(
            identity=str(item.get("identity") or ""),
            set_code=str(item.get("set") or "").upper(),
            number=normalize_number(str(item.get("collector_number") or "")),
            name=item.get("name"),
            identified_by=item.get("identified_by"),
            confidence=float(item.get("confidence") or 0.0),
        ))
    return cards
