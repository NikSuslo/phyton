"""Команды утреннего отчета и сравнения баз."""

import logging
import platform
import sys
from datetime import date, timedelta

from prime.config import clickhouse_where, postgres_where, rates_db_path, redact
from prime.report import (
    StoreError,
    ensure_rates,
    mismatch_text,
    query_store,
    render_report,
)
from prime.revenue import align, first_mismatch
from prime.week import bounds, period_ending, read_variant_number, week_for


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("clickhouse_connect").setLevel(logging.WARNING)


def _now() -> str:
    from datetime import datetime

    return datetime.now().replace(microsecond=0).strftime("%Y-%m-%d %H:%M:%S")


NAMES = {"postgres": "PostgreSQL", "clickhouse": "ClickHouse"}


def _week(variant: int | None):
    number = variant if variant is not None else read_variant_number()
    return week_for(number)


def _day(text: str | None, fallback: date) -> date:
    if not text:
        return fallback
    return date.fromisoformat(text)


def cmd_ping(_args) -> int:
    from prime.revenue import ping_clickhouse, ping_postgres

    for name, fetch in (("PostgreSQL", ping_postgres), ("ClickHouse", ping_clickhouse)):
        try:
            paid_at, status, amount = fetch()
        except Exception as error:
            print(f"{_now()} {name} не ответил: {redact(f'{type(error).__name__}: {error}')}")
            return 1
        print(f"{name}: paid_at={paid_at}, status={status}, amount={amount}")
    return 0


def cmd_report(args) -> int:
    week = _week(args.variant)
    start, end = bounds(week.first, week.last)
    got = {}
    failed = False
    for store in ("postgres", "clickhouse"):
        try:
            got[store] = query_store(store, start, end)
        except StoreError as error:
            failed = True
            print(f"{_now()} {NAMES[store]} не ответил: {error.reason}")

    if not got:
        return 1

    days = week.days()
    if "postgres" in got and "clickhouse" in got:
        postgres_rows = align(got["postgres"], days)
        clickhouse_rows = align(got["clickhouse"], days)
        bad = first_mismatch(postgres_rows, clickhouse_rows)
        if bad is not None:
            print(mismatch_text(bad[0], bad[1]))
            return 1
        rows = postgres_rows
        source = "PostgreSQL, сверено с ClickHouse, расхождений нет"
    else:
        store, raw = next(iter(got.items()))
        rows = align(raw, days)
        source = f"только {NAMES[store]}, вторая база не ответила, сверки нет"

    attempts: list = []
    path = rates_db_path(args.db)
    ensure_rates(path, days, week.currency, attempts, pause=1)
    print(render_report(week, rows, path, source, len(attempts)))
    return 1 if failed else 0


def _print_bench(results: list[dict]) -> None:
    print("| хранилище | время повторов, мс | медиана, мс | пик памяти, МиБ |")
    print("| --- | --- | --- | --- |")
    names = {"postgres": "PostgreSQL", "clickhouse": "ClickHouse"}
    for item in results:
        repeats = ", ".join(str(value) for value in item["repeats_ms"])
        print(
            f"| {names[item['store']]} | {repeats} | {item['median_ms']} | {item['peak_mib']} |"
        )


def _where(first: date, last: date) -> None:
    print()
    print(f"Период: {first.isoformat()} - {last.isoformat()}, время платежа по UTC.")
    print(f"Python запускал на своем компьютере ({platform.system()}).")
    print(f"PostgreSQL: {postgres_where()}. ClickHouse: {clickhouse_where()}, TLS.")
    print("Время - от отправки SQL до всех строк в Python. Перед повторами один такой же запрос, он не в таблице.")
    print("Память - пик процесса Python вместе с драйвером за все время его работы. По ней не видно, сколько съел сервер.")


def cmd_compare(args) -> int:
    from prime.bench import run_measured

    week = _week(args.variant)
    start_dt, end_dt = bounds(week.first, week.last)
    postgres_rows = align(query_store("postgres", start_dt, end_dt), week.days())
    clickhouse_rows = align(query_store("clickhouse", start_dt, end_dt), week.days())
    bad = first_mismatch(postgres_rows, clickhouse_rows)
    if bad is not None:
        print(mismatch_text(bad[0], bad[1]))
        return 1
    print(
        f"Сверка за {week.first.isoformat()} - {week.last.isoformat()} сошлась, "
        f"строк с данными: {sum(1 for row in postgres_rows if row.attempts)}."
    )
    end = (week.last + timedelta(days=1)).isoformat()
    results = [
        run_measured(store, week.first.isoformat(), end, args.repeats, week.variant)
        for store in ("postgres", "clickhouse")
    ]
    print()
    _print_bench(results)
    _where(week.first, week.last)
    return 0


