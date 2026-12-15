"""원래의 군집 제목과 분류 키는 그대로 두고, 공개용 주제만 만든다."""
import re
from collections import defaultdict

from utils.issue_topics import event_key


def topic_heading(issue, articles):
    """이슈에 실제 연결된 별개 매체의 제목에서만 대상과 주제의 조합을 찾는다."""
    title = issue.get("title") or ""
    if not issue.get("auto_generated") or not (issue.get("auto_key") or "").startswith("news:"):
        return None
    event = event_key(issue)
    candidates = {}
    if event:
        person, action = event
        # 발언자의 평가를 제목으로 단정하지 않고 절차를 가리키는 명사로만 표시한다.
        if action == "탄핵":
            candidates[f"{person} 대법원장 탄핵 쟁점"] = rf"(?<![가-힣]){person}\s*대법원장\s*탄핵"
        elif action == "청문회":
            candidates[f"{person} 인사청문회"] = rf"(?<![가-힣]){person}\s*(?:[가-힣]{{1,6}}부\s*)?(?:장관\s*)?(?:후보자\s*)?인사청문회"
    elif (resign := re.fullmatch("‘([가-힣]{2,4}) 사퇴’ 논란", title)):
        person = resign[1]
        if person in ((issue.get("entities") or {}).get("people") or []):
            candidates[f"{person} 사퇴 요구"] = rf"(?<![가-힣]){person}\s+사퇴['’”\"]?\s*(?:하라|촉구|요구)"
    elif title in ("‘학력 누락’ 논란", "‘초고속 임명’ 논란"):
        for name in (issue.get("entities") or {}).get("people") or []:
            if not re.fullmatch("[가-힣]{2,4}", name):
                continue
            if "학력" in title:
                candidates[f"{name} 학력 기재 관련 쟁점"] = (
                    rf"(?<![가-힣]){name}[ ,‘']*학력 누락|학력 누락(?: 논란)?[’' ]+{name}(?![가-힣])"
                )
            else:
                candidates[f"{name} 장관 임명"] = rf"(?<![가-힣]){name}\s*(?:(?:[가-힣]{{1,6}}부|행안)\s*)?장관\s*임명"
    if not candidates:
        return None
    from utils.issue_rules import press_source
    support = defaultdict(dict)
    for aid in issue.get("article_ids") or []:
        row = articles.get(aid) or {}
        text = row.get("title") or ""
        outlet = press_source(row.get("source"), row.get("source_url") or "")
        if not outlet or outlet in ("정치", "미분류", "언론사"):
            continue
        for label, pattern in candidates.items():
            if re.search(pattern, text):
                support[label].setdefault(outlet, (aid, text))
    valid = [(label, rows) for label, rows in support.items() if len({t for _, t in rows.values()}) >= 2]
    if len(valid) != 1:
        return None
    label, rows = valid[0]
    return {"basis": title, "label": label, "article_ids": sorted(aid for aid, _ in rows.values())}


def display_title(issue):
    topic = issue.get("topic_heading") or {}
    if (issue.get("auto_generated") and (issue.get("auto_key") or "").startswith("news:")
            and topic.get("basis") == issue.get("title") and len(set(topic.get("article_ids") or [])) >= 2
            and set(topic["article_ids"]).issubset(issue.get("article_ids") or [])):
        return topic.get("label")
    return None
