"""검증된 기사에서 로컬 검수본 생성. 복구는 python -m scripts.review_pack <원고.draft.json>."""
import argparse
from datetime import date, datetime
from hashlib import sha256
from html import escape
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from services.briefing_cards import card, posts
from services.reader_notes import Note, note_for
from services.political_context import HORIZONS, checkpoint, register
from utils.edition import KST
from utils.original_report import (AnalysisStory, CheckedRecord, Draft, HistoricalRecord, HypothesisParagraph,
                                   InterestParagraph, SECTIONS, fingerprint)


def link(label, url):
    if urlsplit(url).scheme not in {"http", "https"}:
        raise ValueError("출처 링크를 확인하세요.")
    return f'<a href="{escape(url)}" rel="noreferrer">{escape(label)}</a>'


def comparison(note: Note):
    rows = ''.join(
        f'<tr><th scope="row">{escape(r.place)}</th><td><b>{escape(r.rule)}</b>'
        f'<br>{escape(r.scope)}<br>{link(r.source, r.url)}</td></tr>' for r in note.rows)
    return f'''<h3>{escape(note.comparison)}</h3><table aria-label="{escape(note.comparison)}"><tbody>{rows}</tbody></table>
    <p class="limit">{escape(note.limit)}</p>'''


def note_html(note: Note):
    sources = " · ".join(link(s, u) for s, u in note.sources)
    return f'''<section><small>제도 확인일 {note.checked}</small>
    <h2>{escape(note.heading)}</h2><p><strong>{escape(note.answer)}</strong></p>
    <p>{escape(note.detail)}</p><p>{sources}</p>{comparison(note)}</section>'''


def analysis_html(draft, note, day, forecast_id=None):
    headings = (*SECTIONS[:7], "해외 비교", "시나리오", "원문 근거")
    cases = draft.story.hypotheses
    if cases:
        headings += ("경쟁 가설", "시점 분석", "다음 행동", "검증 조건", "사후 검증")
    parts = {key: [] for key in headings}
    interests = any(isinstance(p, InterestParagraph) for p in draft.story.paragraphs)
    sources = []
    for ref in draft.sources:
        stamp = f" · {ref.checked} 확인" if isinstance(ref, CheckedRecord) else ""
        sources.append(link(ref.label, ref.url) + stamp)
    for r in draft.press:
        sources.append(link(r.outlet, r.url) + f" · {r.fetched_at.astimezone(KST).date()} 조회")
    for p in draft.story.paragraphs:
        refs = "".join(f'<a href="#source-{i}" aria-label="근거 {i}">{i}</a>' for i in p.refs)
        byline = ""
        if isinstance(p, HypothesisParagraph):
            n = cases.index(p) + 1
            label = f'가설 {n} · {escape(p.actor)}'
            parts[p.section].append(
                f'<div class="entry theory" id="case-{n}"><b>{label}</b><p>{escape(p.text)}</p>'
                f'<p class="caveat"><strong>해석의 한계</strong> {escape(p.counter)}</p>'
                f'<div class="refs">근거 {refs}</div><div class="jump"><a href="#move-{n}">예상 행동</a>'
                f'<a href="#signals-{n}">검증 조건</a></div></div>')
            parts["다음 행동"].append(
                f'<div class="entry" id="move-{n}"><a href="#case-{n}">{label}</a>'
                f'<p>{escape(p.move)}</p><div class="refs">근거 {refs}</div></div>')
            parts["검증 조건"].append(
                f'<div class="entry" id="signals-{n}"><a href="#case-{n}">{label}</a>'
                f'<div class="signals"><p><b>뒷받침할 신호</b>{escape(p.supports)}</p>'
                f'<p><b>약화할 신호</b>{escape(p.weakens)}</p></div></div>')
            continue
        if isinstance(p, InterestParagraph):
            byline = f'<b>{escape(p.actor)}</b> <small class="effect">{escape(p.effect)}</small>'
        elif p.party:
            direct = any(isinstance(r, CheckedRecord) and r.party == p.party for r in draft.sources)
            byline = (f'<b>{escape(p.party)}</b> <small>'
                      f'{"정당 발표" if direct else "보도에 실린 발언"}</small>')
        parts[p.section].append(f'<div class="entry">{byline}<p>{escape(p.text)}</p>'
                                f'<div class="refs">근거 {refs}</div></div>')
    if note:
        links = " · ".join(link(s, u) for s, u in note.sources)
        parts["생활 영향"].append(f'<details><summary>{escape(note.heading)}</summary>'
                                f'<p>{escape(note.answer)}</p><p>{escape(note.detail)}</p>'
                                f'<small>제도 확인일 {note.checked}</small><p>{links}</p></details>')
        parts["해외 비교"].append(f'<small>제도 확인일 {note.checked}</small>{comparison(note)}')
    if cases:
        digest = forecast_id or fingerprint(draft.model_dump(mode="json"))
        dates = "　".join(f'{m}개월 · {checkpoint(day, m)}' for m in HORIZONS)
        parts["사후 검증"].append(
            f'<p>최초 기록 {day} · 예상 행동 {len(cases)}건</p><p>{dates}</p>'
            f'<a class="follow" href="../follow-up.html#f-{digest}">후속 근거와 판정 기록 보기</a>')
    used = {i for p in draft.story.paragraphs for i in p.refs}
    optional = {n for n, ref in enumerate(draft.sources, 1) if isinstance(ref, HistoricalRecord)}
    rows = "".join(f'<li id="source-{i}" value="{i}">{s}</li>' if optional else f'<li id="source-{i}">{s}</li>'
                   for i, s in enumerate(sources, 1) if i in used or i not in optional)
    parts["원문 근거"].append(f'<small>검수용 · 비공개</small><ol>{rows}</ol>')
    toc, body, gaps = [], [], []
    names = {"경쟁 가설": "정치적 의도를 둘러싼 가설", "시점 분석": "왜 하필 지금인가",
             "다음 행동": "각 세력의 다음 수", "검증 조건": "어떤 행동이 판단을 바꿀까", "사후 검증": "예상과 실제 결과"}
    for i, (key, entries) in enumerate(parts.items(), 1):
        if not entries:
            gaps.append(key)
            continue
        title = "누가 무엇을 얻고 잃나" if interests and key == "정치적 이해관계" else names.get(key, key)
        toc.append(f'<a href="#part-{i}">{title}</a>')
        body.append(f'<section id="part-{i}"><h2><small>{i:02}</small> {title}</h2>{"".join(entries)}</section>')
    pending = f'<p class="limit">추가 근거 필요 · {" / ".join(gaps)}</p>' if gaps else ""
    return f'<article id="article"><nav aria-label="기사 목차">{"".join(toc)}</nav>{pending}{"".join(body)}</article>'


