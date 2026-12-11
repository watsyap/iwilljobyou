"""Задаёт пароль админа: пишет его хеш в .env.

    .venv/bin/python -m app.tools.set_admin_password --for 289629062   личный пароль админа с этим ID
    .venv/bin/python -m app.tools.set_admin_password                   общий пароль для админов без личного
    ... --generate                                                     придумает пароль и покажет один раз

Личный пароль хранится в ADMIN_PASSWORD_HASH_<ID>, общий — в ADMIN_PASSWORD_HASH.
После смены пароля перезапусти bots.py.
"""

import getpass
import secrets
import sys
from pathlib import Path

from app.core.config import PERSONAL_HASH_PREFIX
from app.core.security import hash_password

ENV_PATH = Path(".env")
SHARED_KEY = "ADMIN_PASSWORD_HASH"
MIN_LENGTH = 10


def write_hash(key: str, value: str) -> None:
    """Заменяет строку с ключом на месте или дописывает её в конец."""
    lines = ENV_PATH.read_text().splitlines() if ENV_PATH.exists() else []
    new_line = f"{key}={value}"
    for i, line in enumerate(lines):
        if line.startswith(f"{key}="):
            lines[i] = new_line
            break
    else:
        lines.append(new_line)
    ENV_PATH.write_text("\n".join(lines) + "\n")


def _target_key(argv: list[str]) -> str | None:
    if "--for" not in argv:
        return SHARED_KEY
    i = argv.index("--for")
    admin_id = argv[i + 1] if i + 1 < len(argv) else ""
    return f"{PERSONAL_HASH_PREFIX}{admin_id}" if admin_id.isdigit() else None


def main() -> int:
    key = _target_key(sys.argv)
    if key is None:
        print("После --for нужен Telegram ID админа, например --for 289629062")
        return 1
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
    write_hash(key, hash_password(password))
    print(f"Хеш записан в {ENV_PATH} ({key}). Перезапусти bots.py.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
