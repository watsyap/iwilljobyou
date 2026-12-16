"""Новые источники: адаптеры на настоящей структуре ответов, правила сбора, каталог и диагностика."""

import json
import re
from pathlib import Path

import pytest
from sqlalchemy import func, select

from app.admin.sources import Src
from app.core.models import RawPost, Source
from app.pipeline import collect
from app.sources import ats, jsonld, relevance, robots
from app.sources.base import Item, SourceError
from app.sources.registry import ADAPTERS
from app.sources.sites import jobs_ge
from app.tools import sources_catalog as catalog_tool
from tests.conftest import ADMIN, joined
from tests.test_admin import login
from tests.test_pipeline import FakeAdapter

FIXTURES = Path(__file__).parent / "fixtures" / "sources"
FOOD = {"title_filter": "food_hospitality_logistics"}


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def food_check():
    return relevance.make_check(FOOD)


@pytest.mark.parametrize(
    "title, ok",
    [
        ("Sous Chef - UAE National", True),
        ("Demi Chef de Partie - Pastry", True),
        ("Housekeeping Supervisor", True),
        ("Warehouse Storekeeper", True),
        ("Food Safety Officer", True),
        ("Повар-универсал", True),
        ("Кладовщик на склад", True),
        ("Кухонный работник", True),
        ("Senior Software Engineer", False),
        ("Influencer Partnerships Specialist", False),
        ("Remote Office Assistant", False),
    ],
)
def test_title_filter(title, ok):
    assert food_check()(title) is ok


def test_inline_keywords_and_unknown_filter():
    assert relevance.make_check({"title_keywords": ["Figma"]})("Designer (Figma)")
    assert relevance.make_check({}) is None
    with pytest.raises(KeyError):
        relevance.make_check({"title_filter": "nope"})


@pytest.fixture
def fake_json(monkeypatch):
    responses: dict[str, object] = {}

    async def get_json(http, url, params=None):
        for prefix, data in responses.items():
            if url.startswith(prefix):
                return data
        raise SourceError(f"нет ответа для {url}")

    monkeypatch.setattr(ats, "get_json", get_json)
    return responses


async def test_remotive(fake_json):
    data = json.loads(fixture("remotive.json"))
    data["jobs"].append(dict(data["jobs"][0], id=1, title="Head Chef", url="https://remotive.com/remote-jobs/x/head-chef-1"))
    fake_json["https://remotive.com/api/remote-jobs"] = data
    items = await ats.RemotiveAdapter().fetch({}, title_ok=food_check())
    assert [i.title for i in items] == ["Head Chef"]
    assert items[0].url.startswith("https://") and items[0].posted_at is not None


async def test_smartrecruiters_real_structure(fake_json):
    listing, detail = json.loads(fixture("smartrecruiters_list.json")), json.loads(fixture("smartrecruiters_detail.json"))
    base = "https://api.smartrecruiters.com/v1/companies/AccorHotel/postings"
    fake_json[f"{base}/"] = detail
    fake_json[base] = listing
    adapter = ats.SmartRecruitersAdapter()
    params = adapter.clean_params({"company_id": "AccorHotel", "queries": ["chef"]})
    items = await adapter.fetch(params, title_ok=food_check())
    assert items and items[0].title == listing["content"][0]["name"]
    assert items[0].url.startswith("https://") and len(items[0].text) > 200

    again = await adapter.fetch(params, known={i.external_id for i in items}, title_ok=food_check())
    assert not {i.external_id for i in again} & {i.external_id for i in items}, "по известным подробности не качаем"


def test_ats_requires_company_id():
    for kind in ("greenhouse", "lever", "smartrecruiters", "workable", "oracle_hcm"):
        with pytest.raises(SourceError, match="идентификатор"):
            ADAPTERS[kind].clean_params({})


async def test_oracle_real_structure(fake_json):
    fake_json["https://iacsey.fa.ocs.oraclecloud.com/hcmRestApi"] = json.loads(fixture("oracle_efc.json"))
    params = {"company_id": "CX_1", "host": "https://iacsey.fa.ocs.oraclecloud.com"}
    items = await ats.OracleHCMAdapter().fetch(params, limit=5)
    assert items[0].title.startswith("Sous Chef")
    assert items[0].url == "https://iacsey.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/1004"
    assert "kitchen" in items[0].text


