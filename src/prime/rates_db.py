"""Локальная SQLite с курсами.

Ключ записи - день запроса и валюта, не дата из ответа ЦБ.
Иначе понедельник затер бы субботу, хотя это разные дни отчета.
Повторная вставка с тем же ключом не создает вторую строку.
"""

import sqlite3
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

from prime.cbr import Rate


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS fx_rates (
            on_date TEXT NOT NULL,
            currency TEXT NOT NULL,
            cbr_date TEXT NOT NULL,
            rub_per_unit TEXT NOT NULL,
            PRIMARY KEY (on_date, currency)
        );

        CREATE TABLE IF NOT EXISTS fx_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            logged_at TEXT NOT NULL,
            on_date TEXT NOT NULL,
            currency TEXT NOT NULL,
            attempt INTEGER,
            outcome TEXT NOT NULL,
            detail TEXT NOT NULL
        );
        """
    )
    return conn


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def write_log(conn, day: date, currency: str, attempt: int, outcome: str, detail: str) -> None:
    conn.execute(
        """
        INSERT INTO fx_log (logged_at, on_date, currency, attempt, outcome, detail)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (_now(), day.isoformat(), currency, attempt, outcome, detail),
    )
    conn.commit()


def saved_rates(conn, days: list[date], currency: str) -> dict[date, Rate]:
    if not days:
        return {}
    wanted = {day.isoformat() for day in days}
    rows = conn.execute(
        """
        SELECT on_date, currency, cbr_date, rub_per_unit
        FROM fx_rates
        WHERE currency = ?
        """,
        (currency,),
    ).fetchall()
    found = {}
    for row in rows:
        if row["on_date"] not in wanted:
            continue
        on_date = date.fromisoformat(row["on_date"])
        found[on_date] = Rate(
            on_date,
            row["currency"],
            date.fromisoformat(row["cbr_date"]),
            Decimal(row["rub_per_unit"]),
        )
    return found


def count_rates(conn, days: list[date], currency: str) -> int:
    return len(saved_rates(conn, days, currency))


def save_rate(conn, rate: Rate, *, overwrite: bool) -> None:
    if overwrite:
        sql = """
            INSERT INTO fx_rates (on_date, currency, cbr_date, rub_per_unit)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(on_date, currency) DO UPDATE SET
                cbr_date = excluded.cbr_date,
                rub_per_unit = excluded.rub_per_unit
        """
    else:
        sql = """
            INSERT INTO fx_rates (on_date, currency, cbr_date, rub_per_unit)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(on_date, currency) DO NOTHING
        """
    conn.execute(
        sql,
        (rate.on_date.isoformat(), rate.currency, rate.cbr_date.isoformat(), format(rate.rub_per_unit, "f")),
    )
    conn.commit()


def last_failure(conn, day: date, currency: str) -> str | None:
    row = conn.execute(
        """
        SELECT detail FROM fx_log
        WHERE on_date = ? AND currency = ? AND outcome = 'fail'
        ORDER BY id DESC
        LIMIT 1
        """,
        (day.isoformat(), currency),
    ).fetchone()
    if row is None:
        return None
    return row["detail"]
