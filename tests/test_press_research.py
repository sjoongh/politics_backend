from io import StringIO
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from scripts import report
from services import press_research, report_writer
from tests.test_issue_service_detail import FakeDB
from tests.test_original_report import EVIDENCE, article, assignment
from utils.article_fetch import fetch_article_text, publisher
from utils.original_report import Draft, Story, fingerprint, public_report


@pytest.fixture
def news(monkeypatch):
    articles, bodies = {}, {}
    for key, host, body in [
        ("a", "news.sbs.co.kr", "청문회 요청안 접수 소식"),
        ("b", "news.sbs.co.kr", "청문회 요청안 후속"),
        ("c", "www.hani.co.kr", "청문회 요청안 접수 소식"),
        ("d", "www.yna.co.kr", "청문회와 무관한 여론조사"),
        ("e", "www.newsis.com", "요청안 관련 청문회 절차 설명"),
    ]:
        url = f"https://{host}/{key}"
        articles[key] = {"source_url": url, "title": "청문회 요청안 " + key, "ai_summary": "기존 요약"}
        bodies[url] = body
    issue = {"title": "청문회 요청안", "active": True, "article_ids": list(articles)}
    db = FakeDB({"articles": articles, "issues": {"i1": issue}})
    monkeypatch.setattr(press_research, "fetch_article_text", bodies.__getitem__)
    return db, bodies


def test_selection_recheck_and_changed_sources(news):
    db, bodies = news
    records, texts = press_research.collect_press("i1", db=db)
    assert [r.article_id for r in records] == ["a", "e"]
    assert "기존 요약" not in str(texts)
    db.data["issues"]["i1"]["article_ids"].reverse()
    assert press_research.collect_press("i1", saved=records, db=db) == (records, texts)
    for ids in [["a"], ["a", "b"], ["a", "c"], ["a", "outside"]]:
        with pytest.raises(ValueError):
            press_research.collect_press("i1", selected=ids, db=db)
    bodies[records[0].url] += " 원문 수정"
    with pytest.raises(ValueError, match="재확인"):
        press_research.collect_press("i1", saved=records, db=db)


def test_insufficient_coverage_is_not_a_mixed_report(news):
    db, bodies = news
    bodies["https://www.newsis.com/e"] = "관련 없는 지지율"
    with pytest.raises(ValueError, match="두 곳 미만"):
        press_research.collect_press("i1", db=db)


def test_mixed_draft_review_and_private_history(news, monkeypatch, tmp_path, capsys):
    db, _ = news
    task = assignment()
    monkeypatch.setattr(report, "evidence_for", lambda _: EVIDENCE)
    monkeypatch.setattr(report, "collect_press", lambda *a, **k: press_research.collect_press(*a, db=db, **k))
    story = article()
    story["paragraphs"][1]["refs"] = [2, 3]
    import utils.gemini_rest as gemini
    gen = Mock(side_effect=AssertionError("기사 집필에서 Gemini를 호출하면 안 됩니다."))
    monkeypatch.setattr(gemini, "_generate", gen)
    monkeypatch.setattr(gemini, "budget", gen)
    path = tmp_path / "assignment.json"
    path.write_text(task.model_dump_json())
    monkeypatch.setattr(report, "__file__", str(tmp_path / "scripts/report.py"))
    monkeypatch.setattr("sys.argv", ["report", "prepare", str(path)])
    report.main()
    handoff = json.loads(capsys.readouterr().out)
    assert [d["번호"] for d in handoff["documents"]] == [1, 2, 3]
    assert all(t in str(handoff["documents"]) for t in (EVIDENCE[0], "접수 소식", "절차 설명"))
    assert "기존 요약" not in str(handoff)
    packet, = (tmp_path / "report-drafts").glob("*.research.json")
    assert handoff["file"] == str(packet) and "접수 소식" not in packet.read_text()
    monkeypatch.setattr("sys.argv", ["report", "draft", str(packet), "--story", "-"])
    monkeypatch.setattr("sys.stdin", StringIO(json.dumps(story)))
    report.main()
    gen.assert_not_called()
    saved, = (tmp_path / "report-drafts").glob("*.draft.json")
    preview = saved.with_suffix(".md").read_text()
    assert story["headline"] in preview and "접수 소식" not in preview and "refs" not in preview
    draft = Draft.model_validate_json(saved.read_text())
    assert "접수 소식" not in saved.read_text()
    monkeypatch.setattr("sys.argv", ["report", "review", str(saved)])
    report.main()
    digest = fingerprint(draft.model_dump(mode="json"))
    assert digest in capsys.readouterr().out

    ref, batch = Mock(id="i1"), Mock()
    ref.get.return_value = SimpleNamespace(to_dict=lambda: {"active": True},
                                           update_time=datetime.now(timezone.utc))
    report.release(ref, draft, digest, 0, batch=batch)
    batch.commit.assert_called_once()
    internal = batch.create.call_args.args[1]
    assert internal["press"][0]["outlet"] == "SBS"
    assert internal["story"]["paragraphs"][1]["refs"] == [2, 3]
    public = batch.update.call_args.args[1]["published_report"]
    for data in (public, public_report("i1", public), public_report("i1", internal)):
        assert data["headline"] == story["headline"]
        assert all(k not in str(data) for k in ["SBS", "newsis", "body_sha256", "접수 소식", "청문회 요청안 a"])
    assert "refs" not in str(public)
    records, evidence = report.research(task)
    research = report_writer.prepare(task, evidence, records)
    with pytest.raises(ValueError, match="변경"):
        report_writer.compose(research, [*evidence[:-1], "변경"], Story.model_validate(story))
    story["paragraphs"][1]["text"] = "보고서 송부를 요청할 수 있다. [2, 3]"
    with pytest.raises(ValueError, match="내부 참조"):
        report_writer.compose(research, evidence, Story.model_validate(story))
    story["paragraphs"][1]["refs"] = [2]
    with pytest.raises(ValueError, match="두 매체"):
        report_writer.compose(research, evidence, Story.model_validate(story))


def test_article_fetch_limits_redirect_and_extracts_body(monkeypatch):
    for bad in ["file:///a", "http://localhost", "https://www.hani.co.kr.example.com",
                "https://user@www.hani.co.kr", "https://www.hani.co.kr:9000"]:
        with pytest.raises(ValueError):
            publisher(bad)
    calls = []
    def response(request):
        calls.append(request.url.host)
        if request.url.path == "/redir":
            return httpx.Response(302, headers={"location": "http://127.0.0.1/"})
        html = "<html><body><article><p>" + ("청문회 요청안에 관해 국회가 설명했다. " * 20) + "</p></article></body></html>"
        return httpx.Response(200, headers={"content-type": "text/html"}, text=html)
    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(response), **kw))
    with pytest.raises(ValueError):
        fetch_article_text("https://www.hani.co.kr/redir")
    assert "요청안" in fetch_article_text("https://www.hani.co.kr/article")
    assert calls == ["www.hani.co.kr", "www.hani.co.kr"]
