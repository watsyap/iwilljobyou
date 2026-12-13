"""Адаптация CV и сопроводительного письма под вакансию.

Модель выбирает и переформулирует факты из резюме. Компании и даты подставляет код по номеру
места работы, поэтому выдумать новое место работы нельзя. Числа и навыки сверяются с резюме.
"""

import re

import anthropic

from app.ai.claude import Usage, parse
from app.ai.schemas import CVProfile, TailoredCV
from app.core.models import Vacancy

SYSTEM_PROMPT = """Ты помогаешь человеку откликнуться на вакансию: адаптируешь его резюме и пишешь сопроводительное письмо.

Главное правило — только правда из резюме:
- Используй только факты из резюме: места работы, должности, достижения, цифры, навыки, инструменты.
- Можно переформулировать, сокращать, менять порядок и акценты, чтобы было видно, чем человек подходит.
- Нельзя добавлять навыки, инструменты, цифры, компании, обязанности и результаты, которых нет в резюме.
  Даже если вакансия их требует — лучше промолчать, чем приписать.
- skills: index — номер навыка в исходном списке skills (с нуля), name — его название на языке результата.
  Самые важные для вакансии — первыми.
- experience: index — номер места работы в исходном списке (с нуля). Порядок как в резюме.
  Неважные для вакансии места можно описать одним-двумя пунктами, но не удалять недавние.

Язык: весь результат на языке вакансии. Если резюме на другом языке — переведи факты точно:
должности, периоды, образование, языки; имя — транслитерацией. Названия компаний не переводи.

Сопроводительное письмо:
- 3–5 предложений, простым человеческим языком, как пишет живой человек.
- Начни с того, на какую позицию откликаешься, затем 1–2 конкретных факта из резюме,
  которые важнее всего для этой вакансии, и в конце — готовность обсудить.
- Без канцелярита и штампов: «с большим интересом», «динамично развивающаяся», «командный игрок»,
  «уверен, что стану ценным сотрудником» и подобного. Без восклицательных знаков и эмодзи.
- Без обращения по имени и подписи с контактами — их добавит человек.
"""

NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)?")


def _numbers(text: str) -> set[str]:
    # «1 000» и «1 000 000» — одно число
    text = re.sub(r"(?<=\d)[   ](?=\d{3}\b)", "", text)
    return {n.replace(",", ".") for n in NUMBER_RE.findall(text)}


def vacancy_text(v: Vacancy) -> str:
    parts = {
        "Должность": v.title,
        "Компания": v.company,
        "Город": v.city,
        "Формат": v.work_format,
        "Требования": v.requirements,
        "Обязанности": v.responsibilities,
        "Условия": v.perks,
        "Навыки из вакансии": ", ".join(v.skills or []),
        "Кратко": v.summary,
    }
    return "\n".join(f"{k}: {val}" for k, val in parts.items() if val)


def problems(result: TailoredCV, profile: CVProfile, vacancy: Vacancy) -> list[str]:
    allowed = _numbers(profile.model_dump_json()) | _numbers(vacancy_text(vacancy))
    found = []
    for i, item in enumerate(result.experience):
        if not 0 <= item.index < len(profile.experience):
            found.append(f"experience[{i}].index={item.index}: в резюме нет такого места работы")
    for i, skill in enumerate(result.skills):
        if not 0 <= skill.index < len(profile.skills):
            found.append(f"skills[{i}].index={skill.index}: в резюме нет такого навыка")
    if len(result.education) > max(len(profile.education), 1):
        found.append("education: пунктов больше, чем в резюме")
    texts = [result.headline, result.summary, result.cover_letter, *result.education, *result.languages]
    texts += [b for e in result.experience for b in e.bullets] + [e.period or "" for e in result.experience]
    for text in texts:
        unknown = _numbers(text) - allowed
        if unknown:
            found.append(f"числа {sorted(unknown)} в «{text[:80]}» не встречаются в резюме")
    return found


def sanitize(result: TailoredCV, profile: CVProfile, vacancy: Vacancy) -> TailoredCV:
    """Последняя страховка: убирает то, что так и не прошло проверку."""
    allowed = _numbers(profile.model_dump_json()) | _numbers(vacancy_text(vacancy))

    def clean(text: str) -> str:
        sentences = re.split(r"(?<=[.!?])\s+", text)
        return " ".join(s for s in sentences if not (_numbers(s) - allowed)).strip()

    experience = []
    for item in result.experience:
        if 0 <= item.index < len(profile.experience):
            source = profile.experience[item.index]
            bullets = [b for b in item.bullets if not (_numbers(b) - allowed)]
            # Период с непроверенными цифрами заменяем исходным
            period = item.period if item.period and not (_numbers(item.period) - allowed) else source.period
            experience.append(item.model_copy(update={"bullets": bullets, "period": period}))
    return result.model_copy(
        update={
            "headline": clean(result.headline) or (profile.headline or vacancy.title),
            "summary": clean(result.summary),
            "cover_letter": clean(result.cover_letter),
            "skills": [s for s in result.skills if 0 <= s.index < len(profile.skills)][:15],
            "education": [e for e in result.education if not (_numbers(e) - allowed)][: max(len(profile.education), 1)],
            "languages": [lang for lang in result.languages if not (_numbers(lang) - allowed)],
            "experience": experience,
        }
    )


def _content(profile: CVProfile, vacancy: Vacancy, feedback: list[str] | None) -> list[dict]:
    content = [
        {
            "type": "text",
            "text": "Резюме человека (JSON):\n" + profile.model_dump_json(indent=1),
            # Резюме одно и то же для разных вакансий этого человека — кэшируем
            "cache_control": {"type": "ephemeral"},
        },
        {"type": "text", "text": "Вакансия:\n" + vacancy_text(vacancy)},
    ]
    if feedback:
        content.append(
            {
                "type": "text",
                "text": "Предыдущий вариант не прошёл проверку, исправь:\n- " + "\n- ".join(feedback),
            }
        )
    return content


async def tailor(
    client: anthropic.AsyncAnthropic, profile: CVProfile, vacancy: Vacancy, usage: Usage
) -> TailoredCV:
    result = await parse(client, TailoredCV, SYSTEM_PROMPT, _content(profile, vacancy, None), usage)
    found = problems(result, profile, vacancy)
    if found:
        result = await parse(client, TailoredCV, SYSTEM_PROMPT, _content(profile, vacancy, found), usage)
    return sanitize(result, profile, vacancy)

