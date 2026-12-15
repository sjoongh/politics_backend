"""뉴스의 명시적인 주제만 분류한다. 사건의 진행 여부는 판단하지 않는다."""
import re

from utils.original_report import Statute

_EVENT = re.compile(r"(?<![가-힣])([가-힣]{3,4})\s+(?:인사)?(청문회|탄핵)")
_GENERIC = {"대통령", "대법원장", "국무총리", "재판관", "국회의원", "국무위원", "후보자",
            "무분별한", "국회가", "국회는", "국민의", "국민이", "국민은", "민주당", "국민의힘"}


def event_key(issue):
    if not (issue.get("auto_key") or "").startswith("news:"):
        return None
    pairs = _EVENT.findall(issue.get("title") or "")
    if len(pairs) != 1 or pairs[0][0] in _GENERIC or pairs[0][0].endswith(("에서", "으로", "대한")):
        return None
    return pairs[0]


def related_statutes(issue, evidence):
    """보도 제목 또는 집필 자료에 대상과 국내 절차의 구체적인 단서가 함께 있을 때만."""
    key = event_key(issue)
    if not key:
        return []
    subject, event = key
    rows = [text for text in evidence if subject in text and event in text
            and not re.search("미국|브라질|필리핀|해외|외국|대만", text)]
    if event == "청문회" and any("인사청문회" in t and
                              re.search("국회|장관 후보자|국무총리 후보자|대법관 후보자", t) for t in rows):
        return [Statute(kind="statute", law="국회법", article=65, sub=2),
                Statute(kind="statute", law="인사청문회법", article=6)]
    if event == "탄핵" and any(re.search("국회|대법원장|헌법재판소|헌재", t) for t in rows):
        return [Statute(kind="statute", law="대한민국헌법", article=65),
                Statute(kind="statute", law="국회법", article=130)]
    return []
