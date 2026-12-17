from datetime import datetime
import json
from pathlib import Path

from bs4 import BeautifulSoup
import pytest

from scripts import daily_report as daily, report
from scripts.review_pack import save_pack
from services import checked_records as records
from services.report_writer import compose, prepare, writing_materials
from utils.edition import KST
from utils.original_report import (
    AnalysisStory, Assignment, CheckedRecord, Draft, PressRecord, Released, Statute, fingerprint, public_report,
)


@pytest.fixture
def packet(tmp_path, monkeypatch):
    today = datetime.now(KST)
    issue_id = "sample"
    task = Assignment(issue_id=issue_id, sources=[Statute(kind="statute", law="대한민국헌법", article=65)])
    monkeypatch.setattr(records, "DIRECTORY", tmp_path)
    path = tmp_path / f"{issue_id}.{today.date()}.json"
    source = CheckedRecord(kind="record", label="가상정당 대표 발표", url="https://example.org/notice",
                           party="가상정당", checked=today.date())
    row = records.Entry(ref=source, summary="가상정당은 국회가 조사를 해야 한다고 밝혔다.")
    path.write_text(records.SourceFile(issue_id=issue_id, entries=[row]).model_dump_json())
    mixed = records.with_records(task)
    press = [PressRecord(article_id=f"id{i}", outlet=f"시험언론{i}", title="비공개 기사 제목",
                         url=f"https://example.org/news{i}", fetched_at=today, body_sha256=str(i)*64)
             for i in (1, 2)]
    evidence = ["헌법 제65조 직무상 위반 요건", *records.checked_texts(mixed).values(),
                "국회 법사위에서 위법 여부를 논의했다.", "대안정당은 해당 논의에 반대했다."]
    data = [
        ("사건 경과", "", "국회에서 직무상 위반 여부를 논의했다.", [3, 4]),
        ("정당 입장", "가상정당", "가상정당은 진상 조사를 요청했다.", [2]),
        ("정당 입장", "대안정당", "대안정당이 논의에 반대했다.", [4]),
        ("검증과 반론", "", "조사 요구가 나온 사안에서 쟁점은 직무와의 관련성이다.", [1, 2, 3]),
        ("AI 분석", "", "행위의 내용이 확인돼야 책임을 판단할 수 있다.", [1, 3]),
        ("시나리오", "", "요건이 충족되면 국회가 소추를 의결할 수 있다.", [1]),
    ]
    story = dict(headline="국회의 소추 논의와 판단 기준",
                 paragraphs=[dict(section=s, party=a, text=t, refs=r) for s, a, t, r in data])
    return task, path, prepare(mixed, evidence, press), evidence, story


def test_local_records_are_scoped_and_rechecked(packet):
    task, path, research, evidence, raw = packet
    draft = compose(research, evidence, AnalysisStory(**raw))
    assert records.with_records(Assignment(issue_id="other", sources=task.sources)).sources == task.sources
    content = path.read_text()
    path.write_text(content.replace("가상정당은", "정정된 내용은"))
    updated = records.checked_texts(draft)
    with pytest.raises(ValueError, match="변경"):
        draft.check_evidence([evidence[0], *updated.values(), *evidence[2:]])
    path.write_text(content.replace("example.org/notice", "example.org/other"))
    with pytest.raises(ValueError, match="목록"):
        records.checked_texts(draft)
    path.write_text(content.replace('"sample"', '"other"'))
    with pytest.raises(ValueError, match="이슈"):
        records.with_records(task)
    path.rename(path.with_name("sample.2001-01-01.json"))
    assert records.with_records(task) == task
    with pytest.raises(ValueError, match="목록"):
        records.checked_texts(draft)


@pytest.mark.parametrize("index,change,reason", [
    (0, {"refs": [1]}, "법령만"),
    (0, {"text": "국회가 100표로 처리했다."}, "숫자"),
    (1, {"refs": [4]}, "해당 정당"),
    (1, {"party": "다른정당"}, "정당명"),
    (2, {"refs": [3]}, "정당을 확인"),
    (3, {"section": "사건 경과"}, "순서"),
    (4, {"refs": [3, 4]}, "공식 근거"),
    (4, {"refs": [2, 3]}, "공식 근거"),
    (4, {"text": "비공개 시험언론1 자료다."}, "내부 참조"),
    (5, {"text": "향후 결과는 정해졌다."}, "조건"),
])
def test_refuse_invalid_attribution_or_analysis(packet, index, change, reason):
    _, _, research, evidence, raw = packet
    raw["paragraphs"][index].update(change)
    with pytest.raises(ValueError, match=reason):
        compose(research, evidence, AnalysisStory(**raw))


