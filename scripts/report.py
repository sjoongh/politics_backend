"""python -m scripts.report {sources,prepare,draft,review,publish} <파일>"""
import argparse
import sys
from contextlib import redirect_stdout
from datetime import datetime
import json
from pathlib import Path

import httpx
from pydantic import TypeAdapter, ValidationError

from services.checked_records import with_records
from services.political_context import with_history
from services.report_writer import compose, evidence_for, prepare, writing_materials
from services.press_research import collect_press
from utils.ai_budget import KST
from utils.original_report import (AnalysisStory, Assignment, Draft, PublicEdition, Released, Research,
                                   HypothesisParagraph, Story, fingerprint, reader_lines, reader_text)


def release(ref, draft, reviewed_hash, revision, *, batch):
    """관리자 CLI만 호출. 기존 발행본의 버전과 검수 당시 원고가 일치해야 한다."""
    if fingerprint(draft.model_dump(mode='json')) != reviewed_hash:
        raise ValueError("검수한 원고와 다릅니다.")
    from google.cloud import firestore
    snap = ref.get()
    issue = snap.to_dict() or {}
    if ref.id != draft.issue_id or not issue.get("active") or issue.get("merged_into"):
        raise ValueError("활성 이슈와 연결할 수 없습니다.")
    current = issue.get("published_report") or {}
    if current.get("revision", 0) != revision:
        raise ValueError("기존 발행본 버전이 다릅니다.")
    published = Released(**draft.model_dump(), reviewed_on=datetime.now(KST).date(), revision=revision+1)
    # 공개 원고와 각 판의 내부 근거를 함께 저장한다. 둘 중 하나라도 실패하면 쓰지 않는다.
    history = ref.collection("report_history").document(str(published.revision))
    batch.create(history, published.model_dump(mode="json"))
    batch.update(ref, {"published_report": PublicEdition.from_release(published).model_dump(mode="json")},
                option=firestore.LastUpdateOption(snap.update_time))
    batch.commit()


def research(task, selected=None):
    official = evidence_for(task)
    if isinstance(task, Research) and not task.press:
        return [], official
    saved = task.press if isinstance(task, Research) else None
    records, bodies = collect_press(task.issue_id, selected=selected, saved=saved)
    return records, official + bodies


def save_local(record, suffix):
    folder = Path(__file__).resolve().parents[1] / "report-drafts"
    folder.mkdir(mode=0o700, exist_ok=True)
    key = fingerprint(record.model_dump(mode="json"))[:12]
    path = folder / f"{record.issue_id}-{key}.{suffix}.json"
    with path.open("x", encoding="utf8") as handle:
        handle.write(record.model_dump_json(indent=2))
    return path


def save_draft(draft):
    path = save_local(draft, "draft")
    with path.with_suffix(".md").open("x", encoding="utf8") as handle:
        handle.write("미발행 초안\n\n# " + draft.story.headline + "\n\n"
                     + "\n\n".join(reader_lines(draft.story)) + "\n")
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["sources", "prepare", "draft", "review", "publish"])
    parser.add_argument("file", type=Path)
    parser.add_argument("--reviewed", help="검수한 원고 SHA-256")
    parser.add_argument("--revision", type=int, help="현재 발행본 버전. 최초 0")
    parser.add_argument("--article", action="append", help="관련 기사 ID 지정(2~4회). 생략 시 자동 선택")
    parser.add_argument("--story", help="직접 작성한 원고 JSON 경로. 표준 입력은 -")
    args = parser.parse_args()
    if (args.action == "draft") != bool(args.story):
        parser.error("draft 명령에서만 --story <원고.json 또는 ->를 지정하세요.")
    if args.article and args.action not in ("sources", "prepare"):
        parser.error("prepare 이후에는 저장한 보도를 재확인합니다.")
    try:
        raw = args.file.read_text(encoding="utf8")
        if args.action in ("sources", "prepare"):
            task = with_records(Assignment.model_validate_json(raw))
            task = with_history(task, datetime.now(KST).date(), Path(__file__).resolve().parents[1] / "report-drafts")
            with redirect_stdout(sys.stderr):
                press, evidence = research(task, args.article)
            if args.action == "sources":
                print(json.dumps({"sha256": fingerprint(evidence), "sources": evidence[:len(task.sources)],
                                  "press": [p.model_dump(mode="json") for p in press]},
                                 ensure_ascii=False, indent=2))
                return
            packet = prepare(task, evidence, press)
            path = save_local(packet, "research")
            print(json.dumps({"file": str(path), **writing_materials(packet, evidence)}, ensure_ascii=False))
            return
        if args.action == "draft":
            packet = Research.model_validate_json(raw)
            story = TypeAdapter(AnalysisStory | Story).validate_json(
                sys.stdin.read() if args.story == "-" else Path(args.story).read_text(encoding="utf8"))
            with redirect_stdout(sys.stderr):
                _, evidence = research(packet)
            draft = compose(packet, evidence, story)
            print(save_draft(draft))
            return
        draft = Draft.model_validate_json(raw)
        _, evidence = research(draft)
        draft.check_evidence(evidence)
        if args.action == "review":
            print(draft.issue_id, draft.story.headline)
            for paragraph in draft.story.paragraphs:
                print(reader_text(paragraph), paragraph.refs)
                if isinstance(paragraph, HypothesisParagraph):
                    print("반론", paragraph.counter, "예상 행동", paragraph.move,
                          "뒷받침", paragraph.supports, "반증", paragraph.weakens, sep="\n")
            for n, (source, text) in enumerate(zip(draft.sources, evidence), 1):
                print(f"\n[{n}] {source.url}\n{text}")
            for n, record in enumerate(draft.press, len(draft.sources) + 1):
                print(f"\n[{n}] {record.outlet} {record.url} {record.fetched_at}\n{evidence[n-1]}")
            print("\n검수 대상 SHA-256", fingerprint(draft.model_dump(mode='json')))
            return
        if not args.reviewed or args.revision is None:
            parser.error("발행하려면 --reviewed와 --revision이 필요합니다.")
        from firebase.firebase_config import db
        release(db.collection("issues").document(draft.issue_id), draft, args.reviewed, args.revision, batch=db.batch())
        print(f"{draft.issue_id} 발행본 {args.revision + 1} 저장")
    except (OSError, ValueError, httpx.HTTPError) as exc:
        message = exc.errors(include_input=False)[0]["msg"] if isinstance(exc, ValidationError) else str(exc)
        parser.error(message)


if __name__ == "__main__":
    main()