async def test_workable_greenhouse_lever(fake_json):
    fake_json["https://apply.workable.com"] = {"name": "Kitopi", "jobs": [
        {"title": "Line Cook", "shortcode": "AB1", "url": "https://apply.workable.com/kitopi/j/AB1", "city": "Dubai",
         "country": "UAE", "description": "<p>Cook tasty food</p>", "published_on": "2026-12-10"},
        {"title": "Data Analyst", "shortcode": "AB2", "url": "https://apply.workable.com/kitopi/j/AB2"},
    ]}
    fake_json["https://boards-api.greenhouse.io"] = {"jobs": [
        {"id": 7, "title": "Barista", "absolute_url": "https://boards.greenhouse.io/x/jobs/7",
         "location": {"name": "Doha"}, "content": "&lt;p&gt;Coffee&lt;/p&gt;", "updated_at": "2026-12-10T10:00:00Z"},
    ]}
    fake_json["https://api.lever.co"] = [
        {"id": "l1", "text": "Warehouse Associate", "hostedUrl": "https://jobs.lever.co/x/l1",
         "categories": {"location": "Riyadh"}, "description": "<p>Pick and pack</p>", "lists": [], "createdAt": 1765360800000},
    ]
    check = food_check()
    assert [i.title for i in await ats.WorkableAdapter().fetch({"company_id": "kitopi"}, title_ok=check)] == ["Line Cook"]
    [gh] = await ats.GreenhouseAdapter().fetch({"company_id": "x"}, title_ok=check)
    assert "Coffee" in gh.text and "&lt;" not in gh.text
    [lv] = await ats.LeverAdapter().fetch({"company_id": "x"}, title_ok=check)
    assert lv.posted_at.year == 2025 or lv.posted_at.year == 2026


@pytest.fixture
def fake_site(monkeypatch):
    pages: dict[str, str] = {}
    opened: list[str] = []

    async def get(self, http, url):
        opened.append(url)
        for prefix, html in pages.items():
            if url.startswith(prefix):
                return html
        raise SourceError(f"нет страницы {url}")

    async def permissive(http, url):
        return robots.HostRules(rules=robots.Rules(), delay=0)

    monkeypatch.setattr(jsonld.JsonLdSiteAdapter, "_get", get)
    monkeypatch.setattr(robots, "rules", permissive)
    monkeypatch.setattr(robots, "DEFAULT_DELAY", 0)
    return pages, opened


async def test_calo_jsonld(fake_site):
    pages, opened = fake_site
    pages["https://careers.calo.app/jobs/"] = fixture("calo_detail.html")
    pages["https://careers.calo.app/jobs"] = fixture("calo_list.html")
    params = {"list_urls": ["https://careers.calo.app/jobs"], "link_pattern": r"^https://careers\.calo\.app/jobs/\d+-"}
    # Со списка проходит только «Barista»; страница вакансии в фикстуре — Dispatcher
    check = relevance.make_check({"title_keywords": ["barista", "dispatcher"]})
    items = await jsonld.JsonLdSiteAdapter().fetch(params, title_ok=check)
    assert items and {i.title for i in items} == {"Dispatcher"}
    assert all("barista" in i.url for i in items), "открыты только вакансии, подходящие по названию в списке"
    assert items[0].url.startswith("https://careers.calo.app/jobs/") and "Calo" in items[0].text
    assert len(opened) == 1 + len(items), "страницы вакансий с неподходящим названием не открываем"


async def test_job_am_jsonld_without_list_filter(fake_site):
    pages, _ = fake_site
    pages["https://job.am/en/job/"] = fixture("job_am_detail.html")
    pages["https://job.am/en/jobs"] = fixture("job_am_list.html")
    params = {"list_urls": ["https://job.am/en/jobs?i=13&p=1"], "link_pattern": r"^/en/job/[^/?#]+-\d+$", "filter_on_list": False}
    items = await jsonld.JsonLdSiteAdapter().fetch(params, limit=2)
    assert len(items) == 2 and all(i.url.startswith("https://job.am/en/job/") for i in items)


async def test_jobs_ge(fake_site):
    pages, opened = fake_site
    pages["https://jobs.ge/en/?view=jobs&id="] = fixture("jobs_ge_detail.html")
    pages["https://jobs.ge/en/"] = fixture("jobs_ge_list.html")
    rows = jobs_ge.parse_list(fixture("jobs_ge_list.html"))
    assert rows[0]["title"] == "Property Consultant" and rows[0]["company"] == "Hogar Properties"
    items = await jobs_ge.JobsGeAdapter().fetch({}, title_ok=relevance.make_check({"title_keywords": ["property consultant"]}))
    assert items and items[0].title == "Property Consultant" and "Key Responsibilities" in items[0].text
    assert len(opened) == 1 + len(items)



