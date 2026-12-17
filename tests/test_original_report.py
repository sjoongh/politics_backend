from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from scripts.report import release
from services import report_writer
from utils.edition import select_top_issues
from utils.issue_rules import to_summary
from utils.original_report import Assignment, Draft, Statute, Vote, fingerprint, public_report


def assignment():
    return Assignment(issue_id="i1", sources=[Statute(kind="statute", law="인사청문회법", article=6)])


def article():
    return {"headline": "국회가 인사청문을 마쳐야 하는 기간은",
            "paragraphs": [{"text": "인사청문 기한은 제출한 날부터 20일이다.", "refs": [1]},
                           {"text": "보고서 송부를 다시 요청할 수도 있다.", "refs": [1]}]}


EVIDENCE = ["인사청문회법 제6조 국회는 제출일부터 20일 이내에 마쳐야 한다. 송부 요청 가능."]


def valid_draft():
    return Draft(**assignment().model_dump(), story=article(), evidence_sha256=fingerprint(EVIDENCE))


def test_extract_only_requested_law():
    ref = assignment().sources[0]
    html = """<table><thead><tr><td><span class="ble">인사청문회법</span>
    [시행 2026. 9. 8.] [법률 제21884호]</td></tr></thead></table><p>관련 보도</p>
    <div class="lawcon">제6조(제목) <span class="sfon">개정 이력</span>법률 본문</div>"""
    assert report_writer.statute_text(ref, html) == "인사청문회법 제6조(제목) 법률 본문"
    for bad in ["제60조", "제6조의2", "제5조"]:
        with pytest.raises(ValueError):
            report_writer.statute_text(ref, html.replace("제6조", bad))
    with pytest.raises(ValueError):
        report_writer.statute_text(ref, html.replace("2026.", "2999."))
    for source in [{"kind": "rss"}, {"kind": "gov_policy"}, {**ref.model_dump(), "url": "https://other"},
                   {**ref.model_dump(), "ai_summary": "언론사 본문"}]:
        with pytest.raises(ValidationError):
            Assignment(issue_id="i1", sources=[source])


def test_vote_limits_inputs_and_does_not_infer_passage():
    ref = Vote(kind="vote", bill_id="PRC_" + "A" * 30)
    row = {"type": "assembly_vote", "actor_type": "assembly", "law_name": "관세법",
           "url": ref.url, "issue_ids": ["i1"], "published_at": "2026-01-01",
           "summary": "보도 요약", "vote": {"result": "가결", "bill_id": ref.bill_id,
                                       "yes": 174, "no": 84, "abstain": 7}}
    text = report_writer.vote_text(ref, "i1", row)
    assert "174표" in text and "가결" not in text and "보도" not in text
    for bad in [{"link_status": "pending"}, {"issue_ids": ["other"]}, {"url": "https://other"},
                {"vote": {**row["vote"], "no": -1}}]:
        with pytest.raises(ValueError):
            report_writer.vote_text(ref, "i1", {**row, **bad})
    draft = Draft(issue_id="i1", sources=[ref], evidence_sha256=fingerprint([text]),
                  story={**article(), "headline": "관세법 개정안 가결"})
    with pytest.raises(ValueError, match="추정"):
        draft.check_evidence([text])


def test_direct_writing_checks():
    with pytest.raises(ValueError, match="공식 자료"):
        report_writer.prepare(assignment(), EVIDENCE, [])
    for bad in [{"refs": []}, {"refs": [2]}, {"text": "기한은 25일이다."},
                {"text": EVIDENCE[0]}, {"text": "https://other.test"}]:
        data = article()
        data["paragraphs"][0].update(bad)
        with pytest.raises(ValueError):
            Draft(**assignment().model_dump(), story=data,
                  evidence_sha256=fingerprint(EVIDENCE)).check_evidence(EVIDENCE)


def test_review_and_public_contract():
    draft = valid_draft()
    ref = Mock(id="i1")
    batch = Mock()
    ref.get.return_value = SimpleNamespace(to_dict=lambda: {"active": True},
                                          update_time=datetime.now(timezone.utc))
    digest = fingerprint(draft.model_dump())
    with pytest.raises(ValueError, match="변경"):
        draft.check_evidence(["다른 조문"])
    with pytest.raises(ValueError, match="검수"):
        release(ref, draft, "0" * 64, 0, batch=batch)
    with pytest.raises(ValueError, match="버전"):
        release(ref, draft, digest, 1, batch=batch)
    batch.commit.assert_not_called()
    assert public_report("i1", draft.model_dump()) is None
    release(ref, draft, digest, 0, batch=batch)
    batch.commit.assert_called_once()
    raw = batch.update.call_args.args[1]["published_report"]
    internal = batch.create.call_args.args[1]
    assert internal["sources"][0]["law"] == "인사청문회법"
    assert "sources" not in raw and "refs" not in raw["paragraphs"][0]
    assert public_report("other", raw) is None
    report = public_report("i1", raw)
    assert report["revision"] == 1 and not report["sources"] and public_report("i1", internal) == report
    assert "evidence_sha256" not in report
    issue = {"id": "i1", "title": "인사청문회", "summary": "오래된 요약", "published_report": raw,
             "digest": {"last_activity_at": "2026-12-15"}}
    assert to_summary(issue)["summary"] == draft.story.headline
    assert select_top_issues([issue], "2026-12-15")[0]["has_report"]
    assert "has_report" not in to_summary({**issue, "published_report": draft.model_dump()})


def test_restore_law_suffix_only_for_exact_assembly_title():
    ref = Vote(kind="vote", bill_id="PRC_" + "A" * 30)
    stem = "공원, 하천 관리에 관한"
    row = {"type": "assembly_vote", "actor_type": "assembly", "law_name": stem,
           "title": f"표결: {stem} 법률안(위원장)", "issue_ids": ["i1"], "url": ref.url,
           "published_at": "2026-01-01", "vote": {"bill_id": ref.bill_id, "yes": 150, "no": 100, "abstain": 5}}
    assert stem + " 법률 관련 안건" in report_writer.vote_text(ref, "i1", row)
    for invalid in ({"procedural": True}, {"title": ""}, {"title": f"표결: {stem} 결의안"},
                    {"title": f"표결: {stem} 법률안 철회"}, {"law_name": "다른 관리에 관한"},
                    {"title": f"표결: {stem} 법률안(회기결정의 건)"}):
        with pytest.raises(ValueError, match="법률 표결"):
            report_writer.vote_text(ref, "i1", {**row, **invalid})
