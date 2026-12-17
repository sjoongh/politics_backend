from datetime import date, timedelta
import json

from bs4 import BeautifulSoup
import pytest

from scripts import daily_report, follow_up
from services import checked_records, political_context as context
from utils.original_report import Assignment, CheckedRecord, HistoricalRecord, Statute

START = date(2023, 12, 31)
DUE = date(2024, 1, 31)
END = date(2024, 3, 31)
KEY = "a"*64


def entry(when, name, kind="record", summary="공동 위원회에 조사 일정을 제출했다."):
    ref = CheckedRecord(kind=kind, label="직접 확인한 자료 "+name, checked=when, url="https://example.org/"+name)
    return checked_records.Entry(ref=ref, summary=summary)


def setup_forecast(folder):
    p = dict(section="경쟁 가설", actor="시험정당", party="", text="시험정당은 조사를 요구할 수 있다.",
             refs=[1, 2], counter="공동조사에 동의할 수도 있다.", move="시험정당이 단독 조사를 요청한다.",
             supports="조사단을 독자적으로 구성한다.", weakens="공동 조사단을 구성한다.")
    with context.database(folder, write=True) as db:
        db.execute("INSERT INTO forecasts VALUES(?,?,?,?,?)", (KEY, "sample", START.isoformat(),
                   "조사단 구성에 관한 가설", json.dumps([p], ensure_ascii=False)))
        return context.index_entry(db, "sample", entry(DUE, "post"))


def judgment(key, **updates):
    return context.Assessment(**{**dict(issue="sample", digest=KEY, position=1, months=1, occurred=DUE,
                              observed="정당이 공동 조사를 제안했다.", verdict="불일치",
                              reason="단독 구성을 예상했으나 공동 구성을 택했다.", sources=[key]), **updates})


def test_same_issue_only_past_records_pinned_against_changes(tmp_path, monkeypatch):
    folder = tmp_path/"checked"
    monkeypatch.setattr(checked_records, "DIRECTORY", folder)
    folder.mkdir()
    for issue, when in (("sample", START), ("other", START), ("sample", DUE)):
        row = entry(when, issue+str(when))
        packet = checked_records.SourceFile(issue_id=issue, entries=[row])
        (folder/f"{issue}.{when}.json").write_text(packet.model_dump_json())
    assert not context.index_checked(tmp_path, DUE)
    assert not context.index_checked(tmp_path, DUE)
    base = Assignment(issue_id="sample", sources=[Statute(kind="statute", law="국회법", article=130)])
    assert context.with_history(base, START, tmp_path) == base
    mixed = context.with_history(base, DUE, tmp_path)
    assert len(mixed.sources) == 2
    past = mixed.sources[-1]
    assert isinstance(past, HistoricalRecord) and past.ref.checked == START
    assert context.historical_text("sample", past) == row.summary
    with pytest.raises(ValueError, match="해당 이슈"):
        context.historical_text("other", past)
    with context.database(tmp_path, write=True) as db:
        assert db.execute("SELECT COUNT(*) FROM facts").fetchone()[0] == 3
        db.execute("UPDATE facts SET entry=? WHERE id=?", (entry(START, "different").model_dump_json(), past.digest))
    with pytest.raises(ValueError, match="달라졌"):
        context.historical_text("sample", past)


def test_month_ends_and_missed_job(tmp_path):
    assert context.checkpoint(START, 1) == DUE
    assert context.checkpoint(date(2024, 1, 31), 1) == date(2024, 2, 29)
    assert context.checkpoint(date(2025, 1, 31), 1) == date(2025, 2, 28)
    setup_forecast(tmp_path)
    assert context.due_issues(tmp_path, START) == []
    assert context.due_issues(tmp_path, DUE) == ["sample"]
    calls = []
    def load(issue):
        calls.append(issue)
        row = dict(issue_id=issue, link_status="confirmed", title="추가 공식 발표", published_at=str(DUE),
                   url="https://example.org/latest", body="저장하지 않는 본문")
        return [row, dict(row, link_status="rejected", title="거절됨"), dict(row, title="시간 밖", published_at=str(START)),
                dict(row, title="대상 아님", issue_id="other"), dict(row, url="javascript:void(0)", title="위험 주소")]
    context.collect_leads(tmp_path, END + timedelta(days=5), load)
    assert calls == ["sample"] and not context.due_issues(tmp_path, END + timedelta(days=6))
    html = follow_up.save_follow_up(tmp_path, END + timedelta(days=5)).read_text()
    assert "추가 공식 발표" in html and "검토 대기" in html and "일치 0" in html
    assert all(s not in html for s in ("저장하지 않는 본문", "거절됨", "시간 밖", "대상 아님", "위험 주소"))