SITEMAP = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
<url><loc>https://careers.example.com/job/Dubai-Accountant/1/</loc><lastmod>2026-12-12</lastmod></url>
<url><loc>https://careers.example.com/job/Dubai-Head-Chef/2/</loc><lastmod>2026-12-01</lastmod></url>
<url><loc>https://careers.example.com/job/Doha-Sous-Chef/3/</loc><lastmod>2026-12-10</lastmod></url>
<url><loc>https://careers.example.com/content/About/</loc></url>
</urlset>"""

MICRODATA = """<html><body><div itemscope itemtype="http://schema.org/JobPosting">
<h1 itemprop="title">Sous Chef</h1>
<meta itemprop="datePosted" content="2026-12-10">
<span itemprop="hiringOrganization">SSP</span>
<span itemprop="jobLocation">Doha</span>
<div itemprop="description"><p>Lead the kitchen team at the airport.</p></div>
</div></body></html>"""

RSS = """<?xml version="1.0"?><rss version="2.0"><channel><title>Jobs</title>
<item><title>Barista</title><link>https://careers.example.com/global/JobDetail/Barista/10</link><description>x</description></item>
<item><title>Pilot</title><link>https://careers.example.com/global/JobDetail/Pilot/11</link><description>x</description></item>
</channel></rss>"""

NO_DESCRIPTION = """<html><body><nav>Menu</nav><main><h2>Barista</h2><p>Prepare coffee for premium guests.</p></main>
<script type="application/ld+json">{"@type": "JobPosting", "title": "Barista"}</script></body></html>"""


def test_sitemap_links_newest_first_with_slug_titles():
    links = jsonld.list_links(SITEMAP, "https://careers.example.com/sitemap.xml", re.compile(r"/job/"))
    assert [t for _, t in links] == ["Dubai Accountant", "Doha Sous Chef", "Dubai Head Chef"]


async def test_sitemap_and_microdata(fake_site):
    pages, opened = fake_site
    pages["https://careers.example.com/sitemap.xml"] = SITEMAP
    pages["https://careers.example.com/job/"] = MICRODATA
    params = {"list_urls": ["https://careers.example.com/sitemap.xml"], "link_pattern": r"^https://careers\.example\.com/job/"}
    items = await jsonld.JsonLdSiteAdapter().fetch(params, title_ok=food_check())
    # Accountant отсеян по адресу; обе страницы с поварами открыты, в фикстуре это Sous Chef
    assert {i.title for i in items} == {"Sous Chef"} and len(items) == 2
    assert "SSP" in items[0].text and "kitchen team" in items[0].text
    assert not any("Accountant" in u for u in opened)


async def test_rss_list_and_description_selector(fake_site):
    pages, opened = fake_site
    pages["https://careers.example.com/global/SearchJobs/feed/"] = RSS
    pages["https://careers.example.com/global/JobDetail/"] = NO_DESCRIPTION
    params = {
        "list_urls": ["https://careers.example.com/global/SearchJobs/feed/"],
        "link_pattern": r"^https://careers\.example\.com/global/JobDetail/",
    }
    # Без описания вакансию не принимаем
    assert await jsonld.JsonLdSiteAdapter().fetch(params, title_ok=food_check()) == []
    items = await jsonld.JsonLdSiteAdapter().fetch({**params, "description_selector": "main"}, title_ok=food_check())
    assert [i.title for i in items] == ["Barista"] and "premium guests" in items[0].text
    assert not any("Pilot" in u for u in opened)


STAFF_AM = """User-agent: Amazonbot
Disallow: /

