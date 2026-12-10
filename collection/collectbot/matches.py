from __future__ import annotations

from urllib.parse import quote

from topbot.messages import plural

from .models import MatchGroup, MatchedCard, SaleCard

DM_TEXT_LIMIT = 600
MATCH_CARDS_LIMIT = 10
SALE_NOTE = ("Добавить: /sell TMT:67 (или /sell TMT:67 3) или пришли карты — "
             "спрошу, в какой список их положить.")
WANT_NOTE = "Добавить: /want Lightning Bolt (можно часть названия, в том числе по-русски)."


def card_title(name: str | None, identity: str, count: int | None = None) -> str:
    base = f"{name} ({identity})" if name and identity else (name or identity)
    return f"{base} ×{count}" if count is not None else base


def sale_label(entry: SaleCard) -> str:
    return card_title(entry.display_name, entry.identity, entry.count)


def match_card_title(card: MatchedCard) -> str:
    return card_title(card.display_name, card.identity, card.count)


def seller_label(group: MatchGroup) -> str:
    if group.username:
        return f"@{group.username}"
    return group.first_name or "трейдер"


def ignore_button_text(group: MatchGroup) -> str:
    return f"Не интересно ({group.count})"


def match_lines(group: MatchGroup, limit: int = MATCH_CARDS_LIMIT) -> list[str]:
    lines = [f"• {match_card_title(card)}" for card in group.cards[:limit]]
    hidden = len(group.cards) - limit
    if hidden > 0:
        lines.append(f"…и ещё {hidden} {plural(hidden, 'карта', 'карты', 'карт')}")
    return lines


def match_text(group: MatchGroup) -> str:
    count = group.count
    header = (f"{seller_label(group)} — {count} "
              f"{plural(count, 'карта', 'карты', 'карт')} из твоего вишлиста")
    return "\n".join([header, *match_lines(group)])


def dm_text(group: MatchGroup, limit: int = MATCH_CARDS_LIMIT) -> str:
    lines = ["Привет! Видел в боте, что у тебя есть карты из моего вишлиста:"]
    for card in group.cards[:limit]:
        lines.append(f"— {match_card_title(card)}")
    hidden = len(group.cards) - limit
    if hidden > 0:
        lines.append(f"— и ещё {hidden} {plural(hidden, 'карта', 'карты', 'карт')}")
    lines.append("Можно купить или обменять?")
    text = "\n".join(lines)
    return text if len(text) <= DM_TEXT_LIMIT else text[:DM_TEXT_LIMIT - 1].rstrip() + "…"


def dm_link(username: str, text: str) -> str:
    return f"https://t.me/{username.lstrip('@')}?text={quote(text, safe='')}"


def relay_text(buyer_label: str, group: MatchGroup) -> str:
    count = group.count
    header = (f"{buyer_label} ищет у тебя {count} "
              f"{plural(count, 'карту', 'карты', 'карт')} из вишлиста:")
    return "\n".join([header, *match_lines(group),
                      "Ответь на это сообщение — бот перешлёт ответ покупателю."])
