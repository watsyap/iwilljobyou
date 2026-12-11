"""Задаёт пароль админа: пишет его хеш в .env (ADMIN_PASSWORD_HASH).

    .venv/bin/python -m app.tools.set_admin_password             спросит пароль
    .venv/bin/python -m app.tools.set_admin_password --generate  придумает и покажет один раз

После смены пароля перезапусти bots.py.
"""

import getpass
import secrets
import sys
from pathlib import Path

from app.core.security import hash_password

ENV_PATH = Path(".env")
KEY = "ADMIN_PASSWORD_HASH"
MIN_LENGTH = 10


def write_hash(value: str) -> None:
    lines = ENV_PATH.read_text().splitlines() if ENV_PATH.exists() else []
    lines = [line for line in lines if not line.startswith(f"{KEY}=")]
    lines.append(f"{KEY}={value}")
    ENV_PATH.write_text("\n".join(lines) + "\n")


def main() -> int:
    if "--generate" in sys.argv:
        password = secrets.token_urlsafe(12)
        print(f"Новый пароль админа: {password}")
        print("Сохрани его в менеджере паролей: больше он нигде не показывается.")
    else:
        password = getpass.getpass("Новый пароль админа: ")
        if len(password) < MIN_LENGTH:
            print(f"Пароль слишком короткий: нужно минимум {MIN_LENGTH} символов.")
            return 1
        if getpass.getpass("Повтори пароль: ") != password:
            print("Пароли не совпадают.")
            return 1
    write_hash(hash_password(password))
    print(f"Хеш записан в {ENV_PATH}. Перезапусти bots.py.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
