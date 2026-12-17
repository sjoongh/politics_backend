from datetime import date, datetime, timezone
from unittest.mock import Mock

import pytest

from scripts import collection_watch as watch, daily_report as daily
from utils.edition import build_edition
from utils.issue_topics import related_statutes
from utils.original_report import Assignment, PressRecord, Story
from utils.source_links import approved_for
from services.report_writer import prepare


DAY = date(2026, 12, 16)
NOW = datetime(2026, 12, 15, 15, 0, tzinfo=timezone.utc)
OLD = "2026-12-15T12:00:00Z"
RECENT = "2026-12-15T14:30:00Z"
RUN = dict(status="completed", conclusion="success", createdAt=OLD, updatedAt=OLD)


@pytest.mark.parametrize("latest,runs,status", [
    ("2026-12-15 13:45:00", [RUN], "fresh"),
    (OLD, [], "unknown"),
    (OLD, [RUN, dict(RUN, status="queued")], "busy"),
    (OLD, [dict(RUN, status="in_progress")], "busy"),
    (OLD, [dict(RUN, updatedAt=RECENT)], "recent"),
    (OLD, [dict(RUN, createdAt=RECENT, conclusion="failure")], "recent"),
    (OLD, [RUN], "delayed"),
])
def test_watchdog(latest, runs, status):
    assert watch.decision(NOW, latest, runs) == status


def test_dispatch_only_on_stale_and_explicit_flag(monkeypatch):
    import json
    gh = Mock(return_value=json.dumps([RUN]))
    response = Mock()
    monkeypatch.setattr(watch.httpx, "get", lambda *a, **kw: response)
    monkeypatch.setattr(watch, "gh", gh)
    for latest, allow in [(OLD, False), (RECENT, True), (OLD, True)]:
        response.json.return_value = {"success": True, "data": {"articles": [{"published_at": latest}]}}
        watch.check(NOW, allow)
    assert [c.args for c in gh.call_args_list if c.args[0] == "workflow"] == [
        ("workflow", "run", "news-collect.yml", "--ref", "main")]
    response.json.return_value = {"success": False}
    with pytest.raises(ValueError):
        watch.check(NOW, True)
    assert gh.call_count == 4


def issue(idx, title="김가람 탄핵"):
    return {"id": f"i{idx}", "active": True, "title": title, "auto_key": f"news:{idx}",
            "digest": {"rank": 10-idx, "last_activity_at": OLD},
            "article_ids": [str(n) for n in range(10)]}


def test_today_dedup_needs_event_and_substantial_overlap():
    rows = [issue(1), issue(2, "‘김가람 탄핵은 부당’ 논란"), issue(3, "김가람 청문회"),
            issue(4, "박나래 탄핵"), issue(5, "탄핵 반대"), issue(6), issue(7), issue(8)]
    rows[5]["article_ids"] = ["1", "2", "12", "13", "14"]
    rows[6]["auto_key"] = "bill:same"
    rows[7]["article_ids"] = ["1", "2"]
    edition = build_edition("2026-12-15", rows, [], None)
    assert [r["id"] for r in edition["top_issues"]] == ["i1", "i3", "i4"]
    assert edition["duplicate_issue_ids"] == ["i2"]
    assert edition["other_issue_ids"] == ["i5", "i6", "i7", "i8"]
    assert all(r["active"] for r in rows)
    assert not build_edition("2026-12-16", rows, [], None)["duplicate_issue_ids"]


def test_same_rank_uses_list_order_even_when_loaded_in_reverse():
    rows = [issue(2), issue(1), issue(3, "박나라 청문회")]
    for row in rows:
        row["digest"]["rank"] = 19.992
    for order in (rows, rows[::-1]):
        edition = build_edition("2026-12-15", order, [], None)
        assert [r["id"] for r in edition["top_issues"]] == ["i1", "i3"]
        assert edition["duplicate_issue_ids"] == ["i2"]


def test_laws_use_relevant_context_not_generic_keywords():
    hearing = issue(1, "김가람 청문회")
    assert not related_statutes(hearing, ["김가람 청문회", "다른 장관 후보자 인사청문회"])
    assert not related_statutes(issue(2), ["미국 국회 김가람 탄핵"])
    assert not related_statutes(issue(3, "대통령 탄핵"), ["국회 대통령 탄핵"])
    refs = related_statutes(hearing, ["김가람 장관 후보자 인사청문회"])
    assert [s.label for s in refs] == ["국회법 제65조의2", "인사청문회법 제6조"]
    assert all(s.url.startswith("https://www.law.go.kr/") for s in refs)
    assert [s.label for s in related_statutes(issue(2), ["국회 김가람 탄핵안"])] == [
        "대한민국헌법 제65조", "국회법 제130조"]


def test_link_mirror_does_not_override_specific_status():
    source = {"issue_id": "ok", "link_status": "auto", "issue_ids": ["ok", "no", "later"],
              "links": [{"issue_id": "ok", "status": "auto"}, {"issue_id": "no", "status": "rejected"},
                        {"issue_id": "later", "status": "pending"}]}
    assert approved_for(source, "ok")
    assert not approved_for(source, "no") and not approved_for(source, "later")


def test_midnight_candidates_skip_existing_inactive_published_and_old():
    rows = [issue(1), issue(2), dict(issue(3, "박가람 탄핵"), published_report={"revision": 1}),
            dict(issue(4, "김나라 청문회"), active=False), issue(5, "홍나라 청문회"),
            dict(issue(6, "김하늘 탄핵"), digest={"last_activity_at": "2026-12-12"})]
    assert [r["id"] for r in daily.candidates(rows, DAY, {"i1"})] == ["i5"]


