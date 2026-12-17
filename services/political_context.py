"""로컬 원문 메모 색인과 사후 검증. 미발행 원고나 보도 본문은 사실 자료로 색인하지 않는다."""
import calendar
from contextlib import contextmanager
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import re
import sqlite3
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field

from services import checked_records as records
from utils.edition import KST, kst_date
from utils.source_links import approved_for
from utils.original_report import (
    MAX_CHECKED, AnalysisStory, Assignment, CheckedRecord, Draft, HistoricalRecord, Key, Line, Strict,
    Vote, fingerprint,
)

DATABASE = "political-context.sqlite3"
HORIZONS = (1, 3)


def checkpoint(start: date, months: int) -> date:
    year, offset = divmod(start.month - 1 + months, 12)
    year += start.year
    return date(year, offset + 1, min(start.day, calendar.monthrange(year, offset + 1)[1]))


@contextmanager
def database(folder: Path, *, write=False):
    path = folder / DATABASE
    if write:
        folder.mkdir(exist_ok=True, mode=0o700, parents=True)
        path.touch(mode=0o600, exist_ok=True)
    db = sqlite3.connect(path.resolve().as_uri() + ("?mode=rw" if write else "?mode=ro"), uri=True)
    db.row_factory = sqlite3.Row
    try:
        with db:
            if write:
                db.executescript("""
                    CREATE TABLE IF NOT EXISTS facts(
                        id TEXT PRIMARY KEY, issue TEXT, checked TEXT, url TEXT, category TEXT, entry TEXT);
                    CREATE INDEX IF NOT EXISTS by_issue ON facts(issue, checked);
                    CREATE TABLE IF NOT EXISTS forecasts(
                        digest TEXT PRIMARY KEY, issue TEXT, start TEXT, headline TEXT, cases TEXT);
                    CREATE TABLE IF NOT EXISTS reviews(
                        id TEXT PRIMARY KEY, digest TEXT, position INTEGER, months INTEGER,
                        recorded TEXT, body TEXT);
                    CREATE INDEX IF NOT EXISTS by_forecast ON reviews(digest, position, months);
                    CREATE TABLE IF NOT EXISTS lookups(
                        issue TEXT PRIMARY KEY, through TEXT, items TEXT);
                """)
            yield db
    finally:
        db.close()


def category(entry):
    ref = entry.ref
    if ref.kind == "survey":
        return "여론조사"
    if ref.party:
        return "정당·인물 발언"
    if ref.is_statute:
        return "법령"
    for word, group in (("표결", "표결"), ("가결", "표결"), ("정년", "인사·임기"),
                        ("제청", "인사·임기"), ("선거 일정", "선거 일정"), ("재판", "재판·심판"),
                        ("사건검색", "재판·심판"), ("헌재", "재판·심판"), ("공동발의", "공동 행동")):
        if word in ref.label + entry.summary:
            return group
    return "공식 기록"


def index_entry(db, issue, entry):
    data = entry.model_dump(mode="json")
    key = fingerprint([issue, data])
    db.execute("INSERT OR IGNORE INTO facts VALUES(?,?,?,?,?,?)",
               (key, issue, entry.ref.checked.isoformat(), entry.ref.url, category(entry), entry.model_dump_json()))
    return key


def index_checked(folder, day):
    """날짜별 확인본을 누적한다. 잘못된 파일을 다른 사건의 자료로 연결하지 않는다."""
    invalid = []
    with database(folder, write=True) as db:
        for path in sorted((folder / "checked").glob("*.json")):
            match = re.fullmatch(r"([A-Za-z0-9_-]{1,128})\.(\d{4}-\d{2}-\d{2})\.json", path.name)
            if not match:
                continue
            issue, stamp = match.groups()
            try:
                checked = date.fromisoformat(stamp)
                if checked > day:
                    continue
                rows = records.entries_for(issue, checked, directory=folder / "checked")
                for entry in rows.values():
                    index_entry(db, issue, entry)
            except (ValueError, OSError):
                invalid.append(path.name)
    return invalid


