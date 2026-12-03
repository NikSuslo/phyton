"""Четыре проверки сбоев ЦБ и показ правки курса.

Выручка здесь из PostgreSQL: эти проверки про курс, не про вторую базу.
База курсов временная, боевой data/fx.sqlite они не трогают.
"""

import tempfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from xml.etree import ElementTree as ET

from prime.cbr import URL, download_xml, parse_rate, with_shifted_unit
from prime.rates_db import connect, count_rates
from prime.report import HEADERS, ensure_rates, format_table, replace_rate, report_lines
from prime.revenue import align, revenue_postgres
from prime.week import Week, bounds


def _match_day(day: date):
    wanted = day.strftime("%d/%m/%Y")

    def match(request):
        return wanted in request.qs.get("date_req", [])

    return match


def _calls(log: list, day: date) -> int:
    mark = day.isoformat()
    return sum(1 for item in log if item["day"] == mark)


def _kopecks_ok(lines: list[list[str]], rows) -> bool:
    return [line[3] for line in lines] == [str(row.revenue_kopecks) for row in rows]


def _print_case(title: str, lines: list[list[str]]) -> None:
    print(title)
    print(format_table(HEADERS, lines))
    print()


def run_cbr_checks(week: Week, failure_day: date, pause: float = 1.0) -> int:
    import requests_mock

    if failure_day not in week.days():
        print("День проверки должен быть внутри недели варианта.")
        return 1

    start, end = bounds(week.first, week.last)
    rows = align(revenue_postgres(start, end), week.days())
    problems = []

    print(
        f"Проверки курса {week.currency}, вариант {week.variant}, "
        f"неделя {week.first.isoformat()} - {week.last.isoformat()}."
    )
    print(f"Сломанный день: {failure_day.isoformat()}.")
    print("Рубли из PostgreSQL. Временная база курсов, не data/fx.sqlite.")
    print("Пауза между попытками: 1 с, потом 2 с. Тайм-аут запроса: 10 с.")
    print()

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        db = Path(tmp) / "rates.sqlite"
        attempts = []
        with requests_mock.Mocker(real_http=True) as api:
            stub = api.get(URL, additional_matcher=_match_day(failure_day), status_code=503)
            ensure_rates(db, week.days(), week.currency, attempts, pause=pause)
            mocked = stub.call_count

        lines = report_lines(week, rows, db)
        saved = _saved(db, week)
        broken = next(line for line in lines if line[0] == failure_day.isoformat())
        _print_case(
            "1. Пустая база, на выбранный день подставлен ответ 503.",
            lines,
        )
        print(f"Запросов за {failure_day.isoformat()}: { _calls(attempts, failure_day) }. Ответ мока: {mocked}.")
        print(f"Записей курса: {saved}.")
        if _calls(attempts, failure_day) != 3 or mocked != 3:
            problems.append("на 503 должно быть 3 запроса, включая первый")
        if broken[7] != "":
            problems.append("после 503 валютная сумма должна остаться пустой")
        if not _kopecks_ok(lines, rows):
            problems.append("после 503 пропали рублевые суммы")
        if saved != 6:
            problems.append(f"ждал один пропуск курса, записей {saved}, а не 6")
        print()

        attempts_retry = []
        ensure_rates(db, week.days(), week.currency, attempts_retry, pause=pause)
        lines_retry = report_lines(week, rows, db)
        saved_retry = _saved(db, week)
        fixed = next(line for line in lines_retry if line[0] == failure_day.isoformat())
        _print_case(
            "2. Обычный ответ ЦБ, та же база. Догружаем только пропущенный день.",
            lines_retry,
        )
        print(f"Запросов к ЦБ за этот запуск: {len(attempts_retry)}.")
        print(f"Из них за {failure_day.isoformat()}: {_calls(attempts_retry, failure_day)}.")
        print(f"Записей курса: {saved_retry}.")
        if len(attempts_retry) != 1 or _calls(attempts_retry, failure_day) != 1:
            problems.append("второй запуск должен сходить в ЦБ только за пропущенный день")
        if fixed[7] == "":
            problems.append("после догрузки валютная сумма не появилась")
        if saved_retry != 7:
            problems.append(f"после догрузки записей {saved_retry}, ждал 7")
        if not _kopecks_ok(lines_retry, rows):
            problems.append("после догрузки изменились рубли")
        print()

        attempts_again = []
        ensure_rates(db, week.days(), week.currency, attempts_again, pause=pause)
        lines_again = report_lines(week, rows, db)
        saved_again = _saved(db, week)
        print("3. Еще один запуск с той же базой.")
        print(f"Запросов к ЦБ: {len(attempts_again)}.")
        print(f"Записей курса: {saved_again}. Было {saved_retry}.")
        print(f"Строки отчета те же: {'да' if lines_again == lines_retry else 'нет'}.")
        if len(attempts_again) != 0:
            problems.append("третий запуск не должен ходить в ЦБ")
        if saved_again != saved_retry or lines_again != lines_retry:
            problems.append("третий запуск изменил отчет или число записей")
        print()

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        db = Path(tmp) / "rates.sqlite"
        attempts = []
        with requests_mock.Mocker(real_http=True) as api:
            stub = api.get(URL, additional_matcher=_match_day(failure_day), status_code=403)
            ensure_rates(db, week.days(), week.currency, attempts, pause=pause)
            mocked = stub.call_count
        lines = report_lines(week, rows, db)
        broken = next(line for line in lines if line[0] == failure_day.isoformat())
        _print_case(
            "4. Новая база, на выбранный день подставлен ответ 403.",
            lines,
        )
        print(f"Запросов за {failure_day.isoformat()}: {_calls(attempts, failure_day)}. Ответ мока: {mocked}.")
        print(f"Пометка: {broken[8]}.")
        if _calls(attempts, failure_day) != 1 or mocked != 1:
            problems.append("на 403 должен быть один запрос, без повтора")
        if broken[7] != "":
            problems.append("после 403 валютная сумма должна остаться пустой")
        if not _kopecks_ok(lines, rows):
            problems.append("после 403 пропали рублевые суммы")
        print()

    if problems:
        print("Проверки не сошлись:")
        for item in problems:
            print(f"- {item}")
        return 1
    print("Все четыре проверки сошлись.")
    return 0


