"""Сборка утреннего отчета: выручка за дни и курс рядом."""

import logging
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from prime.cbr import Rate, RateMiss, fetch_rate
from prime.rates_db import connect, count_rates, last_failure, save_rate, saved_rates, write_log
from prime.revenue import DayRow, revenue_clickhouse, revenue_postgres
from prime.week import Week

log = logging.getLogger("prime.report")


class StoreError(Exception):
    def __init__(self, store: str, reason: str):
        super().__init__(reason)
        self.store = store
        self.reason = reason


def query_store(store: str, start: datetime, end: datetime) -> list[DayRow]:
    from prime.config import redact

    try:
        if store == "postgres":
            return revenue_postgres(start, end)
        if store == "clickhouse":
            return revenue_clickhouse(start, end)
        raise RuntimeError(f"Неизвестное хранилище: {store}")
    except Exception as error:
        raise StoreError(store, redact(f"{type(error).__name__}: {error}")) from error


def ensure_rates(
    path: Path,
    days: list[date],
    currency: str,
    attempts_log: list,
    *,
    pause: float = 1.0,
) -> None:
    """Качаем только те дни, которых еще нет в локальной базе."""
    conn = connect(path)
    try:
        have = saved_rates(conn, days, currency)
        for day in days:
            if day in have:
                continue
            try:
                rate = fetch_rate(day, currency, pause=pause, attempts_log=attempts_log)
            except RateMiss as error:
                write_log(conn, day, currency, error.attempts, "fail", error.reason)
                log.warning("курс %s %s не загрузился: %s", day.isoformat(), currency, error.reason)
                continue
            save_rate(conn, rate, overwrite=False)
            write_log(conn, day, currency, 1, "ok", f"курс {rate.rub_per_unit} от {rate.cbr_date.isoformat()}")
    finally:
        conn.close()


def replace_rate(path: Path, rate: Rate) -> int:
    """Обновить один день. После этого строка по ключу по-прежнему одна."""
    conn = connect(path)
    try:
        save_rate(conn, rate, overwrite=True)
        write_log(conn, rate.on_date, rate.currency, 1, "refresh", f"курс {rate.rub_per_unit}")
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM fx_rates WHERE on_date = ? AND currency = ?",
            (rate.on_date.isoformat(), rate.currency),
        ).fetchone()
        return int(row["n"])
    finally:
        conn.close()


def _money(kopecks: int, rate: Decimal) -> str:
    rubles = Decimal(kopecks) / Decimal(100)
    amount = (rubles / rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"{amount:.2f}".replace(".", ",")


def _unit(rate: Decimal) -> str:
    text = format(rate, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text.replace(".", ",")


def report_lines(week: Week, rows: list[DayRow], path: Path) -> list[list[str]]:
    conn = connect(path)
    try:
        rates = saved_rates(conn, [row.day for row in rows], week.currency)
        lines = []
        for row in rows:
            rate = rates.get(row.day)
            if rate is None or rate.rub_per_unit <= 0:
                reason = last_failure(conn, row.day, week.currency) or "курса нет"
                lines.append(
                    [
                        row.day.isoformat(),
                        str(row.attempts),
                        str(row.successful),
                        str(row.revenue_kopecks),
                        week.currency,
                        "",
                        "",
                        "",
                        reason,
                    ]
                )
                continue
            note = ""
            if rate.cbr_date != row.day:
                note = f"курс от {rate.cbr_date.isoformat()}"
            lines.append(
                [
                    row.day.isoformat(),
                    str(row.attempts),
                    str(row.successful),
                    str(row.revenue_kopecks),
                    week.currency,
                    rate.cbr_date.isoformat(),
                    _unit(rate.rub_per_unit),
                    _money(row.revenue_kopecks, rate.rub_per_unit),
                    note,
                ]
            )
        return lines
    finally:
        conn.close()


HEADERS = [
    "день",
    "попытки",
    "успешные",
    "выручка_коп",
    "валюта",
    "дата_курса",
    "руб_за_1",
    "выручка_валюта",
    "пометка",
]


def format_table(headers: list[str], rows: list[list[str]]) -> str:
    head = "| " + " | ".join(headers) + " |"
    sep = "| " + " | ".join("---" for _ in headers) + " |"
    body = ["| " + " | ".join(row) + " |" for row in rows]
    return "\n".join([head, sep, *body])


def render_report(week: Week, rows: list[DayRow], path: Path, source: str, requests_made: int) -> str:
    lines = report_lines(week, rows, path)
    conn = connect(path)
    try:
        saved = count_rates(conn, [row.day for row in rows], week.currency)
    finally:
        conn.close()
    next_day = week.last + timedelta(days=1)
    text = "\n".join(
        [
            (
                f"Вариант {week.variant}. Дни {week.first.isoformat()} - {week.last.isoformat()}, "
                f"валюта {week.currency}."
            ),
            (
                f"Время UTC: с {week.first.isoformat()} 00:00 включительно "
                f"до {next_day.isoformat()} 00:00 не включая."
            ),
            f"Выручка: {source}.",
            "",
            format_table(HEADERS, lines),
            "",
            f"Запросов к ЦБ за этот запуск: {requests_made}.",
            f"Записей курса за эти дни и валюту: {saved}.",
        ]
    )
    return text


def mismatch_text(postgres: DayRow, clickhouse: DayRow) -> str:
    return "\n".join(
        [
            f"Расхождение за {postgres.day.isoformat()}. Сверку останавливаю.",
            (
                f"PostgreSQL: попытки {postgres.attempts}, успешные {postgres.successful}, "
                f"выручка_коп {postgres.revenue_kopecks}"
            ),
            (
                f"ClickHouse: попытки {clickhouse.attempts}, успешные {clickhouse.successful}, "
                f"выручка_коп {clickhouse.revenue_kopecks}"
            ),
        ]
    )


def kopecks_same(rows: list[DayRow], other: list[DayRow]) -> bool:
    return [(row.day, row.revenue_kopecks) for row in rows] == [
        (row.day, row.revenue_kopecks) for row in other
    ]