def with_history(task: Assignment, day: date, folder: Path) -> Assignment:
    if not (folder / DATABASE).exists() or any(isinstance(s, HistoricalRecord) for s in task.sources):
        return task
    budget = min(8, MAX_CHECKED - sum(isinstance(s, CheckedRecord) for s in task.sources))
    used = {s.url for s in task.sources}
    extra = []
    with database(folder, write=False) as db:
        rows = db.execute("""SELECT id, entry FROM facts WHERE issue=? AND checked<?
            ORDER BY checked DESC, rowid DESC""", (task.issue_id, day.isoformat()))
        for row in rows:
            if len(extra) >= budget:
                break
            entry = records.Entry.model_validate_json(row["entry"])
            if entry.ref.url in used or entry.ref.is_statute:
                continue
            used.add(entry.ref.url)
            extra.append(HistoricalRecord(kind="history", ref=entry.ref, digest=row["id"]))
    return Assignment(issue_id=task.issue_id, sources=[*task.sources, *extra])


def read_entry(db, issue, key):
    row = db.execute("SELECT entry FROM facts WHERE issue=? AND id=?", (issue, key)).fetchone()
    if not row:
        raise ValueError("해당 이슈의 확인 자료를 찾을 수 없습니다.")
    entry = records.Entry.model_validate_json(row["entry"])
    if fingerprint([issue, entry.model_dump(mode="json")]) != key:
        raise ValueError("저장된 근거가 달라졌습니다.")
    return entry


def historical_text(issue, source, folder=None):
    folder = folder or records.DIRECTORY.parent
    if not (folder / DATABASE).exists():
        raise ValueError("과거 자료를 확인할 수 없습니다.")
    with database(folder) as db:
        entry = read_entry(db, issue, source.digest)
    if entry.ref != source.ref or entry.ref.checked >= datetime.now(KST).date():
        raise ValueError("과거 자료의 원문 정보 또는 날짜를 확인하세요.")
    return entry.summary


def register(folder, draft: Draft, evidence, day):
    """검증을 마친 최초 분석과 관측 기준을 고정한다. 다른 날 재생성해도 기준일 유지."""
    cases = draft.story.hypotheses if isinstance(draft.story, AnalysisStory) else []
    if not cases and not any(isinstance(r, (CheckedRecord, Vote)) for r in draft.sources):
        return
    digest = fingerprint(draft.model_dump(mode="json"))
    with database(folder, write=True) as db:
        for ref, text in zip(draft.sources, evidence):
            if isinstance(ref, Vote):
                ref = CheckedRecord(kind="record", label=ref.label, url=ref.url, checked=day)
            if isinstance(ref, CheckedRecord):
                index_entry(db, draft.issue_id, records.Entry(ref=ref, summary=text))
        if cases:
            body = json.dumps([p.model_dump(mode="json") for p in cases], ensure_ascii=False)
            # 제목만 교정한 원고는 최초 예상과 점검일을 공유한다. 본문·출처 변경은 별개 판이다.
            for prior in db.execute("SELECT * FROM forecasts WHERE issue=? AND cases=? ORDER BY rowid",
                                    (draft.issue_id, body)):
                previous = draft.model_dump(mode="json")
                previous["story"]["headline"] = prior["headline"]
                if fingerprint(previous) == prior["digest"]:
                    return date.fromisoformat(prior["start"]), prior["digest"]
            db.execute("INSERT OR IGNORE INTO forecasts VALUES(?,?,?,?,?)",
                       (digest, draft.issue_id, day.isoformat(), draft.story.headline, body))
            saved = db.execute("SELECT start, cases FROM forecasts WHERE digest=?", (digest,)).fetchone()
            if saved["cases"] != body:
                raise ValueError("최초 검증 조건이 변경됐습니다.")
            return date.fromisoformat(saved["start"]), digest


