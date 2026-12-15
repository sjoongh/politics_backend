"""이슈에 연결된 서로 다른 매체의 보도를 선택하고 검수 시 같은 입력을 재구성한다."""
from datetime import datetime, timezone
import hashlib
import re

import httpx

from utils.article_fetch import fetch_article_text, publisher
from utils.original_report import PressRecord

MAX_CANDIDATES = 40
MAX_FETCHES = 10


def _terms(topic):
    return [t for t in re.findall(r"[가-힣A-Za-z0-9]{2,}", topic)
            if t not in {"논란", "관련", "현안", "정치", "이슈", "종합", "속보"}]


def _ranked(rows, topic):
    terms = _terms(topic)
    def score(row):
        title = row.get("title") or ""
        return sum(t in title for t in terms)
    return sorted((r for r in rows if score(r)), key=score, reverse=True)


def collect_press(issue_id, *, selected=None, saved=None, db=None):
    if db is None:
        from firebase.firebase_config import db
    issue = db.collection("issues").document(issue_id).get().to_dict() or {}
    if not issue.get("active") or issue.get("merged_into"):
        raise ValueError("활성 이슈를 확인하세요.")
    linked = list(dict.fromkeys(issue.get("article_ids") or []))
    pinned = [p.article_id for p in saved] if saved else selected
    if pinned is not None:
        if not 2 <= len(pinned) <= 4 or len(set(pinned)) != len(pinned) or not set(pinned) <= set(linked):
            raise ValueError("이슈에 연결된 서로 다른 기사 2~4개를 지정하세요.")
        ids = pinned
    else:
        meta = issue.get("article_meta") or {}
        ids = sorted(linked, key=lambda i: (meta.get(i) or {}).get("at") or "",
                     reverse=True)[:MAX_CANDIDATES]
    if len(ids) < 2:
        raise ValueError("다중 보도 부족")
    refs = [db.collection("articles").document(i) for i in ids]
    by_id = {snap.id: {**snap.to_dict(), "id": snap.id} for snap in db.get_all(refs) if snap.exists}
    rows = [by_id[i] for i in ids if i in by_id]
    topic = issue.get("title") or ""
    if pinned is None:
        rows = _ranked(rows, topic)
    elif len(rows) != len(ids):
        raise ValueError("지정한 보도를 찾지 못했습니다.")

    records, texts = [], []
    seen_outlets, seen_bodies = set(), set()
    attempts = 0
    for row in rows:
        if len(records) == 4 or attempts == MAX_FETCHES:
            break
        try:
            url = row.get("source_url") or ""
            outlet = publisher(url)
            if outlet in seen_outlets:
                raise ValueError("같은 매체의 보도가 중복됐습니다.")
            attempts += 1
            body = fetch_article_text(url)
            if pinned is None:
                terms = set(_terms(topic))
                if sum(term in body for term in terms) < min(2, len(terms)):
                    continue
            digest = hashlib.sha256(body.encode()).hexdigest()
            if digest in seen_bodies:
                raise ValueError("동일한 본문이 중복됐습니다.")
            record = PressRecord(article_id=row["id"], outlet=outlet, title=row.get("title"),
                                 url=url, body_sha256=digest,
                                 fetched_at=saved[len(records)].fetched_at if saved else datetime.now(timezone.utc))
            if saved and record != saved[len(records)]:
                raise ValueError("보도 출처 또는 본문 변경. 다시 작성하고 검수하세요.")
        except (ValueError, httpx.HTTPError) as exc:
            if pinned is not None:
                raise ValueError(f"지정 보도 재확인 실패 ({row['id']})") from exc
            continue
        seen_outlets.add(outlet)
        seen_bodies.add(digest)
        records.append(record)
        texts.append(f"{record.title}\n{body}")
    if len(records) < 2:
        raise ValueError("관련 본문을 확인한 매체가 두 곳 미만입니다. 연결 기사와 접근 상태를 확인하세요.")
    return records, texts
