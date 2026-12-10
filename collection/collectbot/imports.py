from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

from topbot.messages import plural

LIST_SPLIT = re.compile(r"[\n;]+")
BULLET = re.compile(r"^\s*(?:[-–—•*]|\(?\d+[.)])\s+")
COUNT_PREFIX = re.compile(r"^(\d+)\s*[xх×*]\s*(.+)$", re.I)
COUNT_SUFFIX = re.compile(r"^(.+?)\s*[xх×*]\s*(\d+)$", re.I)
COUNT_TAIL = re.compile(r"^(.+?)\s+(\d+)$")
MAX_ITEMS = 60
PAGE_SIZE = 8
SESSION_TTL_S = 6 * 3600

TARGETS = {"collection": "📦 Коллекция", "sale": "🏷 Продаю", "want": "⭐ Хочу"}


@dataclass(frozen=True, slots=True)
class Button:
    text: str
    data: str


@dataclass(frozen=True, slots=True)
class ImportItem:
    query: str
    count: int = 1
    identity: str | None = None
    name: str | None = None
    name_ru: str | None = None
    confidence: float = 0.0
    candidates: tuple[str, ...] = ()
    note: str = ""

    @property
    def resolved(self) -> bool:
        return bool(self.identity or self.name)

    @property
    def title(self) -> str:
        label = self.name_ru or self.name
        if label and self.identity:
            return f"{label} ({self.identity})"
        if label:
            return label
        if self.identity:
            return self.identity
        return self.query or "?"

    def with_count(self, count: int) -> "ImportItem":
        return ImportItem(query=self.query, count=count, identity=self.identity, name=self.name,
                          name_ru=self.name_ru, confidence=self.confidence,
                          candidates=self.candidates, note=self.note)

    def described(self, index: int) -> str:
        text = f"{index}. {self.title}"
        if self.count != 1:
            text += f" ×{self.count}"
        if self.note:
            text += f" — {self.note}"
        return text


@dataclass
class ImportSession:
    token: str
    user_id: int
    source: str
    items: list[ImportItem]
    created_at: float = field(default_factory=time.time)
    page: int = 0

    def __post_init__(self) -> None:
        self.items = list(self.items)[:MAX_ITEMS]

    @property
    def alive(self) -> bool:
        return time.time() - self.created_at < SESSION_TTL_S

    @property
    def pages(self) -> int:
        return max(1, (len(self.items) + PAGE_SIZE - 1) // PAGE_SIZE)

    @property
    def page_items(self) -> list[tuple[int, ImportItem]]:
        start = self.page * PAGE_SIZE
        return [(start + offset + 1, item)
                for offset, item in enumerate(self.items[start:start + PAGE_SIZE])]

    def item_at(self, index: int) -> ImportItem | None:
        if 1 <= index <= len(self.items):
            return self.items[index - 1]
        return None

    def replace(self, index: int, item: ImportItem) -> None:
        self.items[index - 1] = item

    def drop(self, index: int) -> ImportItem | None:
        if 1 <= index <= len(self.items):
            return self.items.pop(index - 1)
        return None

    def total_cards(self) -> int:
        return sum(item.count for item in self.items)


def parse_card_list(text: str) -> list[tuple[str, int]]:
    entries: list[tuple[str, int]] = []
    for chunk in LIST_SPLIT.split(text or ""):
        for part in chunk.replace("•", "\n").split("\n"):
            query, count = _parse_entry(BULLET.sub("", part))
            if not query:
                continue
            entries.append((query, count))
            if len(entries) >= MAX_ITEMS:
                return entries
    return entries


def _parse_entry(part: str) -> tuple[str, int]:
    text = part.strip().strip(",.")
    if not text:
        return "", 0
    match = COUNT_PREFIX.match(text)
    if match:
        count = int(match.group(1))
        return match.group(2).strip(), max(1, count)
    match = COUNT_SUFFIX.match(text)
    if match:
        count = int(match.group(2))
        return match.group(1).strip(), max(1, count)
    match = COUNT_TAIL.match(text)
    if match and match.group(2).isdigit():
        return match.group(1).strip(), max(1, int(match.group(2)))
    return text, 1


def summary_text(session: ImportSession) -> str:
    total = len(session.items)
    cards = session.total_cards()
    fixed = sum(1 for item in session.items if item.resolved)
    head = (f"Разобрал {total} {plural(total, 'строку', 'строки', 'строк')} "
            f"({cards} {plural(cards, 'карта', 'карты', 'карт')}) из {session.source}.")
    if fixed < total:
        head += (f"\nУточнить: {total - fixed} — тапни «Уточнить», "
                 "чтобы выбрать карту, или «Убрать», чтобы выкинуть строку.")
    return head


def import_text(session: ImportSession) -> str:
    lines = [summary_text(session)]
    lines.append("")
    for index, item in session.page_items:
        lines.append(item.described(index))
    if session.pages > 1:
        lines.append("")
        lines.append(f"Страница {session.page + 1} из {session.pages}")
    lines.append("")
    lines.append("Куда добавить:")
    return "\n".join(lines)


def import_buttons(session: ImportSession) -> list[list[Button]]:
    rows: list[list[Button]] = []
    for index, item in session.page_items:
        if item.resolved:
            rows.append([Button(f"Убрать {index}", f"imp:drop:{session.token}:{index}")])
        else:
            rows.append([
                Button(f"Уточнить {index}", f"imp:fix:{session.token}:{index}"),
                Button(f"Убрать {index}", f"imp:drop:{session.token}:{index}"),
            ])
    if not session.items:
        rows.append([Button("Отмена", f"imp:cancel:{session.token}")])
        return rows
    rows.append([Button(label, f"imp:add:{session.token}:{kind}")
                 for kind, label in TARGETS.items()])
    nav: list[Button] = []
    if session.page > 0:
        nav.append(Button("◀", f"imp:page:{session.token}:{session.page - 1}"))
    if session.page + 1 < session.pages:
        nav.append(Button("▶", f"imp:page:{session.token}:{session.page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([Button("Отмена", f"imp:cancel:{session.token}")])
    return rows


def result_text(target: str, added: int, entries: int, skipped: list[str]) -> str:
    label = TARGETS.get(target, target)
    parts = [f"{added} {plural(added, 'карта', 'карты', 'карт')}"]
    if entries:
        parts.append(f"{entries} {plural(entries, 'запись', 'записи', 'записей')}")
    text = f"Добавил в {label}: " + ", ".join(parts) + "."
    if skipped:
        text += ("\nНе добавил: " + ", ".join(skipped[:10])
                 + ("…" if len(skipped) > 10 else "")
                 + " — уточни печать и добавь командой.")
    return text