def test_review_sources_are_private_and_gaps_remain_visible(packet, tmp_path):
    _, _, research, evidence, raw = packet
    draft = compose(research, evidence, AnalysisStory(**raw))
    path = tmp_path / "test.draft.json"
    path.write_text(draft.model_dump_json())
    day = datetime.now(KST).date()
    folder = save_pack(draft, evidence, path, day)
    html = BeautifulSoup((folder / "index.html").read_text(), "html.parser")
    assert "보도에 실린 발언" in html.text and "정당 발표" in html.text
    assert "해외 비교" in html.select_one("article .limit").text and not html.select("table")
    assert len(html.select("#part-10 li")) == 4
    assert all(html.select_one(a["href"]) for a in html.select('a[href^="#"]'))
    assert "비공개 기사 제목" not in html.text
    social = (folder / "posts.json").read_text()
    assert "가상정당" not in social and "example.org" not in social and "AI 분석" not in social
    release = Released(**draft.model_dump(), reviewed_on=day, revision=1)
    data = public_report(draft.issue_id, release.model_dump(mode="json"))
    assert data["paragraphs"][4]["text"].startswith("AI 분석 · ")
    assert all(word not in str(data) for word in ("example.org", "시험언론", "sha256", "비공개 기사 제목"))


def test_daily_flow_uses_new_schema_once_and_skips_insufficient(packet, tmp_path, monkeypatch):
    _, _, research, evidence, raw = packet
    raw["paragraphs"].insert(-1, interest())
    competing_story(raw)
    instructions = writing_materials(research, evidence)
    assert [x["유형"] for x in instructions["documents"]] == ["법령", "정당 발표", "보도", "보도"]
    assert "example.org" not in json.dumps(instructions)
    monkeypatch.setattr(daily, "FOLDER", tmp_path / "report-drafts")
    monkeypatch.setattr(report, "__file__", str(tmp_path / "scripts/report.py"))
    monkeypatch.setattr(daily, "ranked", lambda: [])
    monkeypatch.setattr(daily, "candidates", lambda *args: [{"id": "sample"}])
    monkeypatch.setattr(daily, "materials", lambda _: (research, evidence))
    monkeypatch.setattr(daily, "research", lambda _: (research.press, evidence))
    calls = []

    def simulated(args, **kwargs):
        schema = json.loads(Path(args[args.index("--output-schema")+1]).read_text())
        assert set(schema["$defs"]["AnalysisParagraph"]["required"]) == {"text", "refs", "section", "party"}
        assert "정치적 이해관계" not in schema["$defs"]["AnalysisParagraph"]["properties"]["section"]["enum"]
        assert "경쟁 가설" not in schema["$defs"]["AnalysisParagraph"]["properties"]["section"]["enum"]
        hypothesis = schema["$defs"]["HypothesisParagraph"]
        assert set(hypothesis["required"]) == set(hypothesis["properties"])
        assert hypothesis["properties"]["section"]["enum"] == ["경쟁 가설"]
        assert "15. 사후 평가" in kwargs["input"]
        interest = schema["$defs"]["InterestParagraph"]
        assert set(interest["required"]) == {"actor", "effect", "text", "refs", "section", "party"}
        assert interest["properties"]["section"]["enum"] == ["정치적 이해관계"]
        assert all(effect in kwargs["input"] for effect in interest["properties"]["effect"]["enum"])
        assert "web_search='disabled'" in args and "read-only" in args
        assert "정치적 이해관계" in kwargs["input"]
        calls.append(args)
        Path(args[args.index("-o")+1]).write_text(json.dumps(raw))
    monkeypatch.setattr(daily.subprocess, "run", simulated)
    day = datetime.now(KST).date()
    assert daily.daily(day, True).startswith("draft ")
    assert daily.daily(day, True) == "already-checked" and len(calls) == 1
    path, = daily.FOLDER.glob("*.draft.json")
    saved = Draft.model_validate_json(path.read_bytes())
    assert saved.story == AnalysisStory(**raw)
    assert fingerprint(saved.model_dump(mode="json"))[:12] in path.name
    assert "AI 분석 · " in path.with_suffix(".md").read_text()
    assert "이해관계 · 가능한 손해 · " in path.with_suffix(".md").read_text()
    assert "가설 1을 약화할 신호" in path.with_suffix(".md").read_text()
    assert (daily.FOLDER / "follow-up.html").is_file()
    assert (next(daily.FOLDER.glob("*.review")) / "index.html").exists()
    raw.update(headline="", paragraphs=[])
    with pytest.raises(ValueError):
        daily.write_story(instructions)


