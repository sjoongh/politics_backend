"""독립 기사 계약. 편집용 원자료와 이슈 상세에 노출할 필드를 분리한다."""
from datetime import date, datetime
from hashlib import sha256
import json
import re
from typing import Annotated, Literal, Union
from urllib.parse import urlencode

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Key = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,128}$")]
Line = Annotated[str, StringConstraints(strip_whitespace=True, min_length=5, max_length=450,
                                        pattern=r"^[^<>\r\n]+$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Statute(Strict):
    kind: Literal["statute"]
    law: str = Field(pattern=r"^[가-힣0-9ㆍ· ]{2,80}$")
    article: int = Field(ge=1, le=9999)
    sub: int = Field(default=0, ge=0, le=99)

    @property
    def label(self):
        return f"{self.law} 제{self.article}조" + (f"의{self.sub}" if self.sub else "")

    @property
    def url(self):
        query = urlencode({"lsNm": self.law, "joNo": f"{self.article:04}{self.sub:02}", "mode": 11})
        return "https://www.law.go.kr/LSW/lsLinkProc.do?" + query


class Vote(Strict):
    kind: Literal["vote"]
    bill_id: str = Field(pattern=r"^PRC_[A-Z0-9]{20,45}$")

    @property
    def label(self):
        return "국회 본회의 표결"

    @property
    def url(self):
        return "https://likms.assembly.go.kr/bill/billDetail.do?billId=" + self.bill_id


Reference = Annotated[Union[Statute, Vote], Field(discriminator="kind")]


class Assignment(Strict):
    issue_id: Key
    sources: list[Reference] = Field(min_length=1, max_length=6)

    @model_validator(mode="after")
    def unique_sources(self):
        if len({s.url for s in self.sources}) != len(self.sources):
            raise ValueError("같은 근거를 중복 지정했습니다.")
        return self


class PressRecord(Strict):
    article_id: Key
    outlet: str = Field(min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=500)
    url: str = Field(max_length=2048)
    fetched_at: datetime
    body_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")


class Paragraph(Strict):
    text: Line
    refs: list[int] = Field(min_length=1, max_length=10)


class Story(Strict):
    headline: Line = Field(max_length=90)
    paragraphs: list[Paragraph] = Field(min_length=2, max_length=6)


class Research(Assignment):
    """집필 전후에 자료 순서와 버전을 고정한다. 원문은 보관하지 않는다."""
    evidence_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    press: list[PressRecord] = Field(default_factory=list, max_length=4)


class Draft(Research):
    story: Story

    @model_validator(mode="after")
    def check_citations(self):
        used = set()
        for p in self.story.paragraphs:
            if len(set(p.refs)) != len(p.refs):
                raise ValueError("문단 내 중복 출처")
            used.update(p.refs)
        # 기존 법령 전용 원고도 읽을 수 있다. 혼합 원고에는 서로 다른 매체가 필요하다.
        if self.press:
            for field in ("outlet", "url", "article_id", "body_sha256"):
                if len(self.press) < 2 or len({getattr(s, field) for s in self.press}) != len(self.press):
                    raise ValueError("서로 다른 매체의 중복되지 않은 보도가 필요합니다.")
        official = set(range(1, len(self.sources) + 1))
        if self.press and len(used - official) < 2:
            raise ValueError("두 매체 이상의 보도를 문단에 연결하세요.")
        if not official <= used or not used <= set(range(1, len(self.sources) + len(self.press) + 1)):
            raise ValueError("누락되거나 존재하지 않는 출처 번호")
        return self

    def check_evidence(self, evidence: list[str]):
        if len(evidence) != len(self.sources) + len(self.press) or fingerprint(evidence) != self.evidence_sha256:
            raise ValueError("원자료가 변경됐습니다. 다시 작성하고 검수하세요.")
        if any(isinstance(s, Vote) for s in self.sources):
            for text in [self.story.headline, *(p.text for p in self.story.paragraphs)]:
                if re.search(r"가결|부결|통과|의결|과반|만장일치|당론", text):
                    raise ValueError("집계만으로 표결 결과나 당론을 추정할 수 없습니다.")
        for text in [self.story.headline, *(p.text for p in self.story.paragraphs)]:
            if self.press and (re.search(r"\[\s*\d+(?:\s*,\s*\d+)*\s*\]|(?:출처|참고자료)\s*[:：]", text)
                               or any(r.outlet in text or (len(r.article_id) >= 12 and r.article_id in text) for r in self.press)):
                raise ValueError("내부 참조가 원고에 포함됐습니다.")
        for p in self.story.paragraphs:
            check_text(p.text, [evidence[i - 1] for i in p.refs], all_sources=evidence)
        check_text(self.story.headline, evidence)


def fingerprint(value):
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(payload.encode()).hexdigest()


def check_text(text, evidence, *, all_sources=None):
    # 기계 검사는 명백한 오류만 잡는다. 귀속·시점·예외·찬반 뒤바뀜은 원자료 대조가 필요하다.
    if re.search(r"https?://|www\.|[“”\"「」]|기자\s*=|보도에 따르면", text, re.I):
        raise ValueError("인용·외부 링크·언론사 표현을 점검하세요.")
    numbers = lambda s: set(re.findall(r"[0-9]+(?:\.[0-9]+)?", s))
    if numbers(text) - numbers(" ".join(evidence)):
        raise ValueError("인용한 자료에 없는 숫자")
    compact = lambda s: re.sub(r"[\W_]", "", s)
    body = compact(text)
    for source in all_sources or evidence:
        original = compact(source)
        if any(body[i:i+24] in original for i in range(len(body) - 23)):
            raise ValueError("원자료와 긴 표현이 겹칩니다. 독립 서술이 필요합니다.")


class Released(Draft):
    reviewed_on: date
    revision: int = Field(ge=1)


class PublicParagraph(Strict):
    text: Line


class PublicEdition(Strict):
    issue_id: Key
    headline: Line = Field(max_length=90)
    paragraphs: list[PublicParagraph] = Field(min_length=2, max_length=6)
    reviewed_on: date
    revision: int = Field(ge=1)

    @classmethod
    def from_release(cls, r: Released):
        return cls(issue_id=r.issue_id, headline=r.story.headline,
                   paragraphs=[PublicParagraph(text=p.text) for p in r.story.paragraphs],
                   reviewed_on=r.reviewed_on, revision=r.revision)


def public_report(issue_id: str, raw):
    """검수일·판번호와 자체 원고만 공개한다. 구 클라이언트에는 빈 참조 배열을 준다."""
    if not isinstance(raw, dict):
        return None
    try:
        payload = json.dumps(raw, ensure_ascii=False)
        if "story" in raw:
            edition = PublicEdition.from_release(Released.model_validate_json(payload))
        else:
            edition = PublicEdition.model_validate_json(payload)
    except (ValueError, TypeError):
        return None
    if edition.issue_id != issue_id:
        return None
    return {"headline": edition.headline, "reviewed_on": edition.reviewed_on.isoformat(),
            "revision": edition.revision, "sources": [],
            "paragraphs": [{"text": p.text, "refs": []} for p in edition.paragraphs]}
