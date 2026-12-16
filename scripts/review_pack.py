"""검증된 기사에서 로컬 검수본 생성. 복구는 python -m scripts.review_pack <원고.draft.json>."""
import argparse
from datetime import date, datetime
from hashlib import sha256
from html import escape
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from services.briefing_cards import card, posts
from services.reader_notes import Note, note_for
from utils.edition import KST
from utils.original_report import Draft, fingerprint


def link(label, url):
    return f'<a href="{escape(url)}" rel="noreferrer">{escape(label)}</a>'


def note_html(note: Note):
    rows = ''.join(
        f'<tr><th scope="row">{escape(r.place)}</th><td><b>{escape(r.rule)}</b>'
        f'<br>{escape(r.scope)}<br>{link(r.source, r.url)}</td></tr>' for r in note.rows)
    sources = " · ".join(link(s, u) for s, u in note.sources)
    return f'''<section><small>제도 확인일 {note.checked}</small>
    <h2>{escape(note.question)}</h2><p><strong>{escape(note.answer)}</strong></p>
    <p>{escape(note.detail)}</p><p>{sources}</p>
    <h2>{escape(note.comparison)}</h2><table aria-label="{escape(note.comparison)}"><tbody>{rows}</tbody></table>
    <p class="limit">{escape(note.limit)}</p></section>'''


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
"""
COPY = """document.querySelectorAll('button').forEach(b=>b.onclick=async()=>{
const e=b.previousElementSibling,label=b.textContent;
try{await navigator.clipboard.writeText(e.textContent);b.textContent='복사됨'}
catch{getSelection().selectAllChildren(e);b.textContent='선택한 부분을 복사해 주세요'}
setTimeout(()=>b.textContent=label,1600)})"""


def render(draft, note, captions, images, day):
    headline = escape(draft.story.headline)
    article = "".join(f'<p>{escape(p.text)}</p>' for p in draft.story.paragraphs)
    sources = ' · '.join(link(s.label, s.url) for s in draft.sources)
    visual = "".join(f'<a href="{name}" download><img alt="{alt}" width="1080" height="1350" src="{name}">{alt} 저장</a>'
                     for name, alt in images)
    social = "".join(
        f'<details><summary>{escape(p["channel"])}</summary><p class="body">{escape(p["text"])}</p>'
        f'<button>문구 복사</button><p>{link(p["url"], p["url"])}</p><button>링크 복사</button></details>'
        for p in captions)
    notes = note_html(note) if note else '<p class="limit">이 주제의 생활 영향과 해외 비교는 추가 근거가 필요합니다.</p>'
    return f'''<!doctype html><html lang="ko"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">
    <title>{headline} · 검수본</title><style>{STYLE}</style><main>
    <header><b>브리핑 코리아</b><small>{day} · 미발행 초안</small></header>
    <nav><a href="#article">기사 원고</a><a href="#cards">카드</a><a href="#social">채널 문구</a></nav>
    <h1>{headline}</h1>{notes}
    <section id="article"><small>기사 원고 · 별도 검수</small>{article}<p>{sources}</p></section>
    <section id="cards"><h2>카드</h2><div class="cards">{visual}</div></section>
    <section id="social"><h2>채널별 초안</h2><p>링크는 공개 이슈로 연결됩니다. 게시 전 기준일과 공개된 내용을 확인하세요.</p>
    {social}</section></main><script>{COPY}</script></html>'''


def save_pack(draft: Draft, evidence, path: Path, day: date) -> Path:
    """원고 검증과 파일 일치 확인 후 임시 폴더 단위로 완성한다. 이전 검수본은 보존한다."""
    draft.check_evidence(evidence)
    if Draft.model_validate_json(path.read_bytes()) != draft:
        raise ValueError("저장된 초안과 검수 대상이 다릅니다.")
    digest = fingerprint(draft.model_dump(mode="json"))
    note = note_for(draft)
    headline = draft.story.headline
    lead = draft.story.paragraphs[0].text
    captions = posts(draft.issue_id, headline, note, lead)
    stamp = f"{note.checked} 기준" if note else day.isoformat()
    title = note.question if note else headline
    subtitle = note.answer if note else (lead if len(lead) <= 140 else "")
    source = " · ".join(s for s, _ in note.sources[:2]) if note else ""
    files = {"card.png": card(title, subtitle, stamp, source=source)}
    images = [("card.png", "생활 영향 카드" if note else "이슈 카드")]
    if note:
        files["comparison.png"] = card(title, subtitle, stamp, comparison=note)
        images.append(("comparison.png", "국가별 비교 카드"))
    files["posts.json"] = json.dumps({"status": "draft", "date": day.isoformat(), "posts": captions},
                                    ensure_ascii=False, indent=2).encode()
    files["index.html"] = render(draft, note, captions, images, day).encode()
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
