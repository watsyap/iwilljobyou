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
Schedule = Literal["shift", "rotation", "daily", "unknown"]
Visa = Literal["not_required", "employer_provides", "required", "unknown"]

COUNTRY_CODE = (
    "ISO 3166-1 alpha-2 страны, где работать (GE, KZ, US…). Для удалёнки — страна компании-нанимателя, "
    "если её можно понять. Для работы на судне — null. Не известна — null"
)
ON_SHIP = "Работа на судне: круизный лайнер, паром, яхта, торговое или рыболовное судно"
VISA = (
    "not_required — в тексте сказано, что виза не нужна; employer_provides — визу или разрешение на работу "
    "оформляет работодатель; required — кандидат должен сам иметь визу или право работать в стране "
    "(для судов — любая нужная виза C1/D или шенгенская, даже если с ней помогают); unknown — не сказано"
)


class VacancyCard(BaseModel):
    title: str = Field(description="Название должности как в посте, без эмодзи")
    category: Category
    seniority: Seniority = Field(description="Грейд. unknown, если не указан и не выводится из требований")
    company: str | None = Field(description="Название компании; null, если не указано")
    country: str | None = Field(description="Страна вакансии или офиса; null, если не указана")
    city: str | None
    country_code: str | None = Field(description=COUNTRY_CODE)
    on_ship: bool = Field(description=ON_SHIP)
    visa: Visa = Field(description=VISA)
    work_format: WorkFormat
    schedule: Schedule = Field(
        description="График: shift — посменно (2/2, 3/3, сутки через двое, ночные смены, сменный график); "
        "rotation — вахта (вахтовый метод, работа на судне по контракту); "
        "daily — ежедневно (5/2, 6/1, полный день, пятидневка); unknown — не указан"
    )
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


class GeoInfo(BaseModel):
    """Только география — для уже разобранных вакансий (python -m app.tools.geo classify)."""

    country_code: str | None = Field(description=COUNTRY_CODE)
    on_ship: bool = Field(description=ON_SHIP)
    visa: Visa = Field(description=VISA)
