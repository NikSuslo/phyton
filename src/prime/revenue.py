"""Дневная выручка из PostgreSQL и ClickHouse.

Считаем в базе, в Python приезжают уже семь строк (или меньше, если день пустой).
Деньги в копейках, чтобы две базы сравнивались целыми числами, а не float.
"""

from dataclasses import dataclass
from datetime import date, datetime, timezone

PG_SQL = """
SELECT
    (paid_at AT TIME ZONE 'UTC')::date AS day,
    COUNT(*)::bigint AS attempts,
    COUNT(*) FILTER (WHERE status = 'success')::bigint AS successful,
    COALESCE(
        ROUND(SUM(amount) FILTER (WHERE status = 'success') * 100),
        0
    )::bigint AS revenue_kopecks
FROM prime.payments
WHERE paid_at >= :start
  AND paid_at < :end
GROUP BY 1
ORDER BY 1
"""

# Границы передаем строками и разбираем на сервере. В текст SQL они не вклеиваются.
CH_SQL = """
SELECT
    toDate(toTimeZone(paid_at, 'UTC')) AS day,
    toInt64(count()) AS attempts,
    toInt64(countIf(status = 'success')) AS successful,
    toInt64(round(ifNull(sumIf(amount, status = 'success'), 0) * 100)) AS revenue_kopecks
FROM prime.payments
WHERE paid_at >= toDateTime64({start:String}, 6, 'UTC')
  AND paid_at < toDateTime64({end:String}, 6, 'UTC')
GROUP BY day
ORDER BY day
"""

PING_SQL = "SELECT paid_at, status, amount FROM prime.payments LIMIT 1"


@dataclass(frozen=True)
class DayRow:
    day: date
    attempts: int
    successful: int
    revenue_kopecks: int


def align(rows: list[DayRow], days: list[date]) -> list[DayRow]:
    """Пустой день становится нулями, порядок дней как в неделе."""
    found = {row.day: row for row in rows}
    empty = DayRow
    return [found.get(day, empty(day, 0, 0, 0)) for day in days]


def first_mismatch(left: list[DayRow], right: list[DayRow]) -> tuple[DayRow, DayRow] | None:
    for one, other in zip(left, right, strict=True):
        if (one.attempts, one.successful, one.revenue_kopecks) != (
            other.attempts,
            other.successful,
            other.revenue_kopecks,
        ):
            return one, other
    return None


def _as_date(value) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def _stamp(moment: datetime) -> str:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def revenue_postgres(start: datetime, end: datetime) -> list[DayRow]:
    from sqlalchemy import text

    from prime.config import get_engine

    with get_engine().connect() as conn:
        result = conn.execute(text(PG_SQL), {"start": start, "end": end})
        return [
            DayRow(_as_date(day), int(attempts), int(successful), int(kopecks))
            for day, attempts, successful, kopecks in result
        ]


def revenue_clickhouse(start: datetime, end: datetime) -> list[DayRow]:
    from prime.config import clickhouse_client

    client = clickhouse_client()
    try:
        result = client.query(
            CH_SQL,
            parameters={"start": _stamp(start), "end": _stamp(end)},
            query_tz="UTC",
        )
    finally:
        client.close()
    rows = []
    for day, attempts, successful, kopecks in result.result_rows:
        rows.append(DayRow(_as_date(day), int(attempts), int(successful), int(kopecks)))
    return rows


def ping_postgres() -> tuple:
    from sqlalchemy import text

    from prime.config import get_engine

    with get_engine().connect() as conn:
        return conn.execute(text(PING_SQL)).one()


def ping_clickhouse() -> tuple:
    from prime.config import clickhouse_client

    client = clickhouse_client()
    try:
        result = client.query(PING_SQL)
    finally:
        client.close()
    return result.result_rows[0]
