"""Сборка адаптированного CV в PDF и DOCX. Текст — от модели, компании и даты — из исходного резюме."""

import io
import re
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

from docx import Document as DocxDocument
from docx.shared import Pt
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import ListFlowable, ListItem, Paragraph, SimpleDocTemplate, Spacer

from app.ai.schemas import CVProfile, TailoredCV

FONTS = Path(__file__).parent / "fonts"
pdfmetrics.registerFont(TTFont("DejaVu", FONTS / "DejaVuSans.ttf"))
pdfmetrics.registerFont(TTFont("DejaVu-Bold", FONTS / "DejaVuSans-Bold.ttf"))

TITLES = {
    "ru": {"summary": "О себе", "skills": "Навыки", "experience": "Опыт работы", "education": "Образование", "languages": "Языки"},
    "en": {"summary": "Summary", "skills": "Skills", "experience": "Experience", "education": "Education", "languages": "Languages"},
}


@dataclass
class Job:
    heading: str
    period: str | None
    bullets: list[str]


def _titles(language: str) -> dict[str, str]:
    return TITLES.get(language.lower()[:2], TITLES["en"])


def contacts_line(result: TailoredCV, profile: CVProfile) -> str:
    c = profile.contacts
    parts = [c.email, c.phone, c.telegram, result.location, *c.links]
    return " · ".join(p for p in parts if p)


def jobs(result: TailoredCV, profile: CVProfile) -> list[Job]:
    out = []
    for item in result.experience:
        source = profile.experience[item.index]
        heading = f"{item.role or source.role} — {source.company}"
        out.append(Job(heading=heading, period=item.period or source.period, bullets=item.bullets))
    return out


def skills_line(result: TailoredCV) -> str:
    return ", ".join(s.name for s in result.skills)


def file_stem(name: str | None, company: str | None) -> str:
    """Имя файла латиницей: CV_Ivan_Petrov_Romashka."""
    table = str.maketrans(
        "абвгдеёжзийклмнопрстуфхцчшщъыьэюя",
        "abvgdeejziiklmnoprstufhccss_y_eua",
    )
    parts = ["CV", name or "", company or ""]
    raw = "_".join(p for p in parts if p).lower().translate(table)
    return re.sub(r"[^a-z0-9]+", "_", raw).strip("_")[:60] or "CV"


def pdf_bytes(result: TailoredCV, profile: CVProfile) -> bytes:
    t = _titles(result.language)
    base = ParagraphStyle("base", fontName="DejaVu", fontSize=10, leading=14, alignment=TA_LEFT)
    name = ParagraphStyle("name", parent=base, fontName="DejaVu-Bold", fontSize=18, leading=22)
    head = ParagraphStyle("head", parent=base, fontSize=12, leading=16)
    section = ParagraphStyle("section", parent=base, fontName="DejaVu-Bold", fontSize=12, spaceBefore=10, spaceAfter=4)
    job = ParagraphStyle("job", parent=base, fontName="DejaVu-Bold", spaceBefore=6)
    muted = ParagraphStyle("muted", parent=base, textColor="#555555", fontSize=9)

    def bullets(items: list[str]) -> ListFlowable:
        return ListFlowable(
            [ListItem(Paragraph(escape(b), base), leftIndent=10) for b in items],
            bulletType="bullet", start="•", leftIndent=10, bulletFontName="DejaVu",
        )

    story = [Paragraph(escape(result.full_name), name), Paragraph(escape(result.headline), head)]
    if contacts_line(result, profile):
        story.append(Paragraph(escape(contacts_line(result, profile)), muted))
    story += [Spacer(1, 6), Paragraph(t["summary"], section), Paragraph(escape(result.summary), base)]
    if result.skills:
        story += [Paragraph(t["skills"], section), Paragraph(escape(skills_line(result)), base)]
    if result.experience:
        story.append(Paragraph(t["experience"], section))
        for j in jobs(result, profile):
            story.append(Paragraph(escape(j.heading), job))
            if j.period:
                story.append(Paragraph(escape(j.period), muted))
            if j.bullets:
                story.append(bullets(j.bullets))
    if result.education:
        story.append(Paragraph(t["education"], section))
        story += [Paragraph(escape(line), base) for line in result.education]
    if result.languages:
        story += [Paragraph(t["languages"], section), Paragraph(escape(", ".join(result.languages)), base)]

    buffer = io.BytesIO()
    SimpleDocTemplate(
        buffer, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm, bottomMargin=16 * mm,
        title=f"CV {result.full_name}".strip(),
    ).build(story)
    return buffer.getvalue()


def docx_bytes(result: TailoredCV, profile: CVProfile) -> bytes:
    t = _titles(result.language)
    doc = DocxDocument()
    doc.styles["Normal"].font.name = "Arial"
    doc.styles["Normal"].font.size = Pt(10)

    doc.add_heading(result.full_name, level=0)
    doc.add_paragraph(result.headline)
    if contacts_line(result, profile):
        doc.add_paragraph(contacts_line(result, profile))
    doc.add_heading(t["summary"], level=1)
    doc.add_paragraph(result.summary)
    if result.skills:
        doc.add_heading(t["skills"], level=1)
        doc.add_paragraph(skills_line(result))
    if result.experience:
        doc.add_heading(t["experience"], level=1)
        for j in jobs(result, profile):
            doc.add_heading(j.heading, level=2)
            if j.period:
                doc.add_paragraph(j.period)
            for b in j.bullets:
                doc.add_paragraph(b, style="List Bullet")
    if result.education:
        doc.add_heading(t["education"], level=1)
        for line in result.education:
            doc.add_paragraph(line)
    if result.languages:
        doc.add_heading(t["languages"], level=1)
        doc.add_paragraph(", ".join(result.languages))

    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()