def _saved(path: Path, week: Week) -> int:
    conn = connect(path)
    try:
        return count_rates(conn, week.days(), week.currency)
    finally:
        conn.close()


def _xml_bits(content: bytes, currency: str) -> tuple[str, str, str]:
    root = ET.fromstring(content)
    for node in root.findall("Valute"):
        if (node.findtext("CharCode") or "").strip() == currency:
            return (
                node.findtext("Nominal") or "",
                node.findtext("Value") or "",
                node.findtext("VunitRate") or "",
            )
    return "", "", ""


def run_correction(week: Week, day: date) -> int:
    if day not in week.days():
        print("День обновления должен быть внутри недели варианта.")
        return 1

    start, end = bounds(week.first, week.last)
    rows = align(revenue_postgres(start, end), week.days())
    add = Decimal("0.01")

    print(
        f"Что будет, если ЦБ поправит курс {week.currency} за {day.isoformat()}."
    )
    print("Это копия базы. Боевые курсы в data/fx.sqlite не меняю.")
    print(f"В копии XML добавляю {str(add).replace('.', ',')} к рублю за 1 единицу.")
    print("Value ставлю равным новому VunitRate, умноженному на Nominal.")
    print()

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        db = Path(tmp) / "rates.sqlite"
        attempts: list = []
        ensure_rates(db, week.days(), week.currency, attempts, pause=1)
        before = report_lines(week, rows, db)
        original = download_xml(day)
        shifted = with_shifted_unit(original, week.currency, add)
        nominal, value, unit = _xml_bits(shifted, week.currency)
        rate = parse_rate(shifted, day, week.currency)
        left = Decimal(value.replace(",", ".").replace(" ", "")) / Decimal(nominal.replace(",", "."))
        print(f"Официальные курсы скачал запросами: {len(attempts)}. XML этого дня скачал еще раз и поправил уже копию.")
        print(f"В исправленном XML: Nominal {nominal}, Value {value}, VunitRate {unit}.")
        print(f"Value / Nominal = {format(left, 'f').replace('.', ',')}. VunitRate = {format(rate.rub_per_unit, 'f').replace('.', ',')}.")
        if abs(left - rate.rub_per_unit) > Decimal("0.0000001"):
            print("Value / Nominal не совпал с VunitRate. Обновление останавливаю.")
            return 1

        n_rows = replace_rate(db, rate)
        n_rows_again = replace_rate(db, rate)
        after = report_lines(week, rows, db)

        before_row = next(line for line in before if line[0] == day.isoformat())
        after_row = next(line for line in after if line[0] == day.isoformat())
        others_before = [line for line in before if line[0] != day.isoformat()]
        others_after = [line for line in after if line[0] != day.isoformat()]

        print()
        print(f"До:  руб. за 1 = {before_row[6]}, выручка в валюте = {before_row[7]}.")
        print(f"После: руб. за 1 = {after_row[6]}, выручка в валюте = {after_row[7]}.")
        print(f"Выручка в копейках в этот день: было {before_row[3]}, стало {after_row[3]}.")
        print(f"Строк за этот день и валюту: {n_rows}. Повторное обновление тем же курсом: {n_rows_again}.")
        print(f"Остальные дни без изменений: {'да' if others_before == others_after else 'нет'}.")
        print(f"Рубли за всю неделю те же: {'да' if _kopecks_ok(after, rows) else 'нет'}.")
        print()
        print(f"Отчет после правки. Рубли те же, изменился только курс {day.isoformat()}.")
        print(format_table(HEADERS, after))
        print()
        print(
            "Такое обновление я бы запускал не каждое утро, а только если ЦБ "
            "поменял уже выпущенный курс: на сайте одна цифра, в базе другая. "
            "Команда refresh-rate перечитывает один день и заменяет строку, "
            "остальные дни не трогает. Если отчет за то утро уже ушел, "
            "финансистам лучше прислать эту строку еще раз."
        )
        if n_rows != 1 or n_rows_again != 1:
            return 1
        if before_row[6] == after_row[6] or before_row[3] != after_row[3]:
            return 1
        if before_row[3] != "0" and before_row[7] == after_row[7]:
            return 1
        if others_before != others_after or not _kopecks_ok(after, rows):
            return 1
    return 0