def interest(**changes):
    return dict({"section": "정치적 이해관계", "party": "", "actor": "법관", "effect": "가능한 손해",
                 "text": "법관은 소추가 의결되면 권한 행사에 제약을 받는다.", "refs": [1, 3]}, **changes)


@pytest.mark.parametrize("change,reason", [
    ({"actor": "국회"}, "주체"),
    ({"refs": [3]}, "서로 다른"),
    ({"effect": "확인된 이익", "refs": [2, 3]}, "확정"),
    ({"effect": "확인된 손해", "refs": [1, 2]}, "확정"),
    ({"effect": "권한과 책임", "refs": [3, 4]}, "확정"),
    ({"effect": "확정 승자"}, "effect"),
])
def test_interest_requires_subject_and_support(packet, change, reason):
    _, _, research, evidence, raw = packet
    raw["paragraphs"].insert(-1, interest(**change))
    with pytest.raises(ValueError, match=reason):
        compose(research, evidence, AnalysisStory(**raw))


def test_legacy_and_detailed_interests(packet, tmp_path):
    _, _, research, evidence, raw = packet
    old = {"section": "정치적 이해관계", "party": "", "text": "의결 전이라 결과가 불분명하다.", "refs": [1, 3]}
    raw["paragraphs"].insert(-1, old)
    prior = compose(research, evidence, AnalysisStory(**raw))
    assert Draft.model_validate_json(prior.model_dump_json()).story.model_dump() == raw
    raw["paragraphs"][-2:] = [interest(effect="확인된 손해", refs=[1, 3, 4]),
                              interest(effect="판단 유보", text="법관의 유불리는 아직 모른다.", refs=[3]),
                              raw["paragraphs"][-1]]
    draft = compose(research, evidence, AnalysisStory(**raw))
    day = datetime.now(KST).date()
    path = tmp_path / "new.draft.json"
    path.write_text(draft.model_dump_json())
    folder = save_pack(draft, evidence, path, day)
    html = BeautifulSoup((folder / "index.html").read_text(), "html.parser")
    assert "누가 무엇을 얻고 잃나" in html.select_one("#part-6 h2").text
    assert [p.text for p in html.select("#part-6 .effect")] == ["확인된 손해", "판단 유보"]
    assert html.select_one("#part-6 b").text == "법관"
    release = Released(**draft.model_dump(), reviewed_on=day, revision=1)
    data = public_report("sample", release.model_dump(mode="json"))
    assert data["paragraphs"][-3]["text"].startswith("이해관계 · 확인된 손해 · ")
    assert data["sources"] == [] and "example.org" not in str(data)


def test_supplement_and_survey_limits(packet):
    task, path, research, evidence, raw = packet
    older = compose(research, evidence, AnalysisStory(**raw))
    extra = path.with_suffix(".extra.json")
    ref = dict(kind="survey", label="가상 조사 결과", url="https://example.org/poll", checked=datetime.now(KST).date())
    with pytest.raises(ValueError, match="여론조사"):
        CheckedRecord(**ref, party="가상정당")
    row = records.Entry(ref=CheckedRecord(**ref), summary="여론조사는 소추 여부가 정해지기 전에 이루어졌다.")
    content = records.SourceFile(issue_id="sample", entries=[row]).model_dump_json()
    extra.write_text(content)
    assert list(records.checked_texts(older).values()) == evidence[1:2]
    mixed = records.with_records(task)
    assert list(records.checked_texts(mixed).values()) == [evidence[1], row.summary]
    ev = [*evidence[:2], row.summary, *evidence[2:]]
    updated = prepare(mixed, ev, research.press)
    assert writing_materials(updated, ev)["documents"][2]["유형"] == "여론조사"
    for p in raw["paragraphs"]:
        p["refs"] = [i+1 if i > 2 else i for i in p["refs"]]
    raw["paragraphs"].insert(-1, interest(effect="확인된 이익", refs=[2, 3]))
    with pytest.raises(ValueError, match="확정"):
        compose(updated, ev, AnalysisStory(**raw))
    raw["paragraphs"][-2] = interest(effect="판단 유보", refs=[3], text="법관이 받을 영향은 미지수다.")
    current = compose(updated, ev, AnalysisStory(**raw))
    extra.write_text(content.replace("정해지기 전에", "정해진 뒤에"))
    with pytest.raises(ValueError, match="변경"):
        current.check_evidence([ev[0], *records.checked_texts(current).values(), *ev[-2:]])
    for invalid in (content.replace("sample", "other"), content.replace(str(ref["checked"]), "2000-01-01"),
                    content.replace("/poll", "/notice")):
        extra.write_text(invalid)
        with pytest.raises(ValueError, match="이슈"):
            records.with_records(task)
    extra.unlink()
    with pytest.raises(ValueError, match="목록"):
        records.checked_texts(current)
    assert list(records.checked_texts(older).values()) == evidence[1:2]


