"""검수자가 직접 대조한 원문 메모. 이슈와 기준일이 모두 맞을 때만 집필 자료로 쓴다."""
from datetime import date, datetime
from pathlib import Path

from pydantic import Field

from utils.edition import KST
from utils.original_report import MAX_CHECKED, Assignment, CheckedRecord, Key, Strict


DIRECTORY = Path(__file__).resolve().parents[1] / "report-drafts" / "checked"


class Entry(Strict):
    ref: CheckedRecord
    summary: str = Field(min_length=10, max_length=1500)


class SourceFile(Strict):
    issue_id: Key
    entries: list[Entry] = Field(min_length=1, max_length=MAX_CHECKED)


def entries_for(issue_id: str, day: date, *, pinned_count=None, directory=None):
    # 호출자는 Assignment의 검증된 이슈 ID를 전달한다. 자료 안의 URL을 서버에서 열지 않는다.
    path = (directory or DIRECTORY) / f"{issue_id}.{day.isoformat()}.json"
    if not path.exists():
        return {}
    packet = SourceFile.model_validate_json(path.read_bytes())
    rows = list(packet.entries)
    # 초안 보강 시 원본 파일을 유지한다. 보강 전 검수본은 원래 자료만 다시 확인한다.
    extra = path.with_suffix(".extra.json")
    if pinned_count != len(rows) and extra.exists():
        supplement = SourceFile.model_validate_json(extra.read_bytes())
        if supplement.issue_id != issue_id:
            raise ValueError("추가 자료의 이슈가 다릅니다.")
        rows.extend(supplement.entries)
    entries = {e.ref.url: e for e in rows}
    if (packet.issue_id != issue_id or len(entries) != len(rows)
            or any(e.ref.checked != day for e in rows) or day > datetime.now(KST).date()):
        raise ValueError("원문 메모의 이슈·날짜 또는 중복 출처를 확인하세요.")
    return entries


def with_records(task: Assignment) -> Assignment:
    if any(isinstance(r, CheckedRecord) for r in task.sources):
        return task
    entries = entries_for(task.issue_id, datetime.now(KST).date())
    return Assignment(issue_id=task.issue_id, sources=[*task.sources, *(e.ref for e in entries.values())])


def checked_texts(task: Assignment):
    # 검수와 복구는 집필 당시의 파일을 사용한다. 변경·누락 시 다른 날짜로 대체하지 않는다.
    refs = [r for r in task.sources if isinstance(r, CheckedRecord)]
    if not refs:
        return {}
    entries = entries_for(task.issue_id, refs[0].checked, pinned_count=len(refs))
    if [e.ref for e in entries.values()] != refs:
        raise ValueError("원문 메모와 자료 목록이 다릅니다.")
    return {url: e.summary for url, e in entries.items()}