class Assessment(Strict):
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    issue: Key
    position: int = Field(ge=1, le=5)
    months: Literal[1, 3]
    occurred: date
    sources: list[str] = Field(min_length=1, max_length=10)
    observed: Line
    verdict: Literal["일치", "불일치", "혼재", "판단 유보"]
    reason: Line


def assess(folder, review: Assessment, today: date):
    """편집자가 확인한 행동만 판정한다. 재검토해도 이전 결론은 남긴다."""
    with database(folder, write=True) as db:
        f = db.execute("SELECT * FROM forecasts WHERE digest=? AND issue=?",
                       (review.digest, review.issue)).fetchone()
        if not f or review.position > len(json.loads(f["cases"])):
            raise ValueError("등록된 초안과 가설 번호를 확인하세요.")
        start = date.fromisoformat(f["start"])
        due = checkpoint(start, review.months)
        if not start < review.occurred <= due <= today:
            raise ValueError("점검일과 실제 행동 날짜를 확인하세요.")
        if len(set(review.sources)) != len(review.sources):
            raise ValueError("후속 근거가 중복됐습니다.")
        entries = [read_entry(db, review.issue, key) for key in review.sources]
        if any(not review.occurred <= r.ref.checked <= today for r in entries):
            raise ValueError("행동 이후 확인한 후속 기록이 필요합니다.")
        if all(r.ref.kind == "survey" or r.ref.is_statute for r in entries):
            raise ValueError("여론조사나 법령만으로 행동을 판정할 수 없습니다.")
        prior = db.execute("SELECT entry FROM facts WHERE issue=? AND checked<=?", (review.issue, f["start"]))
        known = {records.Entry.model_validate_json(r["entry"]).summary for r in prior}
        if all(r.summary in known or r.ref.is_statute or r.ref.kind == "survey" for r in entries):
            raise ValueError("최초 기록과 동일한 메모를 재확인한 것만으로 판정할 수 없습니다.")
        key = fingerprint(review.model_dump(mode="json"))
        db.execute("INSERT OR IGNORE INTO reviews VALUES(?,?,?,?,?,?)",
                   (key, review.digest, review.position, review.months, today.isoformat(), review.model_dump_json()))
        return key


def due_issues(folder, day):
    """점검일 당일과 다음 실행에서 당일 자료를 보완한다. 꺼져 있던 기간도 포함한다."""
    needed = set()
    with database(folder) as db:
        for row in db.execute("""SELECT f.issue, f.start, l.through FROM forecasts f
                                 LEFT JOIN lookups l ON l.issue=f.issue"""):
            for months in HORIZONS:
                due = checkpoint(date.fromisoformat(row["start"]), months)
                if due <= day and (not row["through"] or row["through"] < due.isoformat()):
                    needed.add(row["issue"])
    return sorted(needed)


def collect_leads(folder, day, load=None):
    """이미 이슈에 연결된 기관 자료의 제목·날짜·주소만 검토 후보로 둔다. 판정 근거와 구분한다."""
    failures = []
    for issue in due_issues(folder, day):
        if load is None:
            from services.issue_service import IssueService
            load = IssueService._linked_sources
        items = []
        try:
            rows = load(issue)
        except Exception as error:
            failures.append(type(error).__name__)
            continue
        for row in rows:
            if not approved_for(row, issue):
                continue
            stamp = kst_date(row.get("published_at"))
            url = row.get("url") or ""
            try:
                date.fromisoformat(stamp or "")
                parsed = urlsplit(url)
            except ValueError:
                continue
            if stamp > day.isoformat() or not row.get("title") or parsed.scheme != "https" or not parsed.hostname:
                continue
            items.append({"day": stamp, "title": row["title"][:300], "url": url})
        with database(folder, write=True) as db:
            db.execute("INSERT OR REPLACE INTO lookups VALUES(?,?,?)",
                       (issue, (day-timedelta(days=1)).isoformat(), json.dumps(items, ensure_ascii=False)))
    return failures
