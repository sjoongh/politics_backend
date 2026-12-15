import asyncio
import services.news_service as mod
from types import SimpleNamespace
from tests.test_issue_digest_service import WriteDB
from utils.ai_budget import AiBudget


class Mem:
    def __init__(self): self.d = {}
    def get(self): return dict(self.d)
    def set(self, v): self.d = dict(v)


def test_link_collection_only(monkeypatch):
    import utils.gemini_rest as gemini
    db = WriteDB({"articles": {}})
    monkeypatch.setattr(mod, "db", db)
    svc = mod.NewsService()
    svc.rss_feeds = {"정치": ["https://example.org/rss"]}
    svc.request_delay = 0
    calls = []
    monkeypatch.setattr(mod.requests, "get", lambda url, **kwargs: calls.append(url) or SimpleNamespace(text=""))
    monkeypatch.setattr(gemini, "_generate", lambda *a, **k: calls.append("AI"))
    item = {"link": "https://www.newsis.com/123", "title": "기사 제목", "summary": "본문",
            "content": "발췌", "image_url": "https://example.org/img", "keywords": ["기사"]}
    feed = SimpleNamespace(bozo=False, entries=[item], feed={"title": "정치"})
    monkeypatch.setattr(mod, "feedparser", SimpleNamespace(parse=lambda _: feed))
    monkeypatch.setenv("PRESS_FEEDS_ENABLED", "0")
    assert asyncio.run(svc.collect_news_from_rss())["success"]
    assert not db.updates and not calls
    monkeypatch.setenv("PRESS_FEEDS_ENABLED", "1")
    assert asyncio.run(svc.collect_news_from_rss())["data"]["count"] == 1
    assert calls == ["https://example.org/rss"]
    [(key, row)] = db.updates
    internal = {"id", "category", "published_at", "created_at", "updated_at", "view_count", "bookmark_count"}
    assert {k: v for k, v in row.items() if k not in internal} == {
        "title": item["title"], "source": "뉴시스", "source_url": item["link"]}
    db.data["articles"][key].update(ai_summary="과거 발췌", image_url="사진", view_count=4)
    article = asyncio.run(svc.get_article_by_id(key))["data"]["article"]
    assert "ai_summary" not in article and "image_url" not in article and "view_count" not in article


def test_default_budget_article_cap_is_zero_and_custom_cap_applies(monkeypatch):
    b = AiBudget(limit=18, today="d", store=Mem())
    assert not b.try_acquire("article")
    b2 = AiBudget(limit=18, today="d", store=Mem(), per_kind={"article": 2})
    assert b2.try_acquire("article") and b2.try_acquire("article") and not b2.try_acquire("article")
