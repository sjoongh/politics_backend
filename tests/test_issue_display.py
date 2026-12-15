import asyncio
from copy import deepcopy

import services.issue_digest_service as digest
import services.issue_service as service
import services.news_issue_service as news
from tests.test_issue_digest_service import WriteDB
from tests.test_review_fixes import _ctx
from utils.edition import _snapshot
from utils.issue_display import display_title, topic_heading
from utils.issue_rules import to_summary


def sample():
    return ({"id": "i", "title": "‘김가람 사퇴’ 논란", "auto_key": "news:i", "auto_generated": True,
             "entities": {"people": ["김가람"]}, "article_ids": ["a", "b"]},
            {"a": {"title": "집회에서 ‘김가람 사퇴’ 촉구", "source": "매체가"},
             "b": {"title": "‘김가람 사퇴하라’", "source": "매체나"}})


def test_only_linked_distinct_evidence():
    issue, articles = sample()
    assert topic_heading(issue, articles)["label"] == "김가람 사퇴 요구"
    assert not topic_heading(dict(issue, article_ids=["a"]), articles)
    assert not topic_heading(dict(issue, auto_generated=False), articles)
    assert not topic_heading(dict(issue, auto_key="bill:i"), articles)
    for change in [{"source": "매체가: 정치"}, {"source": ""}, {"title": articles["a"]["title"]},
                   {"title": "김가람, 박가람 사퇴 요구"}, {"title": "김가람 사퇴 부인"}]:
        assert not topic_heading(issue, {**articles, "b": {**articles["b"], **change}})


def test_ambiguous_subject_or_other_person():
    issue, articles = sample()
    issue.update(title="‘초고속 임명’ 논란", entities={"people": ["김가람", "박가람"]})
    articles["a"]["title"] = "김가람 장관 임명, 박가람 장관 임명"
    articles["b"]["title"] = "김가람 박가람 장관 임명"
    assert topic_heading(issue, articles)["label"] == "박가람 장관 임명"
    articles["b"]["title"] = "김가람 행안부 장관 임명과 박가람 장관 임명"
    assert not topic_heading(issue, articles)


def test_detail_list_edition_share_counts_without_changing_past_editions(monkeypatch):
    issue, articles = sample()
    issue.update(digest={"counts": {"media": 1, "bill": 1}}, article_meta={
        "b": {"at": "2026-12-15T03:00:00Z"}, "a": {"at": "2026-12-15T01:00:00Z"}})
    past = _snapshot(issue)
    issue["topic_heading"] = topic_heading(issue, articles)
    db = WriteDB({"issues": {"i": deepcopy(issue)}, "articles": articles, "source_items": {}})
    monkeypatch.setattr(service, "db", db)
    current = _snapshot(issue)
    public = to_summary(issue)
    detail = service.IssueService.get_detail("i")["data"]
    for row in (current, public, detail):
        assert row["media_at"] == "2026-12-15T03:00:00Z"
        assert row["display_title"] == "김가람 사퇴 요구" and row["title"] == issue["title"]
        assert "topic_heading" not in row
    assert current["counts"] == public["digest"]["counts"] == detail["digest"]["counts"] == {"media": 2, "bill": 1}
    assert issue["digest"]["counts"]["media"] == 1 and "display_title" not in past
    assert not display_title(dict(issue, title="수정된 제목"))
    assert not display_title(dict(issue, article_ids=["a"]))


def test_same_id_recollection_uses_updated_context_for_digest_and_edition(monkeypatch):
    db = WriteDB({"issues": {}, "articles": {}, "source_items": {}})
    monkeypatch.setattr(news, "db", db)
    monkeypatch.setattr(digest, "db", db)
    monkeypatch.setattr(news, "should_merge", lambda *args: False)
    monkeypatch.setattr(news, "cluster_articles", lambda arts, **kw: [
        {"names": ["김가람"], "phrase_tokens": [], "article_ids": [a["id"] for a in arts],
         "count": len(arts), "sources": len(arts)}])
    arts = [{"id": str(i), "title": "김가람 ‘김가람 사퇴’ 촉구", "source": f"매체{i}",
             "created_at": f"2026-12-15T0{i}:00:00Z"} for i in range(3)]
    first = _ctx([], arts[:2])
    res = asyncio.run(news.news_issue_service.generate_news_issues(ctx=first))
    key = res["data"]["issue_ids"][0]
    second = _ctx(deepcopy(first.active_issues()), arts)
    res = asyncio.run(news.news_issue_service.generate_news_issues(ctx=second))
    assert res["data"]["updated"] == 1 and second.changed_issue_ids == [key]
    digest.issue_digest_service.refresh(ctx=second)
    live = db.data["issues"][key]
    edition = _snapshot(second.active_issues()[0])
    assert len(live["article_meta"]) == live["digest"]["counts"]["media"] == edition["counts"]["media"] == 3
    assert edition["media_at"] == "2026-12-15T02:00:00Z"
    assert len(first.active_issues()[0]["article_meta"]) == 2