STYLE = """
*{box-sizing:border-box}
body{margin:0;background:#faf9f4;color:#102535;font:17px/1.72 -apple-system,BlinkMacSystemFont,sans-serif;
word-break:keep-all;overflow-wrap:anywhere}
main{max-width:910px;margin:auto;padding:28px clamp(18px,5vw,58px) 80px}
header,nav,.cards{display:flex;align-items:center;justify-content:space-between;gap:14px;flex-wrap:wrap}
header{border-bottom:3px solid;padding-bottom:12px}
small,nav,a{font-size:15px;color:#086457}a{text-underline-offset:3px}
nav{justify-content:start;margin-top:18px}h1,h2,h3{line-height:1.38;letter-spacing:-.035em}
h1{font-size:clamp(26px,4vw,38px)}h2{font-size:clamp(21px,3vw,27px);margin:16px 0}
section{border-top:1px solid #adc0bc;padding:24px 0;margin-top:26px}
table{width:100%;border-collapse:collapse;background:white}
th,td{padding:14px 12px;text-align:left;vertical-align:top;border-bottom:1px solid #dae2de}
th{color:#086457;white-space:nowrap}td{font-size:16px}
.limit{padding:14px;background:#e8f1ea}img{width:100%;height:auto;border:1px solid #dae2de}
.cards a{flex:1 1 270px;max-width:390px}.body{white-space:pre-wrap}
details{padding:13px 0;border-bottom:1px solid #cbd8d4}summary,button{cursor:pointer;font-weight:bold}
button{background:#102535;border:none;border-radius:6px;color:white;padding:9px 16px;font-size:15px}
article section{padding:12px 0 0}article h2 small{margin-right:8px}
.entry{margin:16px 0 22px}.entry p{margin:4px 0 8px}
.refs{display:flex;gap:7px;flex-wrap:wrap;align-items:center;color:#34514f;font-size:14px}
.refs a{padding:1px 9px;background:#e2eee7;text-decoration:none;border-radius:5px}
#part-5 .entry{background:#e8f1ea;padding:15px;border-left:3px solid #086457}
article li{padding:6px 0;scroll-margin:30px}article li:target{background:#ffedb8}
a:focus-visible,summary:focus-visible,button:focus-visible{outline:3px solid #ac470d;outline-offset:3px}
"""
OUTLOOK_STYLE = """
.theory{border:1px solid #c0d0c8;background:white;padding:clamp(12px,3vw,22px)}
.theory>b,.signals b{color:#08594f}.caveat{border-left:3px solid #b47a36;padding-left:12px}
.jump{display:flex;gap:18px;flex-wrap:wrap;margin-top:12px}.entry:target{outline:2px solid #086457;outline-offset:5px}
.entry{scroll-margin:22px}.signals{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.signals b{display:block;margin-bottom:4px}.signals p{background:#e3f0e9;padding:12px 16px}
.signals p+p{background:#f6e9d8}.signals p+p b{color:#784512}
.follow{display:inline-block;background:#07594d;color:white;padding:10px 14px;border-radius:6px}
@media(max-width:600px){.signals{grid-template-columns:1fr;gap:4px}.signals p{margin:3px 0}}
"""
COPY = """document.querySelectorAll('button').forEach(b=>b.onclick=async()=>{
const e=b.previousElementSibling,label=b.textContent;
try{await navigator.clipboard.writeText(e.textContent);b.textContent='복사됨'}
catch{getSelection().selectAllChildren(e);b.textContent='선택한 부분을 복사해 주세요'}
setTimeout(()=>b.textContent=label,1600)})"""


