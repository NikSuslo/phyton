"""Замер времени и пика памяти. Один процесс - одно хранилище.

Так драйвер PostgreSQL не сидит в памяти, пока меряем ClickHouse, и наоборот.
Время считаем от отправки SQL до прихода всех строк в Python.
Перед повторами один такой же запрос, его в цифры не берем: это прогрев.
"""

import json
import os
import statistics
import subprocess
import sys
import time
from datetime import date, datetime, timedelta


def peak_mib() -> float:
    """Пик резидентной памяти текущего процесса за все время его работы, МиБ."""
    if sys.platform == "win32":
        import psutil

        return psutil.Process().memory_info().peak_wset / 2**20

    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / (2**20 if sys.platform == "darwin" else 2**10)


def _timed(fetch, repeats: int) -> tuple[list[float], int]:
    """fetch уже ходит в открытое соединение. Первый вызов - прогрев."""
    fetch()
    times = []
    rows_n = 0
    for _ in range(repeats):
        t0 = time.perf_counter()
        rows = fetch()
        times.append((time.perf_counter() - t0) * 1000)
        rows_n = len(rows)
    return times, rows_n


def _measure(store: str, start: datetime, end: datetime, repeats: int) -> tuple[list[float], int]:
    if store == "postgres":
        from sqlalchemy import text

        from prime.config import get_engine
        from prime.revenue import PG_SQL, _as_date

        engine = get_engine()
        stmt = text(PG_SQL)
        params = {"start": start, "end": end}

        def fetch():
            result = conn.execute(stmt, params)
            return [
                (_as_date(day), int(attempts), int(successful), int(kopecks))
                for day, attempts, successful, kopecks in result
            ]

        try:
            with engine.connect() as conn:
                return _timed(fetch, repeats)
        finally:
            engine.dispose()

    if store == "clickhouse":
        from prime.config import clickhouse_client
        from prime.revenue import CH_SQL, _as_date, _stamp

        client = clickhouse_client()
        params = {"start": _stamp(start), "end": _stamp(end)}

        def fetch():
            result = client.query(CH_SQL, parameters=params, query_tz="UTC")
            return [
                (_as_date(day), int(attempts), int(successful), int(kopecks))
                for day, attempts, successful, kopecks in result.result_rows
            ]

        try:
            return _timed(fetch, repeats)
        finally:
            client.close()

    raise SystemExit(f"Неизвестное хранилище: {store}")


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Один замер в отдельном процессе")
    parser.add_argument("store", choices=("postgres", "clickhouse"))
    parser.add_argument("--start", required=True, help="Первый день, YYYY-MM-DD, включительно")
    parser.add_argument("--end", required=True, help="День после последнего, YYYY-MM-DD")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--variant", type=int, default=0)
    args = parser.parse_args(argv)

    from prime.week import bounds

    first = date.fromisoformat(args.start)
    # --end это день после последнего, как правая граница в SQL.
    last = date.fromisoformat(args.end) - timedelta(days=1)
    start, end = bounds(first, last)
    try:
        times, rows_n = _measure(args.store, start, end, args.repeats)
    except Exception as error:
        from prime.config import redact

        print(redact(f"{type(error).__name__}: {error}"), file=sys.stderr)
        return 1

    median = statistics.median(times)
    payload = {
        "store": args.store,
        "variant": args.variant,
        "start": args.start,
        "end": args.end,
        "repeats_ms": [round(item, 1) for item in times],
        "median_ms": round(median, 1),
        "spread_ms": round(max(times) - min(times), 1),
        "peak_mib": round(peak_mib(), 1),
        "rows": rows_n,
    }
    print("RESULT " + json.dumps(payload, ensure_ascii=False))
    return 0


def run_measured(store: str, start: str, end: str, repeats: int, variant: int) -> dict:
    """Запустить замер в новом интерпретаторе и забрать JSON."""
    from prime.config import redact

    cmd = [
        sys.executable,
        "-m",
        "prime.bench",
        store,
        "--start",
        start,
        "--end",
        end,
        "--repeats",
        str(repeats),
        "--variant",
        str(variant),
    ]
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    done = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
    stamped = datetime.now().replace(microsecond=0).strftime("%Y-%m-%d %H:%M:%S")
    if done.returncode != 0:
        detail = redact((done.stderr or done.stdout or "процесс завершился с ошибкой").strip())
        raise RuntimeError(f"{stamped} {store} не ответил: {detail}")
    for line in reversed(done.stdout.splitlines()):
        if line.startswith("RESULT "):
            return json.loads(line[len("RESULT ") :])
    raise RuntimeError(f"{stamped} {store}: в выводе нет строки RESULT")


if __name__ == "__main__":
    raise SystemExit(main())
