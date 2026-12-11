"""Схема ответа Claude: разбор одного поста на 0..N вакансий (обобщено из job-agent/normalizer/schema.py).

Описания полей уходят модели вместе со схемой — это часть инструкции.
"""

from typing import Literal

from pydantic import BaseModel, Field

Category = Literal[
    "it",                # разработка, QA, DevOps, аналитика данных, продакт-менеджмент в IT
    "design",            # дизайн любого вида
    "marketing",         # маркетинг, SMM, PR, реклама
    "sales",             # продажи, работа с клиентами B2B/B2C
    "support",           # поддержка, операторы, колл-центр
    "finance",           # бухгалтерия, финансы, экономика
    "hr",                # подбор, HR
    "admin",             # офис, ассистенты, администраторы
    "management",        # руководители, топ-менеджмент вне IT
    "logistics",         # логистика, склад, водители, курьеры
    "production",        # производство, рабочие специальности
    "construction",      # строительство, ремонт, недвижимость
    "healthcare",        # медицина, фармацевтика
    "education",         # преподавание, обучение
    "hospitality",       # рестораны, отели, туризм
    "retail",            # магазины, продавцы, торговля
    "legal",             # юристы
    "media",             # журналистика, контент, переводы, тексты
    "other",
]

Seniority = Literal["intern", "junior", "middle", "senior", "lead", "head", "unknown"]
WorkFormat = Literal["remote", "hybrid", "office", "unknown"]
Employment = Literal["full_time", "part_time", "project", "freelance", "internship", "unknown"]
SalaryPeriod = Literal["month", "year", "hour", "project", "unknown"]
ApplyMethod = Literal["email", "site_form", "telegram_dm", "unknown"]


class VacancyCard(BaseModel):
    title: str = Field(description="Название должности как в посте, без эмодзи")
    category: Category
    seniority: Seniority = Field(description="Грейд. unknown, если не указан и не выводится из требований")
    company: str | None = Field(description="Название компании; null, если не указано")
    country: str | None = Field(description="Страна вакансии или офиса; null, если не указана")
    city: str | None
    work_format: WorkFormat
    geo_restrictions: str | None = Field(
        description="Ограничения по местонахождению/гражданству кандидата («только РФ», «вне РФ», «EU timezone»); null, если нет"
    )
    employment_type: Employment
    salary_min: int | None = Field(description="Нижняя граница оплаты числом; null, если не указана")
    salary_max: int | None
    salary_currency: str | None = Field(description="ISO-код: RUB, USD, EUR, GEL, KZT…")
    salary_period: SalaryPeriod
    experience_years_min: float | None = Field(description="Минимальный требуемый опыт в годах; null, если не указан")
    skills: list[str] = Field(description="Ключевые навыки и инструменты из требований, до 15")
    responsibilities: str | None = Field(description="Обязанности в 1–2 предложениях на русском")
    requirements: str | None = Field(description="Главные требования в 1–2 предложениях на русском")
    perks: str | None = Field(description="Условия и бонусы коротко; null, если нет")
    emails: list[str] = Field(description="Email-адреса для отклика из текста")
    telegram_contacts: list[str] = Field(
        description="Telegram-контакты для отклика (@username или t.me/…), кроме ссылки на сам канал"
    )
    apply_urls: list[str] = Field(description="Ссылки на страницу вакансии, форму или ATS")
    apply_method: ApplyMethod = Field(
        description="Основной способ отклика. Если несколько — приоритет email > site_form > telegram_dm. unknown — контактов нет"
    )
    summary: str = Field(description="Одна строка на русском: кто нужен, куда, формат, деньги")


class PostAnalysis(BaseModel):
    post_type: Literal["vacancy", "digest", "not_vacancy"] = Field(
        description="vacancy — одна вакансия; digest — подборка нескольких вакансий; "
        "not_vacancy — резюме/«ищу работу», реклама, статья, курс, новость и т.п."
    )
    not_vacancy_reason: str | None = Field(description="Для not_vacancy — коротко, что это за пост; иначе null")
    vacancies: list[VacancyCard] = Field(description="Пусто для not_vacancy; одна для vacancy; каждая отдельно для digest")