@pytest.mark.parametrize("update", [
    {"months": 3}, {"position": 2}, {"occurred": START}, {"occurred": END}, {"issue": "different"},
    {"digest": "b"*64}, {"sources": ["fake"]},
])
def test_reject_wrong_subject_future_or_unverified_assessment(tmp_path, update):
    key = setup_forecast(tmp_path)
    with pytest.raises(ValueError):
        context.assess(tmp_path, judgment(key, **update), DUE)


def test_no_post_hoc_verdict_without_appropriate_evidence(tmp_path):
    key = setup_forecast(tmp_path)
    with pytest.raises(ValueError, match="점검일"):
        context.assess(tmp_path, judgment(key), DUE - timedelta(days=1))
    with context.database(tmp_path, write=True) as db:
        poll = context.index_entry(db, "sample", entry(DUE, "poll", kind="survey"))
        prior = context.index_entry(db, "sample", entry(START, "prior"))
        other = context.index_entry(db, "other", entry(DUE, "post"))
    for invalid in (poll, prior, other):
        with pytest.raises(ValueError):
            context.assess(tmp_path, judgment(invalid), DUE)
    with pytest.raises(ValueError, match="동일한 메모"):
        context.assess(tmp_path, judgment(key), DUE)


def test_failed_linked_source_lookup_stays_due(tmp_path):
    setup_forecast(tmp_path)
    def offline(_):
        raise OSError("접근 실패")
    assert context.collect_leads(tmp_path, END, offline) == ["OSError"]
    assert context.due_issues(tmp_path, END) == ["sample"]
    assert context.collect_leads(tmp_path, END + timedelta(days=1), lambda _: []) == []
    assert context.due_issues(tmp_path, END + timedelta(days=1)) == []


def test_disconfirmed_result_survives_correction_without_double_counting(tmp_path):
    key = setup_forecast(tmp_path)
    context.assess(tmp_path, judgment(key), DUE)
    context.assess(tmp_path, judgment(key), DUE)
    page = follow_up.save_follow_up(tmp_path, DUE)
    assert "불일치 1" in page.read_text() and "이전 판정" not in page.read_text()
    context.assess(tmp_path, judgment(key, verdict="혼재", reason="두 방식의 조사가 함께 추진됐다."), END)
    text = BeautifulSoup(follow_up.save_follow_up(tmp_path, END).read_text(), "html.parser").text
    assert "불일치 0" in text and "혼재 1" in text and "검토 대기 1" in text
    assert "이전 판정" in text and "단독 구성을 예상했으나" in text
    with context.database(tmp_path) as db:
        assert db.execute("SELECT COUNT(*) FROM reviews").fetchone()[0] == 2


def test_follow_up_runs_even_if_already_drafted_without_more_model_calls(tmp_path, monkeypatch):
    setup_forecast(tmp_path)
    (tmp_path/f".daily-{DUE}").touch()
    monkeypatch.setattr(daily_report, "FOLDER", tmp_path)
    monkeypatch.setattr(daily_report, "ranked", lambda: [])
    monkeypatch.setattr(daily_report, "write_story", lambda *_: pytest.fail("추가 모델 호출"))
    called = []
    monkeypatch.setattr(follow_up, "collect_leads", lambda folder, day: called.append(day))
    assert daily_report.daily(DUE) == "no-candidate" and not called
    assert daily_report.daily(DUE, True) == "already-checked" and called == [DUE]
    assert (tmp_path/"follow-up.html").exists()