def cmd_volumes(args) -> int:
    from prime.bench import run_measured

    week = _week(args.variant)
    lengths = [int(item) for item in args.lengths.split(",") if item.strip()]
    print(
        f"Те же запросы, разная длина. Все периоды кончаются {week.last.isoformat()}, "
        f"повторов: {args.repeats}."
    )
    print("Сначала сверяю суммы двух баз, потом меряю в отдельных процессах.")
    print()
    print("| дней | строки | PG медиана, мс | CH медиана, мс | разброс PG, мс | разброс CH, мс | PG МиБ | CH МиБ |")
    print("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for n_days in lengths:
        first, last = period_ending(week.last, n_days)
        days = [first + timedelta(days=offset) for offset in range(n_days)]
        start_dt, end_dt = bounds(first, last)
        try:
            postgres_rows = align(query_store("postgres", start_dt, end_dt), days)
            clickhouse_rows = align(query_store("clickhouse", start_dt, end_dt), days)
        except StoreError as error:
            print(f"{_now()} {n_days} дней, {NAMES[error.store]} не ответил: {error.reason}")
            return 1
        bad = first_mismatch(postgres_rows, clickhouse_rows)
        if bad is not None:
            print(mismatch_text(bad[0], bad[1]))
            return 1
        end = (last + timedelta(days=1)).isoformat()
        measured = [
            run_measured(store, first.isoformat(), end, args.repeats, week.variant)
            for store in ("postgres", "clickhouse")
        ]
        by_store = {item["store"]: item for item in measured}
        pg = by_store["postgres"]
        ch = by_store["clickhouse"]
        filled = sum(1 for row in postgres_rows if row.attempts)
        print(
            f"| {n_days} | {filled} | {pg['median_ms']} | {ch['median_ms']} | "
            f"{pg['spread_ms']} | {ch['spread_ms']} | {pg['peak_mib']} | {ch['peak_mib']} |"
        )
    print()
    _where(week.last - timedelta(days=max(lengths) - 1), week.last)
    return 0


def cmd_check(args) -> int:
    from prime.checks import run_cbr_checks

    week = _week(args.variant)
    return run_cbr_checks(week, _day(args.day, week.last))


def cmd_refresh(args) -> int:
    from pathlib import Path

    from prime.cbr import fetch_rate, parse_rate
    from prime.report import replace_rate

    week = _week(args.variant)
    day = date.fromisoformat(args.date)
    if args.xml:
        content = Path(args.xml).read_bytes()
        rate = parse_rate(content, day, week.currency)
    else:
        rate = fetch_rate(day, week.currency, pause=1)
    path = rates_db_path(args.db)
    count = replace_rate(path, rate)
    print(
        f"День {day.isoformat()}, {week.currency}: {rate.rub_per_unit} руб. за 1, "
        f"дата курса {rate.cbr_date.isoformat()}."
    )
    print(f"Строк с этим ключом: {count}.")
    return 0


def cmd_correction(args) -> int:
    from prime.checks import run_correction

    week = _week(args.variant)
    return run_correction(week, _day(args.day, week.last))


def build_parser():
    import argparse

    parser = argparse.ArgumentParser(prog="prime", description="Утренняя выручка ПРАЙМ")
    sub = parser.add_subparsers(dest="cmd", required=True)

    ping = sub.add_parser("ping", help="Один платеж из PostgreSQL и из ClickHouse")
    ping.set_defaults(func=cmd_ping)

    report = sub.add_parser("report", help="Отчет за неделю варианта: платежи и курс ЦБ")
    report.add_argument("--variant", type=int, help="Номер варианта. Без него берется из базы")
    report.add_argument("--db", help="Файл SQLite с курсами. По умолчанию data/fx.sqlite")
    report.set_defaults(func=cmd_report)

    compare = sub.add_parser("compare", help="Время и память PostgreSQL и ClickHouse")
    compare.add_argument("--variant", type=int)
    compare.add_argument("--repeats", type=int, default=3)
    compare.set_defaults(func=cmd_compare)

    volumes = sub.add_parser("volumes", help="Тот же замер на периодах разной длины")
    volumes.add_argument("--variant", type=int)
    volumes.add_argument("--repeats", type=int, default=3)
    volumes.add_argument("--lengths", default="1,7,30,90")
    volumes.set_defaults(func=cmd_volumes)

    check = sub.add_parser("check-cbr", help="Четыре ситуации, когда ЦБ не отвечает как обычно")
    check.add_argument("--variant", type=int)
    check.add_argument("--day", help="Какой день ломать, YYYY-MM-DD. По умолчанию последний день недели")
    check.set_defaults(func=cmd_check)

    refresh = sub.add_parser("refresh-rate", help="Перечитать курс одного дня и заменить запись")
    refresh.add_argument("--variant", type=int)
    refresh.add_argument("--date", required=True, help="День запроса, YYYY-MM-DD")
    refresh.add_argument("--xml", help="Взять XML из файла, а не с сайта ЦБ")
    refresh.add_argument("--db")
    refresh.set_defaults(func=cmd_refresh)

    correction = sub.add_parser("show-correction", help="Показать, как меняется отчет, если курс за день поправили")
    correction.add_argument("--variant", type=int)
    correction.add_argument("--day", help="Какой день править, YYYY-MM-DD")
    correction.set_defaults(func=cmd_correction)
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
        sys.stderr.reconfigure(encoding="utf-8", line_buffering=True)
    setup_logging()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except StoreError as error:
        print(f"{_now()} {NAMES.get(error.store, error.store)} не ответил: {error.reason}")
        return 1
    except (RuntimeError, ValueError) as error:
        print(redact(str(error)))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
