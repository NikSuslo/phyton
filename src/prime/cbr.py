"""Курс ЦБ на день.

Просим XML_daily.asp, берем свою валюту по CharCode.
VunitRate - рубли за одну единицу. В XML дробь через запятую.
Дата в атрибуте Date может быть раньше дня запроса: в выходные
действует уже выпущенный курс, и мы храним обе даты.
"""

import logging
import time
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from xml.etree import ElementTree as ET

import requests

log = logging.getLogger("prime.cbr")

URL = "https://www.cbr.ru/scripts/XML_daily.asp"
TIMEOUT = 10
ATTEMPTS = 3
HEADERS = {"User-Agent": "prime-monitor/0.1 (hse coursework)"}
RETRY_CODES = {429, 500, 502, 503, 504}


@dataclass(frozen=True)
class Rate:
    on_date: date
    currency: str
    cbr_date: date
    rub_per_unit: Decimal


class RateMiss(Exception):
    """Курс за день так и не получили. Отчет при этом не падает."""

    def __init__(self, day: date, reason: str, attempts: int):
        super().__init__(f"{day.isoformat()}: {reason}")
        self.day = day
        self.reason = reason
        self.attempts = attempts


def _decimal(raw: str) -> Decimal:
    cleaned = raw.replace("\xa0", "").replace(" ", "").replace(",", ".")
    return Decimal(cleaned)


def _comma(value: Decimal, places: int) -> str:
    quantum = Decimal("1").scaleb(-places)
    text = f"{value.quantize(quantum, rounding=ROUND_HALF_UP):.{places}f}"
    return text.replace(".", ",")


def parse_rate(content: bytes, day: date, currency: str) -> Rate:
    try:
        root = ET.fromstring(content)
    except ET.ParseError as error:
        raise ValueError("ответ не XML") from error
    raw_date = root.get("Date")
    if not raw_date:
        raise ValueError("в XML нет даты курса")
    cbr_date = datetime.strptime(raw_date, "%d.%m.%Y").date()
    for node in root.findall("Valute"):
        if (node.findtext("CharCode") or "").strip() != currency:
            continue
        unit_text = node.findtext("VunitRate")
        if not unit_text:
            raise ValueError("в XML нет VunitRate")
        rub = _decimal(unit_text)
        if rub <= 0:
            raise ValueError("курс не положительный")
        return Rate(day, currency, cbr_date, rub)
    raise ValueError(f"в ответе нет {currency}")


def with_shifted_unit(content: bytes, currency: str, add: Decimal) -> bytes:
    """Копия XML, где у валюты курс сдвинут, а Value согласован с Nominal.

    Nominal не трогаем. Новый Value = новый VunitRate * Nominal,
    поэтому Value / Nominal снова равен курсу за одну единицу.
    """
    root = ET.fromstring(content)
    found = False
    for node in root.findall("Valute"):
        if (node.findtext("CharCode") or "").strip() != currency:
            continue
        nominal = _decimal(node.findtext("Nominal") or "1")
        current = _decimal(node.findtext("VunitRate") or "0")
        new_unit = current + add
        new_value = new_unit * nominal
        unit_node = node.find("VunitRate")
        value_node = node.find("Value")
        if unit_node is None or value_node is None:
            raise ValueError("в XML нет Value или VunitRate")
        unit_node.text = _comma(new_unit, 6)
        value_node.text = _comma(new_value, 4)
        found = True
        break
    if not found:
        raise ValueError(f"в XML нет {currency}")
    return ET.tostring(root, encoding="windows-1251", xml_declaration=True)


def _pause_seconds(response, attempt: int, pause: float) -> float:
    if response is not None:
        header = response.headers.get("Retry-After", "")
        if header.isdigit():
            return min(float(header), 30.0)
    return pause * (2 ** (attempt - 1))


def _fmt_wait(wait: float) -> str:
    return f"{wait:g}".replace(".", ",")


def fetch_rate(
    day: date,
    currency: str,
    *,
    pause: float = 1.0,
    attempts_log: list | None = None,
) -> Rate:
    """До трех попыток, считая первую.

    429 и 5xx, обрыв и тайм-аут повторяем. 403 не повторяем:
    сервер отказал в доступе, вторая попытка ничего не изменит.
    """
    last_reason = "нет ответа"
    for attempt in range(1, ATTEMPTS + 1):
        response = None
        try:
            response = requests.get(
                URL,
                params={"date_req": day.strftime("%d/%m/%Y")},
                headers=HEADERS,
                timeout=TIMEOUT,
            )
            code = response.status_code
            reason = f"код {code}"
        except requests.RequestException as error:
            code = None
            reason = type(error).__name__

        if attempts_log is not None:
            attempts_log.append({"day": day.isoformat(), "attempt": attempt, "result": reason})

        if code == 200 and response is not None:
            try:
                return parse_rate(response.content, day, currency)
            except ValueError as error:
                raise RateMiss(day, str(error), attempt) from error

        if code == 403:
            raise RateMiss(day, "403, доступ закрыт, повтор не делаю", attempt)

        last_reason = reason
        retryable = code in RETRY_CODES or code is None
        if not retryable or attempt == ATTEMPTS:
            raise RateMiss(day, last_reason, attempt)

        wait = _pause_seconds(response, attempt, pause)
        log.warning(
            "ЦБ %s, попытка %s: %s, жду %s с",
            day.isoformat(),
            attempt,
            reason,
            _fmt_wait(wait),
        )
        if wait > 0:
            time.sleep(wait)

    raise RateMiss(day, last_reason, ATTEMPTS)


def download_xml(day: date) -> bytes:
    """Сырой ответ ЦБ. Нужен, когда хотим поправить курс в копии XML."""
    response = requests.get(
        URL,
        params={"date_req": day.strftime("%d/%m/%Y")},
        headers=HEADERS,
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    return response.content