def test_statute_notes_do_not_establish_event(packet):
    task, path, research, evidence, raw = packet
    statute = Statute(kind="statute", law="국회법", article=134)
    ref = CheckedRecord(kind="record", label=statute.label, url=statute.url, checked=datetime.now(KST).date())
    row = records.Entry(ref=ref, summary="의결서 송달 시 권한이 정지된다.")
    path.with_suffix(".extra.json").write_text(records.SourceFile(issue_id="sample", entries=[row]).model_dump_json())
    mixed = records.with_records(task)
    ev = [*evidence[:2], row.summary, *evidence[2:]]
    updated = prepare(mixed, ev, research.press)
    assert writing_materials(updated, ev)["documents"][2]["유형"] == "법령"
    for p in raw["paragraphs"]:
        p["refs"] = [i+1 if i > 2 else i for i in p["refs"]]
    raw["paragraphs"].insert(-1, interest(effect="권한과 책임", refs=[2, 3]))
    with pytest.raises(ValueError, match="확정"):
        compose(updated, ev, AnalysisStory(**raw))
    raw["paragraphs"][-2]["refs"] = [1, 3]
    with pytest.raises(ValueError, match="법령만"):
        compose(updated, ev, AnalysisStory(**raw))


def competing_story(raw):
    raw["paragraphs"].extend([
        dict(section="경쟁 가설", party="", actor="가상정당", refs=[1, 2, 3, 4],
             text="가상정당이 책임 소재를 밝히려 할 수 있다.", counter="정당의 발표는 직접 조사의 증거가 아니다.",
             move="가상정당은 추가 조사를 요청할 수 있다.", supports="조사 계획을 국회에 제출한다.",
             weakens="기존에 요구한 조사 계획을 공식 철회한다."),
        dict(section="경쟁 가설", party="", actor="가상정당", refs=[1, 3, 4],
             text="가상정당이 주도권을 확보하려는 가설도 있다.", counter="책임을 밝히려는 경우에도 같은 행동이 가능하다.",
             move="가상정당이 단독 청문회를 제안할 수 있다.", supports="독자적인 기일을 공지한다.",
             weakens="다른 당이 제안한 공동 조사 기구에 합의한다."),
        dict(section="시점 분석", party="", refs=[1, 3, 4], text="발의 시기를 선택한 이유는 아직 분명하지 않다."),
    ])
    return raw


@pytest.mark.parametrize("change,reason", [
    (dict(move="다른 정당은 자료를 요청할 수 있다."), "주체"),
    (dict(weakens="조사 계획을 국회에 제출한다."), "검증 신호"),
    (dict(text="가상정당은 오직 권력을 원한다."), "가설로만"),
    (dict(supports="1월에 철회한다."), "숫자"),
    (dict(counter="시험언론1의 반론이 있다."), "내부 참조"),
    (dict(refs=[1, 2, 3]), "사건 기록"),
    (dict(refs=[2, 3, 4]), "공식 근거"),
])
def test_hypotheses_include_caveats_and_competing_tests(packet, change, reason):
    _, _, research, evidence, raw = packet
    competing_story(raw)["paragraphs"][-3].update(change)
    with pytest.raises(ValueError, match=reason):
        compose(research, evidence, AnalysisStory(**raw))