@pytest.mark.parametrize("changed", [False, True])
def test_daily_only_saves_one_verified_local_draft(tmp_path, monkeypatch, changed):
    evidence = ["공식 국회 절차", "공식 헌법 규정", "첫 매체의 보도", "다른 매체의 보도"]
    refs = related_statutes(issue(1), ["국회 김가람 탄핵안"])
    task = Assignment(issue_id="i1", sources=refs)
    records = [PressRecord(article_id=str(n), outlet="매체"+str(n), title="제목", url=f"https://test/{n}",
                           fetched_at=NOW, body_sha256=str(n)*64) for n in [1, 2]]
    packet = prepare(task, evidence, records)
    story = Story(headline="사건의 경과와 법률 절차", paragraphs=[
        {"text": "사건의 경과를 확인했다.", "refs": [3, 4]}, {"text": "법적 절차를 살펴봤다.", "refs": [1, 2]}])
    write, save = Mock(return_value=story), Mock(return_value=tmp_path / "result.json")
    monkeypatch.setattr(daily, "FOLDER", tmp_path)
    monkeypatch.setattr(daily, "ranked", lambda: [issue(1)])
    monkeypatch.setattr(daily, "materials", lambda i: (packet, evidence))
    monkeypatch.setattr(daily, "write_story", write)
    monkeypatch.setattr(daily, "research", lambda p: (records, evidence + ["변경"] if changed else evidence))
    monkeypatch.setattr(daily, "save_draft", save)
    pack = Mock(return_value=tmp_path / "result.review")
    monkeypatch.setattr(daily, "save_pack", pack)
    assert daily.daily(DAY) == "candidate i1"
    assert not write.called and not save.called
    assert not pack.called
    assert daily.daily(DAY, True) == ("skip-unverified" if changed else "draft result.json review result.review/index.html")
    assert daily.daily(DAY, True) == "already-checked"
    assert write.call_count == 1 and save.call_count == int(not changed)
    assert pack.call_count == int(not changed)
    if not changed:
        pack.assert_called_once_with(save.call_args.args[0], evidence, tmp_path / "result.json", DAY)


def test_daily_no_generation_without_materials(tmp_path, monkeypatch):
    monkeypatch.setattr(daily, "FOLDER", tmp_path)
    monkeypatch.setattr(daily, "ranked", lambda: [issue(1)])
    monkeypatch.setattr(daily, "materials", Mock(side_effect=ValueError))
    monkeypatch.setattr(daily, "write_story", Mock(side_effect=AssertionError))
    assert daily.daily(DAY, True) == "skip-insufficient"


def test_retry_reads_only_and_omit_sensitive_message(tmp_path, monkeypatch, capsys):
    errors = daily.api_errors
    error = errors.RetryError("secret", errors.ServiceUnavailable("private"))
    monkeypatch.setattr(daily, "FOLDER", tmp_path)
    monkeypatch.setattr(daily.time, "sleep", Mock())
    ranked = Mock(side_effect=[error, [issue(1)]])
    monkeypatch.setattr(daily, "ranked", ranked)
    monkeypatch.setattr(daily, "materials", Mock(return_value=("packet", [])))
    monkeypatch.setattr(daily, "writing_materials", Mock(return_value={}))
    write = Mock(return_value="story")
    monkeypatch.setattr(daily, "write_story", write)
    verify = Mock(side_effect=[error, error])
    monkeypatch.setattr(daily, "research", verify)
    with pytest.raises(errors.RetryError):
        daily.daily(DAY, True)
    assert daily.daily(DAY, True) == "already-checked"
    assert ranked.call_count == verify.call_count == 2 and write.call_count == 1
    log = capsys.readouterr().err
    assert "ranked retry RetryError ServiceUnavailable" in log and "verify failed" in log
    assert "secret" not in log and "private" not in log


def test_no_retry_for_permission_failure_or_invalid_input(monkeypatch):
    for exc in [daily.api_errors.PermissionDenied("denied"), ValueError("invalid")]:
        read = Mock(side_effect=exc)
        with pytest.raises(type(exc)):
            daily.read_with_retry("materials", read)
        read.assert_called_once()


def test_invalid_materials_do_not_reserve_writer(tmp_path, monkeypatch):
    monkeypatch.setattr(daily, "FOLDER", tmp_path)
    monkeypatch.setattr(daily, "ranked", lambda: [issue(1)])
    monkeypatch.setattr(daily, "materials", Mock(return_value=("packet", [])))
    monkeypatch.setattr(daily, "writing_materials", Mock(side_effect=ValueError))
    monkeypatch.setattr(daily, "write_story", Mock(side_effect=AssertionError))
    assert daily.daily(DAY, True) == "skip-insufficient"
    assert not list(tmp_path.glob(".daily-*"))


@pytest.mark.parametrize("stage", ["write", "verify", "compose"])
def test_failed_stage_is_recorded_without_details(stage, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(daily, "FOLDER", tmp_path)
    monkeypatch.setattr(daily, "ranked", lambda: [issue(1)])
    monkeypatch.setattr(daily, "materials", lambda row: ("packet", []))
    monkeypatch.setattr(daily, "writing_materials", Mock(return_value={}))
    steps = {"write": Mock(return_value="story"), "verify": Mock(return_value=([], [])), "compose": Mock()}
    steps[stage].side_effect = ValueError("confidential")
    monkeypatch.setattr(daily, "write_story", steps["write"])
    monkeypatch.setattr(daily, "research", steps["verify"])
    monkeypatch.setattr(daily, "compose", steps["compose"])
    assert daily.daily(DAY, True) == "skip-unverified"
    assert daily.daily(DAY, True) == "already-checked"
    steps["write"].assert_called_once()
    log = capsys.readouterr().err
    assert "skip-unverified " + stage in log and "confidential" not in log
