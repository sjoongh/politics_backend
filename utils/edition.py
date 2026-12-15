"""날짜별 판(edition) 순수 계산. 날짜 경계는 KST, 소스의 published_at 기준(기사 수집 시각은 쓰지 않는다)."""
from datetime import datetime, timedelta, timezone
from utils.issue_rules import to_summary
from utils.issue_topics import event_key

KST = timezone(timedelta(hours=9))
TOP_N = 3
OTHER_MAX = 30
SNAPSHOT_KEYS = ("id", "title", "summary", "status", "category")


def kst_date(ts):
    if not ts:
        return None
    s = str(ts).strip()
    if len(s) == 10 and s[4] == "-" and s[7] == "-":
        return s
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00").replace(" ", "T"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(KST).strftime("%Y-%m-%d")


def _snapshot(issue: dict) -> dict:
    summary = to_summary(issue)
    dg = summary.get("digest") or {}
    out = {k: summary.get(k) for k in SNAPSHOT_KEYS}
    for key in ("display_title", "media_at"):
        if summary.get(key):
            out[key] = summary[key]
    if summary.get("summary_basis"):
        out["summary_basis"] = summary["summary_basis"]
    if summary.get("has_report"):
        out["has_report"] = True
    out["counts"] = dg.get("counts") or {}
    out["vote"] = dg.get("vote")
    out["stance"] = [s for s in (dg.get("stance") or []) if s.get("basis") in ("official", "vote")][:3]
    return out


def _active_on(issues, date):
    return [i for i in (issues or []) if i.get("active") is not False
            and kst_date((i.get("digest") or {}).get("last_activity_at")) == date]


def distinct_news(ordered):
    """판 내에서만 중복 제외. 인물 단독 연결 때문에 기사 집합만으로는 합치지 않는다."""
    kept, excluded, groups = [], [], {}
    for issue in ordered:
        key = event_key(issue)
        ids = set(issue.get("article_ids") or []) if key else set()
        if key and len(ids) >= 5:
            group = groups.setdefault(key, [])
            if any(len(ids & other) >= .8 * min(len(ids), len(other)) for other in group):
                excluded.append(issue["id"])
                continue
            group.append(ids)
        kept.append(issue)
    return kept, excluded


def _ranked(issues, date):
    day = _active_on(issues, date)
    # 동점이면 이슈 목록의 order_by("__name__")와 동일하게 정렬한다.
    day.sort(key=lambda i: (-float((i.get("digest") or {}).get("rank") or 0), i["id"]))
    return distinct_news(day)


def select_top_issues(issues, date, n=TOP_N) -> list:
    ranked, _ = _ranked(issues, date)
    return [_snapshot(i) for i in ranked[:n]]


def _source_row(s: dict) -> dict:
    row = {k: s.get(k) for k in ("id", "type", "title", "law_name", "published_at", "procedural", "url")}
    row["issue_ids"] = list(s.get("issue_ids") or ([s["issue_id"]] if s.get("issue_id") and s.get("link_status") in ("auto", "confirmed") else []))
    if s.get("vote"):
        v = s["vote"]
        row["vote"] = {k: v.get(k) for k in ("yes", "no", "abstain", "result")}
    return row


def build_edition(date: str, issues, sources, overview) -> dict:
    ranked, excluded = _ranked(issues, date)
    top = [_snapshot(i) for i in ranked[:TOP_N]]
    day_sources = [s for s in (sources or []) if kst_date(s.get("published_at")) == date]
    votes = [_source_row(s) for s in day_sources if s.get("type") == "assembly_vote"]
    bills = [_source_row(s) for s in day_sources if s.get("type") == "assembly_bill"]
    gov = [_source_row(s) for s in day_sources if s.get("type") == "gov_policy"]
    other_ids = [i["id"] for i in ranked[TOP_N:TOP_N + OTHER_MAX]]
    return {
        "date": date,
        "top_issues": top,
        "duplicate_issue_ids": excluded,
        "assembly": {"votes": votes, "bills": bills},
        "government": gov,
        "other_issue_ids": other_ids,
        "overview": overview or None,
        "built_at": datetime.now(timezone.utc).isoformat(),
    }