def render(draft, note, captions, images, day, forecast_id=None):
    headline = escape(draft.story.headline)
    style = STYLE
    if isinstance(draft.story, AnalysisStory):
        article = analysis_html(draft, note, day, forecast_id)
        if draft.story.hypotheses:
            style += OUTLOOK_STYLE
        if any(isinstance(p, InterestParagraph) for p in draft.story.paragraphs):
            style += ".effect{display:inline-block;padding:1px 8px;background:#e2eee7;border-radius:5px}"
    else:
        paragraphs = "".join(f'<p>{escape(p.text)}</p>' for p in draft.story.paragraphs)
        sources = ' · '.join(link(s.label, s.url) for s in draft.sources)
        notes = note_html(note) if note else '<p class="limit">이 주제의 생활 영향과 해외 비교는 추가 근거가 필요합니다.</p>'
        article = f'{notes}<section id="article"><small>기사 원고 · 별도 검수</small>{paragraphs}<p>{sources}</p></section>'
    visual = "".join(f'<a href="{name}" download><img alt="{alt}" width="1080" height="1350" src="{name}">{alt} 저장</a>'
                     for name, alt in images)
    social = "".join(
        f'<details><summary>{escape(p["channel"])}</summary><p class="body">{escape(p["text"])}</p>'
        f'<button>문구 복사</button><p>{link(p["url"], p["url"])}</p><button>링크 복사</button></details>'
        for p in captions)
    return f'''<!doctype html><html lang="ko"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">
    <meta name="referrer" content="no-referrer">
    <title>{headline} · 검수본</title><style>{style}</style><main>
    <header><b>브리핑 코리아</b><small>{day} · AI 작성 · 미발행 초안</small></header>
    <nav><a href="#article">기사 원고</a><a href="#cards">카드</a><a href="#social">채널 문구</a></nav>
    <h1>{headline}</h1>{article}
    <section id="cards"><h2>카드</h2><div class="cards">{visual}</div></section>
    <section id="social"><h2>채널별 초안</h2><p>링크는 공개 이슈로 연결됩니다. 게시 전 기준일과 공개된 내용을 확인하세요.</p>
    {social}</section></main><script>{COPY}</script></html>'''


def save_pack(draft: Draft, evidence, path: Path, day: date) -> Path:
    """원고 검증과 파일 일치 확인 후 임시 폴더 단위로 완성한다. 이전 검수본은 보존한다."""
    draft.check_evidence(evidence)
    if Draft.model_validate_json(path.read_bytes()) != draft:
        raise ValueError("저장된 초안과 검수 대상이 다릅니다.")
    digest = fingerprint(draft.model_dump(mode="json"))
    forecast_id = None
    if isinstance(draft.story, AnalysisStory):
        recorded = register(path.parent, draft, evidence, day)
        if recorded:
            from scripts.follow_up import save_follow_up
            save_follow_up(path.parent, day)
            day, forecast_id = recorded
    note = note_for(draft)
    headline = draft.story.headline
    lead = draft.story.paragraphs[0].text
    captions = posts(draft.issue_id, headline, note, lead)
    stamp = f"{note.checked} 기준" if note else day.isoformat()
    title = note.heading if note else headline
    subtitle = note.answer if note else (lead if len(lead) <= 140 else "")
    source = " · ".join(s for s, _ in note.sources[:2]) if note else ""
    files = {"card.png": card(title, subtitle, stamp, source=source)}
    images = [("card.png", "생활 영향 카드" if note else "이슈 카드")]
    if note:
        files["comparison.png"] = card(title, subtitle, stamp, comparison=note)
        images.append(("comparison.png", "국가별 비교 카드"))
    files["posts.json"] = json.dumps({"status": "draft", "date": day.isoformat(), "posts": captions},
                                    ensure_ascii=False, indent=2).encode()
    files["index.html"] = render(draft, note, captions, images, day, forecast_id).encode()
    version = fingerprint({k: sha256(v).hexdigest() for k, v in files.items()})[:10]
    dest = path.parent / f"{draft.issue_id}-{digest[:12]}-{version}.review"
    if dest.exists():
        if any((dest / k).read_bytes() != v for k, v in files.items()):
            raise ValueError("편집한 검수본을 덮어쓸 수 없습니다.")
        return dest
    with TemporaryDirectory(dir=path.parent) as work:
        for name, data in files.items():
            (Path(work) / name).write_bytes(data)
        Path(work).rename(dest)
    return dest


if __name__ == "__main__":
    from scripts.report import research

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    draft = Draft.model_validate_json(args.file.read_bytes())
    _, evidence = research(draft)
    print(save_pack(draft, evidence, args.file, datetime.now(KST).date()) / "index.html")
