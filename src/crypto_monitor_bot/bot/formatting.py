"""Russian user-facing formatting with no internal error details."""

from datetime import datetime
from decimal import Decimal, InvalidOperation


MAX_MESSAGE_LENGTH = 4096


def fmt_number(value: object, *, currency: str | None = None, percent: bool = False) -> str:
    if value is None or isinstance(value, bool):
        return "недоступно"
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return "недоступно"
    if not amount.is_finite():
        return "недоступно"
    # Keep meaningful digits for very small assets while trimming trailing zeroes.
    raw = format(amount, "f")
    if "." in raw:
        whole, fraction = raw.split(".")
        if abs(amount) >= Decimal("0.0001"):
            fraction = fraction[:8]
        fraction = fraction.rstrip("0")
        raw = whole + ("," + fraction if fraction else "")
    if "," in raw:
        whole, fraction = raw.split(",", 1)
    else:
        whole, fraction = raw, ""
    sign = "-" if whole.startswith("-") else ""
    digits = whole.lstrip("-")
    groups = []
    while digits:
        groups.append(digits[-3:])
        digits = digits[:-3]
    grouped = sign + " ".join(reversed(groups))
    text = grouped + ("," + fraction if fraction else "")
    if percent:
        return text + " %"
    return text + (" " + currency.upper() if currency else "")


def fmt_time(value: datetime | str | None) -> str:
    if value is None:
        return "недоступно"
    try:
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else value
        return timestamp.strftime("%d.%m.%Y %H:%M %Z").strip()
    except (TypeError, ValueError):
        return "недоступно"


def split_message(text: str, limit: int = MAX_MESSAGE_LENGTH) -> tuple[str, ...]:
    if limit < 1:
        raise ValueError("limit must be positive")
    if not text:
        return ("",)
    chunks = []
    while text:
        if len(text) <= limit:
            chunks.append(text)
            break
        boundary = text.rfind("\n", 0, limit + 1)
        if boundary <= 0:
            boundary = limit
        chunks.append(text[:boundary])
        text = text[boundary:].lstrip("\n")
    return tuple(chunks)


def fmt_change(value: object, *, calculated: bool = False) -> str:
    formatted = fmt_number(value, percent=True)
    return formatted + (" (расчёт по истории)" if calculated and formatted != "недоступно" else "")
