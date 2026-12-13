"""Распознавание CV: файл → CVProfile. Делается один раз на файл, результат хранится в cv_files.profile."""

import base64
import io
from pathlib import PurePath

import anthropic
from docx import Document as DocxDocument

from app.ai.claude import AiError, Usage, parse
from app.ai.schemas import CVProfile

SYSTEM_PROMPT = """Ты переносишь резюме человека в структурированный вид.
Только факты из файла: ничего не добавляй, не улучшай и не сокращай достижения.
Цифры, названия компаний, должности и даты переписывай точно как в резюме.
Нет в резюме — null или пустой список.
"""

MAX_TEXT = 60_000


def docx_text(data: bytes) -> str:
    doc = DocxDocument(io.BytesIO(data))
    parts = [p.text for p in doc.paragraphs if p.text.strip()]
    for table in doc.tables:
        for row in table.rows:
            cells = [c.text.strip() for c in row.cells if c.text.strip()]
            if cells:
                parts.append(" | ".join(cells))
    return "\n".join(parts)


def file_content(file_name: str | None, data: bytes) -> list[dict]:
    ext = PurePath(file_name or "").suffix.lower()
    if ext == ".pdf":
        return [
            {
                "type": "document",
                "source": {"type": "base64", "media_type": "application/pdf", "data": base64.b64encode(data).decode()},
            },
            {"type": "text", "text": "Перенеси это резюме в структуру."},
        ]
    if ext == ".docx":
        text = docx_text(data)
        if not text.strip():
            raise AiError("в файле DOCX не нашлось текста")
        return [{"type": "text", "text": "Резюме:\n\n" + text[:MAX_TEXT]}]
    raise AiError("этот формат не читается: сохрани резюме в PDF или DOCX и загрузи заново")


async def extract_profile(
    client: anthropic.AsyncAnthropic, file_name: str | None, data: bytes, usage: Usage
) -> CVProfile:
    profile = await parse(client, CVProfile, SYSTEM_PROMPT, file_content(file_name, data), usage)
    if not profile.experience and not profile.skills:
        raise AiError("не удалось найти в файле опыт работы и навыки — похоже, это не резюме")
    return profile
