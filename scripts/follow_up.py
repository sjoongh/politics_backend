"""브리핑코리아 사후 검증. python -m scripts.follow_up {refresh,search,assess}"""
import argparse
from collections import Counter
from datetime import date, datetime
from html import escape
import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile

from services.political_context import (
    Assessment, DATABASE, HORIZONS, assess, checkpoint, collect_leads, database,
    index_checked, read_entry,
)
from utils.edition import KST
from utils.original_report import HypothesisParagraph, fingerprint

FOLDER = Path(__file__).resolve().parents[1] / "report-drafts"


def status_html(db, forecast, n, months, day, counts):
    target = checkpoint(date.fromisoformat(forecast["start"]), months)
    lines = [f'<b>{months}개월 · {target}</b>']
    results = db.execute("""SELECT * FROM reviews WHERE digest=? AND position=? AND months=?
                            AND recorded<=? ORDER BY rowid DESC""",
                         (forecast["digest"], n, months, day.isoformat())).fetchall()
    if not results:
        state = "예정" if day < target else "검토 대기"
        counts[state] += 1
        lines.append(f'<span>{state}</span>')
    for index, row in enumerate(results):
        review = Assessment.model_validate_json(row["body"])
        if fingerprint(review.model_dump(mode="json")) != row["id"]:
            raise ValueError("검증 기록이 달라졌습니다.")
        if index == 0:
            counts[review.verdict] += 1
        sources = [read_entry(db, forecast["issue"], key).ref for key in review.sources]
        refs = " · ".join(f'<a href="{escape(r.url)}" rel="noreferrer">{escape(r.label)}</a>' for r in sources)
        body = (f'<span>{review.verdict}</span><p>{review.occurred} · {escape(review.observed)}</p>'
                f'<p>{escape(review.reason)}</p><small>{row["recorded"]} 검토 · {refs}</small>')
        lines.append(f'<details><summary>이전 판정</summary>{body}</details>' if index else body)
    return '<div class="result">' + "".join(lines) + "</div>"


def render_follow_up(db, day):
    from scripts.review_pack import STYLE
    sections = []
    counts = {m: Counter() for m in HORIZONS}
    rows = db.execute("SELECT * FROM forecasts WHERE start<=? ORDER BY start DESC, rowid DESC",
                      (day.isoformat(),))
    for f in rows:
        start = date.fromisoformat(f["start"])
        end = min(day, checkpoint(start, 3)).isoformat()
        parts = [f'<section id="f-{f["digest"]}"><small>최초 기록 {start}</small><h2>{escape(f["headline"])}</h2>']
        for n, raw in enumerate(json.loads(f["cases"]), 1):
            p = HypothesisParagraph.model_validate(raw)
            parts.append(f'<div class="entry"><h3>{n}. {escape(p.actor)}</h3><p>{escape(p.text)}</p>'
                         f'<p><b>당시 예상</b> {escape(p.move)}</p>'
                         f'<details><summary>최초 판단 기준</summary><p>뒷받침 · {escape(p.supports)}</p>'
                         f'<p>약화 · {escape(p.weakens)}</p><p>반론 · {escape(p.counter)}</p></details>')
            parts.extend(status_html(db, f, n, m, day, counts[m]) for m in HORIZONS)
            parts.append('</div>')
        entries = db.execute("""SELECT id FROM facts WHERE issue=? AND checked>? AND checked<=?
                                ORDER BY checked DESC""", (f["issue"], f["start"], day.isoformat()))
        facts = [read_entry(db, f["issue"], r["id"]) for r in entries]
        lookup = db.execute("SELECT items FROM lookups WHERE issue=?", (f["issue"],)).fetchone()
        candidates = [r for r in json.loads(lookup["items"]) if f["start"] < r["day"] <= end] if lookup else []
        parts.append(f'<details><summary>후속 확인 자료 {len(facts)}건</summary>')
        for item in facts:
            ref = item.ref
            parts.append(f'<p>{ref.checked} 확인 · <a href="{escape(ref.url)}" rel="noreferrer">{escape(ref.label)}</a>'
                         f'<br>{escape(item.summary)}</p>')
        parts.append("</details>")
        if candidates:
            parts.append(f'<details><summary>기관 자료 후보 {len(candidates)}건 · 미검증</summary>')
            for row in candidates:
                parts.append(f'<p>{escape(row["day"])} · <a href="{escape(row["url"])}" rel="noreferrer">'
                             f'{escape(row["title"])}</a></p>')
            parts.append("</details>")
        parts.append("</section>")
        sections.extend(parts)
    summary = []
    for m, counter in counts.items():
        stats = " · ".join(f"{state} {counter[state]}" for state in
                           ("일치", "불일치", "혼재", "판단 유보", "검토 대기", "예정"))
        summary.append(f'<p><b>{m}개월</b>　{stats}</p>')
    return f'''<!doctype html><html lang="ko"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta name="robots" content="noindex"><meta name="referrer" content="no-referrer">
    <title>예상 행동과 실제 결과 · 브리핑 코리아</title><style>{STYLE}
    .result{{background:white;padding:14px 16px;margin-top:8px}}
    .result span{{display:inline-block;color:#08584c;background:#e2eee7;padding:1px 9px;margin-left:10px}}
    .entry h3{{margin-bottom:0}}section:target h2{{text-decoration:underline;text-underline-offset:6px}}
    </style><main><header><b>브리핑 코리아</b><small>{day} · 비공개 검수</small></header>
    <h1>예상 행동과 실제 결과</h1><div class="limit">{"".join(summary)}</div>
    <p>행동이 예상과 일치해도 당사자의 동기까지 입증되지는 않습니다. 점검 시점별로 가장 최근 판정을 집계합니다.</p>
    {"".join(sections)}</main></html>'''


