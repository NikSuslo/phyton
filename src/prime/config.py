"""Подключение к учебной базе ПРАЙМ.

Строка подключения живёт в файле .env, а не в коде. Причина простая:
ноутбук вы покажете преподавателю, выложите на GitHub, отправите
однокурснику — и пароль поедет вместе с ним. Файл .env закрыт
в .gitignore и не уедет никуда.
"""

import os
import re
from pathlib import Path

from dotenv import find_dotenv, load_dotenv
from sqlalchemy import Engine, create_engine

_USERINFO = re.compile(r"(://[^:/\s]+:)([^@/\s]+)(@)")


def load_settings() -> None:
    """Прочитать .env. Файл ищется вверх от текущей папки."""
    load_dotenv(find_dotenv(usecwd=True))


def redact(message: str) -> str:
    """Убрать пароль из текста ошибки, если он туда попал."""
    load_settings()
    message = _USERINFO.sub(r"\1***\3", message)
    for key in ("CH_PASSWORD", "PRIME_DSN"):
        secret = os.environ.get(key) or ""
        if len(secret) >= 6:
            message = message.replace(secret, "***")
    return message


def get_engine() -> Engine:
    """Вернуть движок SQLAlchemy к базе ПРАЙМ.

    Файл .env ищется вверх по дереву от текущей папки, поэтому функция
    работает и из корня проекта, и из notebooks/.
    """
    load_settings()

    dsn = os.environ.get("PRIME_DSN")
    if not dsn:
        raise RuntimeError(
            "Не найдена переменная PRIME_DSN. "
            "Скопируйте .env.example в .env и впишите строку, "
            "которую выдал бот курса по команде /db."
        )

    return create_engine(dsn)


def postgres_where() -> str:
    """Хост и порт PostgreSQL, без логина и пароля."""
    from sqlalchemy.engine.url import make_url

    load_settings()
    url = make_url(os.environ["PRIME_DSN"])
    return f"{url.host}:{url.port}"


def clickhouse_settings() -> dict:
    """Настройки ClickHouse из .env. Пароль в код не попадает."""
    load_settings()
    port_raw = os.environ.get("CH_PORT", "")
    user = os.environ.get("CH_USER") or os.environ.get("CH_USERNAME")
    database = os.environ.get("CH_DATABASE") or os.environ.get("CH_DB") or "prime"
    values = {
        "host": os.environ.get("CH_HOST", ""),
        "port": port_raw,
        "username": user or "",
        "password": os.environ.get("CH_PASSWORD", ""),
        "database": database,
    }
    missing = [
        name
        for name, value in (
            ("CH_HOST", values["host"]),
            ("CH_PORT", values["port"]),
            ("CH_USER", values["username"]),
            ("CH_PASSWORD", values["password"]),
        )
        if not value
    ]
    if missing:
        raise RuntimeError(
            "В .env не хватает настроек ClickHouse: "
            + ", ".join(missing)
            + ". Их присылает бот курса по команде /db, пароль другой, чем у PostgreSQL."
        )
    try:
        port = int(port_raw)
    except ValueError as error:
        raise RuntimeError("CH_PORT должен быть числом, как в письме бота.") from error
    values["port"] = port
    return values


def clickhouse_client():
    """Клиент ClickHouse. Порт числом, TLS включен."""
    import clickhouse_connect

    settings = clickhouse_settings()
    return clickhouse_connect.get_client(
        host=settings["host"],
        port=settings["port"],
        username=settings["username"],
        password=settings["password"],
        database=settings["database"],
        secure=True,
        connect_timeout=10,
        send_receive_timeout=120,
    )


def clickhouse_where() -> str:
    settings = clickhouse_settings()
    return f"{settings['host']}:{settings['port']}"


def rates_db_path(explicit: str | None = None) -> Path:
    """Локальная база курсов. Лежит в data/ и в git не попадает."""
    if explicit:
        return Path(explicit)
    return Path("data") / "fx.sqlite"
