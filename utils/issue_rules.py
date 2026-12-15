"""이슈 추적 순수 로직 (firebase 비의존, 테스트 대상)."""
from urllib.parse import urlsplit
from utils.original_report import public_report
from utils.issue_display import display_title

VALID_STATUS = {"진행중", "계류", "가결", "부결", "종결", "소강"}
SUMMARY_KEYS = ("id", "slug", "title", "summary", "status", "category", "started_at", "updated_at",
                "newsworthiness", "digest")
PATCHABLE_FIELDS = {"title", "summary", "status", "category", "slug", "keywords", "official_links"}
ARTICLE_PUBLIC_KEYS = ("id", "title", "source", "source_url", "category", "published_at")


def is_valid_status(status) -> bool:
    return status in VALID_STATUS


def issue_type(issue: dict) -> str:
    """공개용 이슈 유형(내부 auto_key 노출 없이): news | bill | manual."""
    k = issue.get("auto_key") or ""
    if k.startswith("news:"):
        return "news"
    if k.startswith("bill:"):
        return "bill"
    return "manual"


def to_summary(issue: dict) -> dict:
    """목록용 요약 필드만 추출(+ 유형 라벨). 내부 auto_key는 노출 안 함(codex)."""
    out = {k: issue.get(k) for k in SUMMARY_KEYS}
    out["issue_type"] = issue_type(issue)
    if out["issue_type"] == "news" or str(out["id"]).startswith("issue_news_") or issue.get("ai_summarized"):
        out["summary"] = None
    elif out["issue_type"] == "bill":
        out["summary_basis"] = "bill"
    if isinstance(out["digest"], dict) and "stance" in out["digest"]:
        out["digest"] = {**out["digest"], "stance": [
            s for s in out["digest"]["stance"] or [] if s.get("basis") in ("official", "vote")]}
    label = display_title(issue)
    if label:
        out["display_title"] = label
    # 상세의 보도 분포와 동일한 기사 메타를 사용한다. 이전 집계가 남아 있어도 그대로 표시하지 않는다.
    meta = issue.get("article_meta") or {}
    if meta:
        digest = out["digest"] or {}
        out["digest"] = {**digest, "counts": {**(digest.get("counts") or {}), "media": len(meta)}}
        latest = max((str((row or {}).get("at") or "") for row in meta.values()), default="")
        if latest:
            out["media_at"] = latest
    report = public_report(out["id"], issue.get("published_report"))
    if report and issue.get("active") is not False:
        out["summary"] = report["headline"]
        out["has_report"] = True
    return out


def sort_events(events):
    """이벤트를 날짜 오름차순 정렬."""
    return sorted(events or [], key=lambda e: e.get("date", ""))


PRESS_DOMAINS = {
    "yna.co.kr": "연합뉴스", "yonhapnewstv.co.kr": "연합뉴스TV",
    "hankyung.com": "한국경제", "segye.com": "세계일보",
    "hani.co.kr": "한겨레", "donga.com": "동아일보",
    "sedaily.com": "서울경제",
    "bbc.com": "BBC 코리아", "bbc.co.uk": "BBC 코리아", "bbci.co.uk": "BBC 코리아",
    "khan.co.kr": "경향신문", "sbs.co.kr": "SBS", "ohmynews.com": "오마이뉴스",
    "jtbc.co.kr": "JTBC", "newsis.com": "뉴시스", "seoul.co.kr": "서울신문",
    "pressian.com": "프레시안", "chosun.com": "조선일보",
}


def press_source(raw_source: str, url: str = "") -> str:
    """RSS의 feed.title 또는 출처 텍스트를 정제"""
    # 우선 URL 도메인을 기준으로 정리
    try:
        host = urlsplit(url or "").hostname or ""
    except ValueError:
        host = ""
    for domain, name in PRESS_DOMAINS.items():
        if host == domain or host.endswith("." + domain):
            return name
    return (raw_source or "").split(":")[0].strip() or host


def article_public(article: dict) -> dict:
    """기사에서 공개 필드만 추출."""
    out = {k: article.get(k) for k in ARTICLE_PUBLIC_KEYS if k in article}
    if out.get("source_url") and out.get("source") in (None, "", "정치", "연합뉴스"):
        out["source"] = press_source(out.get("source"), out["source_url"])
    return out


def patchable(fields: dict) -> dict:
    """PATCH로 덮어쓸 수 있는 필드만 허용(id/events/article_ids/timestamps 보호)."""
    return {k: v for k, v in (fields or {}).items() if k in PATCHABLE_FIELDS}
