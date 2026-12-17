from datetime import date
from io import BytesIO
import json
from urllib.parse import parse_qs, urlsplit

from PIL import Image
import pytest

from scripts.review_pack import save_pack
from services.briefing_cards import card, posts
from services.reader_notes import CUSTOMS, CUSTOMS_BILL, JUDGES, MINISTERS, note_for
from utils.original_report import Draft, Statute, Vote, fingerprint


DAY = date(2026, 12, 16)
TEXTS = ["법령 절차의 근거", "소추 절차"]
JUDGE_REFS = [Statute(kind="statute", law="대한민국헌법", article=65),
              Statute(kind="statute", law="국회법", article=130)]


def sample(first="대법원장 탄핵을 두고 국회에서 논의가 있었다.", refs=JUDGE_REFS):
    return Draft(issue_id="issue_news_123", sources=refs, evidence_sha256=fingerprint(TEXTS),
                 story={"headline": "국회 절차와 쟁점 & 검토",
                        "paragraphs": [{"text": first, "refs": [1]},
                                       {"text": "절차와 시점을 따져본다.", "refs": [len(refs)]}]})


def test_match_uses_exact_laws_and_role_or_bill_id():
    assert note_for(sample()) == JUDGES
    assert note_for(sample("국무위원 탄핵을 두고 여야가 논의를 이어갔다.")) is None
    refs = [Statute(kind="statute", law="국회법", article=65, sub=2),
            Statute(kind="statute", law="인사청문회법", article=6)]
    assert note_for(sample(refs=refs)) is None
    assert note_for(sample("장관 후보자의 인사청문회가 열렸다.", refs)) == MINISTERS
    assert note_for(sample("총리 후보자의 청문회가 열렸다.", refs)) is None
    assert note_for(sample("관세법 표결이 있었다.", [Vote(kind="vote", bill_id=CUSTOMS_BILL)])) == CUSTOMS
    assert note_for(sample("관세법 표결이 있었다.", [Vote(kind="vote", bill_id="PRC_"+"0"*30)])) is None


@pytest.mark.parametrize("note", [CUSTOMS, MINISTERS, JUDGES])
def test_render_uses_all_five_rows_and_preserves_qualifiers(note):
    assert "?" not in note.heading + note.comparison
    captions = posts("sample", "기사 제목", note, "기사 본문")
    assert all("?" not in p["text"] and "멈출까" not in p["text"] for p in captions)
    assert len(note.rows) == 5
    assert {"한국", "미국", "일본", "스위스"} <= {r.place for r in note.rows}
    assert all(r.url.startswith("https://") and r.scope and r.source for r in note.rows)
    for comparison in (None, note):
        data = card(note.heading, note.answer, note.checked, comparison=comparison)
        with Image.open(BytesIO(data)) as image:
            assert image.size == (1080, 1350)
            image.verify()


def test_pack_only_writes_review_files_and_keeps_prior_edits(tmp_path):
    draft = sample()
    path = tmp_path / "original.draft.json"
    raw = draft.model_dump_json()
    path.write_text(raw)
    out = save_pack(draft, TEXTS, path, DAY)
    assert {p.name for p in out.iterdir()} == {"card.png", "comparison.png", "posts.json", "index.html"}
    html = (out / "index.html").read_text()
    assert "&amp; 검토" in html and "미발행 초안" in html and JUDGES.heading in html
    data = json.loads((out / "posts.json").read_text())
    assert data["status"] == "draft"
    assert len(data["posts"]) == 7
    assert {row["channel"] for row in data["posts"]} == {
        "X", "Threads", "Instagram", "Facebook", "네이버 블로그", "LinkedIn", "카카오톡 채널"}
    urls = [urlsplit(row["url"]) for row in data["posts"]]
    assert all(u.hostname == "koreanpolitical.web.app" and u.path == "/issues/issue_news_123" for u in urls)
    assert len({parse_qs(u.query)["utm_source"][0] for u in urls}) == 7
    assert "evidence_sha256" not in html and "body_sha256" not in json.dumps(data)
    assert save_pack(draft, TEXTS, path, DAY) == out
    (out / "posts.json").write_text("edited")
    with pytest.raises(ValueError, match="덮어"):
        save_pack(draft, TEXTS, path, DAY)
    assert path.read_text() == raw and (out / "posts.json").read_text() == "edited"


def test_no_unsupported_effect_or_comparison(tmp_path):
    draft = sample("헌법 조항의 적용 범위가 쟁점이다.")
    path = tmp_path / "raw.json"
    path.write_text(draft.model_dump_json())
    out = save_pack(draft, TEXTS, path, DAY)
    assert not (out / "comparison.png").exists()
    assert "추가 근거" in (out / "index.html").read_text()
    assert "스위스" not in (out / "posts.json").read_text()
    assert len(posts("i", "가"*90, None, "나"*450)[0]["text"]) == 90


def test_no_pack_on_unverified_or_mismatched_material(tmp_path):
    path = tmp_path / "raw.json"
    path.write_text(sample().model_dump_json())
    with pytest.raises(ValueError, match="원자료"):
        save_pack(sample(), ["changed"], path, DAY)
    with pytest.raises(ValueError, match="저장된 초안"):
        save_pack(sample("다른 원고의 본문이다."), TEXTS, path, DAY)
    assert list(tmp_path.iterdir()) == [path]


def test_daily_rehearsal_keeps_article_when_graphics_fail(monkeypatch, tmp_path):
    from scripts import daily_report as daily
    from services.report_writer import prepare
    from utils.original_report import Assignment, PressRecord
    from datetime import datetime, timezone

    task = Assignment(issue_id="demo", sources=JUDGE_REFS)
    records = [PressRecord(article_id=str(i), outlet=f"테스트매체{i}", title="검증용",
                           url=f"https://example.invalid/{i}", fetched_at=datetime.now(timezone.utc),
                           body_sha256=str(i) * 64) for i in (1, 2)]
    evidence = TEXTS + ["처음 보도", "둘째 보도"]
    research = prepare(task, evidence, records)
    story = sample().story
    story.paragraphs[0].refs = [1, 3, 4]
    path = tmp_path / "demo.draft.json"

    def save(draft):
        path.write_text(draft.model_dump_json())
        return path

    def fail(*args):
        raise OSError("카드 생성 실패")

    monkeypatch.setattr(daily, "FOLDER", tmp_path)
    monkeypatch.setattr(daily, "ranked", lambda: [])
    monkeypatch.setattr(daily, "candidates", lambda *args: [{"id": "demo"}])
    monkeypatch.setattr(daily, "materials", lambda _: (research, evidence))
    monkeypatch.setattr(daily, "write_story", lambda _: story)
    monkeypatch.setattr(daily, "research", lambda _: (records, evidence))
    monkeypatch.setattr(daily, "save_draft", save)
    monkeypatch.setattr(daily, "save_pack", fail)
    with pytest.raises(OSError):
        daily.daily(DAY, True)
    assert daily.daily(DAY, True) == "already-checked"
    draft = Draft.model_validate_json(path.read_bytes())
    assert draft.story == story
    review = save_pack(draft, evidence, path, DAY)
    assert (review / "index.html").is_file()
    assert all(r.outlet not in (review / "posts.json").read_text() for r in records)
