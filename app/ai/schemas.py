"""Схемы ответов Claude. Описания полей уходят модели — это часть инструкции."""

from pydantic import BaseModel, Field


class Contacts(BaseModel):
    email: str | None
    phone: str | None
    telegram: str | None
    links: list[str] = Field(description="Портфолио, LinkedIn, GitHub и другие ссылки из резюме")


class ExperienceItem(BaseModel):
    company: str
    role: str
    period: str | None = Field(description="Период работы как в резюме, например «03.2021 — н.в.»")
    location: str | None
    achievements: list[str] = Field(description="Обязанности и достижения дословно или близко к тексту резюме")


class EducationItem(BaseModel):
    institution: str
    degree: str | None
    period: str | None


class CVProfile(BaseModel):
    """Резюме человека в структурированном виде. Только то, что написано в файле."""

    language: str = Field(description="Язык резюме: ru, en и т. п.")
    full_name: str | None
    headline: str | None = Field(description="Желаемая должность или заголовок резюме")
    location: str | None
    contacts: Contacts
    summary: str | None = Field(description="Раздел «О себе», если есть")
    experience: list[ExperienceItem] = Field(description="Места работы от последнего к первому")
    education: list[EducationItem]
    skills: list[str]
    languages: list[str] = Field(description="Владение языками, например «Английский — B2»")
    certifications: list[str]


class TailoredExperience(BaseModel):
    index: int = Field(description="Номер места работы в списке experience исходного резюме (с нуля)")
    role: str = Field(description="Должность; можно перевести, но не менять по смыслу")
    period: str | None = Field(description="Период из резюме на языке результата («2020 — н.в.» → «2020 — present»)")
    bullets: list[str] = Field(description="2–6 пунктов: факты этого места работы, переформулированные под вакансию")


class TailoredSkill(BaseModel):
    index: int = Field(description="Номер навыка в списке skills исходного резюме (с нуля)")
    name: str = Field(description="Название навыка на языке результата")


class TailoredCV(BaseModel):
    language: str = Field(description="Язык результата: язык вакансии (ru, en …)")
    full_name: str = Field(description="Имя из резюме; если язык результата другой — транслитерацией")
    location: str | None = Field(description="Город из резюме на языке результата")
    headline: str = Field(description="Заголовок резюме под вакансию, без выдуманных регалий")
    summary: str = Field(description="«О себе»: 2–4 предложения о самом важном для этой вакансии")
    skills: list[TailoredSkill] = Field(description="До 15 навыков из резюме, самые важные для вакансии — первыми")
    experience: list[TailoredExperience] = Field(description="Места работы в хронологии исходного резюме")
    education: list[str] = Field(description="Образование из резюме одной строкой на пункт, на языке результата")
    languages: list[str] = Field(description="Языки из резюме на языке результата, например «English — B1»")
    cover_letter: str = Field(description="Сопроводительное письмо: 3–5 предложений, человеческим языком")