def save_follow_up(folder, day):
    with database(folder) as db:
        page = render_follow_up(db, day)
    dest = folder / "follow-up.html"
    with NamedTemporaryFile(mode="w", dir=folder, encoding="utf-8", delete=False) as out:
        out.write(page)
    Path(out.name).replace(dest)
    return dest


def refresh(folder, day, *, linked=False):
    if not (folder / DATABASE).exists() and not (folder / "checked").exists():
        return
    invalid = index_checked(folder, day)
    if invalid:
        print("확인 자료 오류", len(invalid), file=sys.stderr)
    if linked:
        try:
            errors = collect_leads(folder, day)
            if errors:
                print("후속 자료 조회 보류", len(errors), file=sys.stderr)
        except Exception as error:
            # 조회 오류가 새 기사 집필을 막거나 사실 판정으로 남지 않게 한다.
            print("후속 자료 조회 보류", type(error).__name__, file=sys.stderr)
    return save_follow_up(folder, day)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["refresh", "search", "assess"])
    parser.add_argument("--file", type=Path)
    parser.add_argument("--query", default="")
    parser.add_argument("--issue")
    args = parser.parse_args()
    today = datetime.now(KST).date()
    if args.action == "refresh":
        print(refresh(FOLDER, today, linked=True))
    elif args.action == "search":
        with database(FOLDER) as db:
            for r in db.execute("""SELECT * FROM facts WHERE (? IS NULL OR issue=?)
                                   AND instr(category || entry, ?) > 0 ORDER BY checked DESC""",
                                (args.issue, args.issue, args.query)):
                print(r["id"], r["issue"], r["category"], r["entry"])
            for r in db.execute("SELECT * FROM forecasts WHERE ? IS NULL OR issue=?", (args.issue, args.issue)):
                if args.query in r["headline"] + r["cases"]:
                    print(r["digest"], r["issue"], r["start"], r["headline"])
    else:
        if not args.file:
            parser.error("평가 기록 파일을 --file로 지정하세요.")
        review = Assessment.model_validate_json(args.file.read_bytes())
        print(assess(FOLDER, review, today))
        print(save_follow_up(FOLDER, today))


if __name__ == "__main__":
    os.umask(0o077)
    main()