def test_comparison_cannot_omit_alternative_or_timing(packet):
    raw = competing_story(packet[-1])
    paras = raw["paragraphs"]
    for drop in (-1, -2):
        with pytest.raises(ValueError, match="시점 분석"):
            AnalysisStory(**{**raw, "paragraphs": [p for p in paras if p is not paras[drop]]})
    paras[-3] = dict(section="경쟁 가설", party="", refs=[1, 3, 4], text="상세 분석을 생략한다.")
    with pytest.raises(ValueError, match="반증 조건"):
        AnalysisStory(**raw)


def test_new_review_has_stable_dates_and_private_sources(packet, tmp_path):
    from datetime import timedelta
    from services.political_context import checkpoint, database
    _, _, research, evidence, raw = packet
    draft = compose(research, evidence, AnalysisStory(**competing_story(raw)))
    path = tmp_path / "new.draft.json"
    path.write_text(draft.model_dump_json())
    start = datetime.now(KST).date()
    review = save_pack(draft, evidence, path, start)
    assert save_pack(draft, evidence, path, start+timedelta(days=6)) == review
    html = BeautifulSoup((review / "index.html").read_text(), "html.parser")
    assert all(html.select_one(f"#part-{i}") for i in range(11, 16))
    assert len(html.select("#part-11 .theory")) == 2 and len(html.select("#part-14 .signals p")) == 4
    assert all(html.select_one(a["href"]) for a in html.select('a[href^="#"]'))
    assert str(checkpoint(start, 1)) in html.select_one("#part-15").text
    assert str(checkpoint(start, 3)) in html.select_one("#part-15").text
    follow = BeautifulSoup((tmp_path / "follow-up.html").read_text(), "html.parser")
    assert follow.find(id=html.select_one(".follow")["href"].split("#")[1])
    corrected = compose(research, evidence, AnalysisStory(**{**raw, "headline": "국회에서 법관의 직무 관련 책임 논의"}))
    revised = tmp_path / "corrected.draft.json"
    revised.write_text(corrected.model_dump_json())
    updated = save_pack(corrected, evidence, revised, start+timedelta(days=7))
    new_html = BeautifulSoup((updated / "index.html").read_text(), "html.parser")
    assert new_html.select_one(".follow")["href"] == html.select_one(".follow")["href"]
    assert new_html.select_one("#part-15").text == html.select_one("#part-15").text
    with database(tmp_path) as db:
        assert db.execute("SELECT COUNT(*) FROM forecasts").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM facts").fetchone()[0] == 1
    pub = Released(**draft.model_dump(), reviewed_on=start, revision=1)
    data = public_report(draft.issue_id, pub.model_dump(mode="json"))
    assert all(text in str(data) for p in draft.story.hypotheses for text in p.prose())
    assert all(word not in str(data) for word in ("example.org", "시험언론", "sha256", "비공개 기사 제목"))
    assert "가상정당" not in (review / "posts.json").read_text()


def test_history_can_inform_analysis_without_counting_as_current_evidence(packet, tmp_path):
    from datetime import timedelta
    from services.political_context import database, index_entry, historical_text, with_history
    _, _, research, evidence, raw = packet
    day = datetime.now(KST).date()
    earlier = CheckedRecord(kind="record", label="과거정당의 입장", party="과거정당",
                            checked=day-timedelta(days=1), url="https://example.org/then")
    with database(tmp_path, write=True) as db:
        index_entry(db, "sample", records.Entry(ref=earlier, summary="과거정당이 같은 주제에 입장을 밝혔다."))
    mixed = with_history(Assignment(issue_id=research.issue_id, sources=research.sources), day, tmp_path)
    evidence.insert(2, historical_text("sample", mixed.sources[-1], tmp_path))
    packet = prepare(mixed, evidence, research.press)
    assert writing_materials(packet, evidence)["documents"][2]["유형"] == "과거 확인 자료"
    raw = competing_story(raw)
    for p in raw["paragraphs"]:
        p["refs"] = [i+1 if i > 2 else i for i in p["refs"]]
    compose(packet, evidence, AnalysisStory(**raw))
    raw["paragraphs"][-3]["refs"].append(3)
    compose(packet, evidence, AnalysisStory(**raw))
    raw["paragraphs"][-3]["refs"] = [1, 3, 4]
    with pytest.raises(ValueError, match="사건 기록"):
        compose(packet, evidence, AnalysisStory(**raw))
    raw["paragraphs"][0]["refs"] = [3, 4, 5]
    with pytest.raises(ValueError, match="과거 자료"):
        compose(packet, evidence, AnalysisStory(**raw))
