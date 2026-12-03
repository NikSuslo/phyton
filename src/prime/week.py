"""Неделя варианта. Формула та же, что в SQL из задания ДЗ-4.

first = 2025-04-07 + (variant - 1)
last  = 2025-04-07 + (variant + 5)
валюта: USD, CNY, JPY по кругу, с первого варианта.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

BASE = date(2025, 4, 7)
CURRENCIES = ("USD", "CNY", "JPY")


@dataclass(frozen=True)
class Week:
    variant: int
    first: date
    last: date
    currency: str

    def days(self) -> list[date]:
        count = (self.last - self.first).days + 1
        return [self.first + timedelta(days=offset) for offset in range(count)]


def week_for(variant: int) -> Week:
    if variant < 1:
        raise ValueError("Номер варианта начинается с 1.")
    return Week(
        variant=variant,
        first=BASE + timedelta(days=variant - 1),
        last=BASE + timedelta(days=variant + 5),
        currency=CURRENCIES[(variant - 1) % 3],
    )


def bounds(first: date, last: date) -> tuple[datetime, datetime]:
    """Полночь first включительно, полночь следующего за last дня не включая. UTC."""
    start = datetime(first.year, first.month, first.day, tzinfo=timezone.utc)
    end = datetime(last.year, last.month, last.day, tzinfo=timezone.utc) + timedelta(days=1)
    return start, end


def period_ending(last: date, n_days: int) -> tuple[date, date]:
    """n_days подряд, последний день равен last. Возвращает first и last включительно."""
    if n_days < 1:
        raise ValueError("Длина периода должна быть больше нуля.")
    return last - timedelta(days=n_days - 1), last


def read_variant_number() -> int:
    """Номер из prime.hw3_variants для текущего логина."""
    from sqlalchemy import text

    from prime.config import get_engine

    with get_engine().connect() as conn:
        value = conn.execute(
            text("SELECT variant::int FROM prime.hw3_variants WHERE login = current_user")
        ).scalar()
    if value is None:
        raise RuntimeError("В prime.hw3_variants нет строки для текущего логина.")
    return int(value)