User-agent: *
Allow: /
Disallow: /*?
Allow: /*?page=
Disallow: /compass/survey/
"""

JOBS_GE = """User-agent: GPTBot
User-agent: ClaudeBot
Disallow: /

User-agent: *
Disallow: /admin/
Crawl-delay: 5
"""


def host(text: str) -> robots.HostRules:
    rules = robots.parse(text)
    return robots.HostRules(rules=rules, delay=rules.delay or 1)


def test_robots_wildcards_like_google():
    enbek = host("User-agent: *\nDisallow: /*/search/*\n")
    assert not enbek.allowed("https://www.enbek.kz/ru/search/vacancy")
    assert enbek.allowed("https://www.enbek.kz/ru/vacancy/povar~123")

    staff = host(STAFF_AM)
    assert staff.allowed("https://staff.am/en/jobs")
    assert staff.allowed("https://staff.am/en/jobs?page=2"), "более длинное Allow побеждает"
    assert not staff.allowed("https://staff.am/en/jobs?category=1")
    assert not staff.allowed("https://staff.am/compass/survey/x")

    jobs_ge = host(JOBS_GE)
    assert jobs_ge.allowed("https://jobs.ge/en/") and jobs_ge.delay == 5
    assert not jobs_ge.allowed("https://jobs.ge/admin/")
    assert robots.parse(JOBS_GE, agent="ClaudeBot").allowed("/en/") is False, "группы для AI-ботов разбираются"

    sf = host("User-agent: *\nDisallow: /\nDisallow: /*company\nAllow: /login\n")
    assert not sf.allowed("https://career5.successfactors.eu/career?company=AlMaraiP")


# --- Правила сбора ---


async def add_source(harness, **fields) -> int:
    fields.setdefault("params", {})
    async with harness.sessionmaker() as session:
        source = Source(kind="rss", title="t", enabled=True, publish_to_channel=False,
                        interval_minutes=60, last_new=0, **fields)
        session.add(source)
        await session.commit()
        return source.id


async def test_collect_rules(harness, monkeypatch):
    adapter = FakeAdapter([
        Item("1", "https://x.com/chef", "Head Chef\nОтель"),
        Item("2", "https://x.com/dev", "Python Developer\nIT"),
        Item("3", "http://x.com/cook", "Line Cook\nнет https"),
    ])
    monkeypatch.setitem(ADAPTERS, "rss", adapter)
    first = await add_source(harness, params=FOOD, catalog_key="test_a")
    async with harness.sessionmaker() as session:
        assert await collect.collect_source(session, first) == 1, "только повар и только https"
        await session.commit()

    # Та же вакансия по тому же URL из другого источника — не дублируем
    second = await add_source(harness, params={})
    adapter.items = [Item("z", "https://x.com/chef/?utm_source=tg", "Head Chef\nкопия")]
    async with harness.sessionmaker() as session:
        assert await collect.collect_source(session, second) == 0
        await session.commit()
        assert await session.scalar(select(func.count()).select_from(RawPost)) == 1
        s = await session.get(Source, second)
        assert s.health == "ok"


async def test_collect_cap(harness, monkeypatch):
    monkeypatch.setitem(ADAPTERS, "rss", FakeAdapter([Item(str(i), f"https://x.com/{i}", f"Cook {i}") for i in range(5)]))
    monkeypatch.setattr(collect, "MAX_NEW_PER_RUN", 3)
    source_id = await add_source(harness, params={})
    async with harness.sessionmaker() as session:
        assert await collect.collect_source(session, source_id) == 3


# --- Каталог и диагностика ---


CATALOG = [
    {"key": "ok_src", "name": "Ок", "type": "rss", "params": {"url": "https://x"}, "enabled": True, "experimental": False},
    {"key": "exp_src", "name": "Эксп", "type": "rss", "params": {"url": "https://y"}, "enabled": False, "experimental": True},
    {"key": "bayt", "name": "Bayt", "type": "html", "params": {}, "enabled": False, "experimental": False,
     "status": "blocked", "note": "Cloudflare 403"},
    {"key": "gh", "name": "Greenhouse", "type": "greenhouse", "company_id": None, "params": {}, "enabled": False,
     "experimental": False, "status": "needs_config", "note": "нужен slug"},
]


def test_real_catalog_is_valid():
    catalog = catalog_tool.load_catalog()
    keys = [e["key"] for e in catalog]
    assert len(keys) == len(set(keys))
    for entry in catalog:
        if entry["type"] in ADAPTERS and entry.get("status") != "needs_config" and entry["type"] != "remotive":
            # Источник с адаптером должен проходить проверку параметров
            ADAPTERS[entry["type"]].clean_params(catalog_tool.source_params(entry))
        if entry.get("title_filter"):
            assert relevance.make_check({"title_filter": entry["title_filter"]})


async def test_sync_creates_disabled_and_keeps_admin_choices(harness):
    admin_source = await add_source(harness, params={"url": "https://mine"})
    async with harness.sessionmaker() as session:
        assert await catalog_tool.sync(session, CATALOG) == {"created": 4, "updated": 0}
        await session.commit()
        sources = {s.catalog_key: s for s in await session.scalars(select(Source))}
        assert not any(s.enabled for k, s in sources.items() if k), "sync ничего не включает"
        assert sources["bayt"].health == "blocked" and sources["exp_src"].experimental
        sources["ok_src"].enabled, sources["ok_src"].interval_minutes = True, 720
        await session.commit()

    async with harness.sessionmaker() as session:
        assert await catalog_tool.sync(session, CATALOG) == {"created": 0, "updated": 4}
        await session.commit()
        s = await session.scalar(select(Source).where(Source.catalog_key == "ok_src"))
        assert s.enabled and s.interval_minutes == 720, "выбор админа сохраняется"
        mine = await session.get(Source, admin_source)
        assert mine.catalog_key is None and mine.params == {"url": "https://mine"}


async def test_diagnose_and_enable_ok(harness, monkeypatch):
    monkeypatch.setitem(ADAPTERS, "rss", FakeAdapter([Item("1", "https://x.com/1", "Head Chef\n" + "описание " * 10)]))
    async with harness.sessionmaker() as session:
        await catalog_tool.sync(session, CATALOG)
        await session.commit()
        rows = await catalog_tool.diagnose(session, CATALOG, None, enable_ok=True)
    result = {source.catalog_key: (r.health, source.enabled) for _, source, r in rows}
    assert result["ok_src"] == ("ok", True)
    assert result["exp_src"] == ("ok", True), "экспериментальный включается только после успешной проверки"
    assert result["bayt"] == ("blocked", False)
    assert result["gh"] == ("needs_config", False)
    table = catalog_tool.table(rows)
    assert "| Bayt |" in table and "company_id" in table


async def test_admin_cannot_enable_unchecked(harness):
    async with harness.sessionmaker() as session:
        await catalog_tool.sync(session, CATALOG)
        await session.commit()
        ids = {s.catalog_key: s.id for s in await session.scalars(select(Source))}
    await login(harness)
    sent = await harness.click(ADMIN, Src(action="toggle", id=ids["bayt"]).pack())
    assert "нет адаптера" in joined(sent)
    sent = await harness.click(ADMIN, Src(action="toggle", id=ids["exp_src"]).pack())
    assert "после успешной проверки" in joined(sent)
    async with harness.sessionmaker() as session:
        assert not (await session.get(Source, ids["exp_src"])).enabled


def test_posting_with_escaped_html_and_empty_address():
    posting = {
        "title": "Junior Sous Chef",
        "description": "&lt;div&gt;&lt;b&gt;Your Purpose&lt;/b&gt; Run the galley.&lt;/div&gt;",
        "hiringOrganization": {"name": "MSC Cruises"},
        "jobLocation": {"address": {"addressLocality": "", "addressCountry": " "}},
    }
    item = jsonld.posting_item(posting, "https://careers.msccruises.com/gb/en/job/1320/Junior-Sous-Chef")
    assert "<" not in item.text and "Your Purpose" in item.text and "Run the galley." in item.text
    assert "\n," not in item.text and ", \n" not in item.text


async def test_manual_collection_commits_before_kick(harness, monkeypatch):
    from app.core.models import Task
    from app.jobs import kick

    sid = await add_source(harness)
    await login(harness)
    calls = []

    async def check_queue():
        async with harness.sessionmaker() as session:
            rows = list(await session.scalars(select(Task).where(Task.kind == collect.COLLECT)))
            calls.append([task.payload for task in rows])
        return True

    monkeypatch.setattr(kick, "kick_tick", check_queue)
    for _ in range(2):
        await harness.click(ADMIN, Src(action="run", id=sid).pack())
    assert calls == [[{"source_id": sid}]] * 2


async def test_admin_failure_reason_and_retry(harness, monkeypatch):
    from app.core.models import Task
    from app.jobs import kick
    from unittest.mock import AsyncMock

    sid = await add_source(harness, params={"url": "https://example.org"})
    other = await add_source(harness)
    async with harness.sessionmaker() as session:
        post = RawPost(source_id=sid, external_id="one", text="x", status="error",
                       note="Error code: 400 credit balance too low private-value")
        session.add(post)
        await session.commit()
        pid = post.id
    await login(harness)
    message = joined(await harness.click(ADMIN, Src(action="open", id=sid).pack()))
    assert "балансе" in message and "private-value" not in message
    wake = AsyncMock()
    monkeypatch.setattr(kick, "kick_tick", wake)
    for target in (other, sid, sid):
        await harness.click(ADMIN, Src(action="retry", id=target, arg=str(pid)).pack())
    wake.assert_awaited_once()
    async with harness.sessionmaker() as session:
        assert (await session.get(RawPost, pid)).status == "new"
        assert await session.scalar(select(func.count()).select_from(Task).where(Task.kind == collect.NORMALIZE)) == 1
