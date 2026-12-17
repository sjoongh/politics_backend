"""독립 기사 계약. 편집용 원자료와 이슈 상세에 노출할 필드를 분리한다."""
from datetime import date, datetime
from hashlib import sha256
import json
import re
from typing import Annotated, Literal, Union, get_args
from urllib.parse import urlencode

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Key = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,128}$")]
Line = Annotated[str, StringConstraints(strip_whitespace=True, min_length=5, max_length=450,
                                        pattern=r"^[^<>\r\n]+$")]
Party = Annotated[str, StringConstraints(pattern=r"^[가-힣A-Za-z0-9· ]{0,40}$")]
MAX_CHECKED = 40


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


class CheckedRecord(Strict):
    """편집자가 원문을 확인한 날짜별 기록. URL은 열람용이며 수집 요청에 쓰지 않는다."""
    kind: Literal["record", "survey"]
    label: Line
    url: str = Field(pattern=r"^https://[^\s<>\"']+$", max_length=2048)
    checked: date
    party: Party = ""

    @property
    def is_statute(self):
        # 조문 링크를 직접 확인한 메모도 개별 사건에 대한 기록은 아니다.
        return self.url.startswith(("https://www.law.go.kr/LSW/lsLinkProc.do?", "https://www.law.go.kr/법령/"))

    @model_validator(mode="after")
    def source_type(self):
        if self.kind == "survey" and self.party:
            raise ValueError("여론조사는 정당의 공식 발표로 사용할 수 없습니다.")
        return self


class HistoricalRecord(Strict):
    """같은 이슈의 과거 확인본. 오늘의 공식 입장·사건 진행 근거와 구별한다."""
    kind: Literal["history"]
    ref: CheckedRecord
    digest: str = Field(pattern=r"^[a-f0-9]{64}$")

    @property
    def label(self):
        return f"과거 자료 · {self.ref.checked} 확인 · {self.ref.label}"

    @property
    def url(self):
        return self.ref.url


Reference = Annotated[Union[Statute, Vote, CheckedRecord, HistoricalRecord], Field(discriminator="kind")]


class Assignment(Strict):
    issue_id: Key
    sources: list[Reference] = Field(min_length=1, max_length=MAX_CHECKED + 6)

    @model_validator(mode="after")
    def unique_sources(self):
        if len({s.url for s in self.sources}) != len(self.sources):
            raise ValueError("같은 근거를 중복 지정했습니다.")
        checked = sum(isinstance(s, (CheckedRecord, HistoricalRecord)) for s in self.sources)
        if checked > MAX_CHECKED or not 1 <= len(self.sources) - checked <= 6:
            raise ValueError("기존 법령 또는 법률 표결 자료 1~6건이 필요합니다.")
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


Section = Literal["사건 경과", "배경", "정당 입장", "검증과 반론", "AI 분석", "정치적 이해관계", "생활 영향", "시나리오",
                  "경쟁 가설", "시점 분석"]
SECTIONS = get_args(Section)


class AnalysisParagraph(Paragraph):
    section: Section
    party: Party
    text: Annotated[Line, StringConstraints(max_length=420)]

    @model_validator(mode="after")
    def attribution(self):
        if bool(self.party) != (self.section == "정당 입장") or self.party != self.party.strip():
            raise ValueError("정당 입장에만 정당명을 지정하세요.")
        if self.party and self.party not in self.text:
            raise ValueError("본문에 발언 주체인 정당명을 명시하세요.")
        return self


class InterestParagraph(AnalysisParagraph):
    section: Literal["정치적 이해관계"]
    actor: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=50,
                                          pattern=r"^[^<>\r\n]+$")]
    effect: Literal["확인된 이익", "확인된 손해", "권한과 책임", "가능한 이익", "가능한 손해", "판단 유보"]

    @model_validator(mode="after")
    def subject_in_text(self):
        if self.actor not in self.text:
            raise ValueError("이해관계의 주체를 본문에 명시하세요.")
        return self


class HypothesisParagraph(AnalysisParagraph):
    section: Literal["경쟁 가설"]
    actor: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=50,
                                          pattern=r"^[가-힣A-Za-z0-9· ]+$")]
    counter: Annotated[Line, StringConstraints(max_length=300)]
    move: Annotated[Line, StringConstraints(max_length=300)]
    supports: Annotated[Line, StringConstraints(max_length=180)]
    weakens: Annotated[Line, StringConstraints(max_length=180)]

    @model_validator(mode="after")
    def testable(self):
        if self.actor not in self.move or self.actor not in self.text:
            raise ValueError("가설과 예상 행동에 주체를 명시하세요.")
        if len({re.sub(r"[\W_]", "", s) for s in self.prose()}) != 5:
            raise ValueError("가설, 반론, 예상 행동과 서로 다른 검증 신호를 작성하세요.")
        if not re.search(r"가능성|가설|수 있|수도 있|해석|추정|여지", self.text):
            raise ValueError("확인하지 못한 동기는 가설로만 서술하세요.")
        return self

    def prose(self):
        return (self.text, self.counter, self.move, self.supports, self.weakens)


class AnalysisStory(Strict):
    """근거가 있는 항목만 쓴다. 해외 비교와 원문 목록은 검수본에서 실제 자료로 구성한다."""
    headline: Annotated[Line, StringConstraints(max_length=90)]
    paragraphs: list[HypothesisParagraph | InterestParagraph | AnalysisParagraph] = Field(min_length=3, max_length=48)

    @property
    def hypotheses(self):
        return [p for p in self.paragraphs if isinstance(p, HypothesisParagraph)]

    @model_validator(mode="after")
    def structure(self):
        keys = [p.section for p in self.paragraphs]
        if keys != sorted(keys, key=SECTIONS.index) or not {"사건 경과", "검증과 반론", "AI 분석"} <= set(keys):
            raise ValueError("경과, 검증과 반론, AI 분석을 구분하고 순서를 확인하세요.")
        if len({p.text for p in self.paragraphs}) != len(keys):
            raise ValueError("같은 문단을 여러 항목에 반복할 수 없습니다.")
        cases = self.hypotheses
        if len(cases) != keys.count("경쟁 가설"):
            raise ValueError("경쟁 가설에 예상 행동과 반증 조건을 함께 기록하세요.")
        if cases or "시점 분석" in keys:
            if not (2 <= len(cases) <= 5 and 1 <= keys.count("시점 분석") <= 3):
                raise ValueError("경쟁 가설 2~5개와 시점 분석 1~3개를 함께 작성하세요.")
            if len({p.move for p in cases}) != len(cases):
                raise ValueError("경쟁 가설을 구분할 수 있는 행동을 적으세요.")
        if len(keys) - len(cases) - keys.count("시점 분석") > 40:
            raise ValueError("기존 기사 본문은 40문단 이내로 작성하세요.")
        return self


def reader_text(p: Paragraph) -> str:
    if isinstance(p, InterestParagraph):
        return f"이해관계 · {p.effect} · {p.text}"
    if isinstance(p, AnalysisParagraph) and p.section != "사건 경과":
        return f"{p.section} · {p.text}"
    return p.text


def reader_lines(story: AnalysisStory | Story):
    """공개용·검수용 텍스트에서 가설의 한계와 반증 조건이 빠지지 않도록 한다."""
    cases = story.hypotheses if isinstance(story, AnalysisStory) else []
    for p in story.paragraphs:
        if isinstance(p, HypothesisParagraph):
            n = cases.index(p) + 1
            yield f"가설 {n} · {p.text}"
            yield f"반론 · {p.counter}"
        else:
            yield reader_text(p)
    for n, p in enumerate(cases, 1):
        yield f"예상 행동 {n} · {p.move}"
    for n, p in enumerate(cases, 1):
        yield f"가설 {n}을 뒷받침할 신호 · {p.supports}"
        yield f"가설 {n}을 약화할 신호 · {p.weakens}"


class Research(Assignment):
    """집필 전후에 자료 순서와 버전을 고정한다. 원문은 보관하지 않는다."""
    evidence_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    press: list[PressRecord] = Field(default_factory=list, max_length=4)


class Draft(Research):
    story: AnalysisStory | Story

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
        required = {i for i in official if not isinstance(self.sources[i-1], HistoricalRecord)}
        if not required <= used or not used <= set(range(1, len(self.sources) + len(self.press) + 1)):
            raise ValueError("누락되거나 존재하지 않는 출처 번호")
        if isinstance(self.story, AnalysisStory):
            if not self.press:
                raise ValueError("새 분석 원고에는 두 매체 이상의 보도가 필요합니다.")
            parties = {s.party for s in self.sources if isinstance(s, CheckedRecord) and s.party}
            if not parties <= {p.party for p in self.story.paragraphs}:
                raise ValueError("확인된 정당 입장이 누락됐습니다.")
        return self

    def check_evidence(self, evidence: list[str]):
        if len(evidence) != len(self.sources) + len(self.press) or fingerprint(evidence) != self.evidence_sha256:
            raise ValueError("원자료가 변경됐습니다. 다시 작성하고 검수하세요.")
        passages = [(p, text) for p in self.story.paragraphs for text in
                    (p.prose() if isinstance(p, HypothesisParagraph) else (p.text,))]
        texts = [self.story.headline, *(t for _, t in passages)]
        if any(isinstance(s, Vote) for s in self.sources):
            for text in texts:
                if re.search(r"가결|부결|통과|의결|과반|만장일치|당론", text):
                    raise ValueError("집계만으로 표결 결과나 당론을 추정할 수 없습니다.")
        for text in texts:
            if self.press and (re.search(r"\[\s*\d+(?:\s*,\s*\d+)*\s*\]|(?:출처|참고자료)\s*[:：]", text)
                               or any(r.outlet in text or (len(r.article_id) >= 12 and r.article_id in text) for r in self.press)):
                raise ValueError("내부 참조가 원고에 포함됐습니다.")
        for p, text in passages:
            check_text(text, [evidence[i - 1] for i in p.refs], all_sources=evidence)
        for p in self.story.paragraphs:
            if isinstance(p, AnalysisParagraph):
                self.check_analysis(p, evidence)
        check_text(self.story.headline, evidence)

    def check_analysis(self, p: AnalysisParagraph, evidence: list[str]):
        cited = [self.sources[i-1] for i in p.refs if i <= len(self.sources)]
        news = [evidence[i-1] for i in p.refs if i > len(self.sources)]
        current = [s for s in cited if not isinstance(s, HistoricalRecord)]
        if len(current) != len(cited) and ((not current and not news) or
                p.section not in ("배경", "검증과 반론", "AI 분석", "경쟁 가설", "시점 분석")):
            raise ValueError("과거 자료는 현재 근거와 대조하는 용도로만 쓰세요.")
        cited = current
        if p.section in ("사건 경과", "배경", "검증과 반론", "정치적 이해관계", "AI 분석") and not news and all(
                isinstance(s, Statute) or (isinstance(s, CheckedRecord) and s.is_statute) for s in cited):
            raise ValueError("법령만으로 개별 사건을 설명할 수 없습니다.")
        if p.party:
            direct = [s for s in self.sources if isinstance(s, CheckedRecord) and s.party == p.party]
            if direct and not any(s in cited for s in direct):
                raise ValueError("해당 정당의 확인된 발표를 연결하세요.")
            if not direct and not any(p.party in text for text in news):
                raise ValueError("인용한 보도에서 해당 정당을 확인할 수 없습니다.")
        independent = any(not isinstance(s, CheckedRecord) or (not s.party and s.kind == "record")
                          for s in cited)
        if p.section == "AI 분석" and (len(cited) + len(news) < 2 or not independent):
            raise ValueError("AI 분석에는 공식 근거와 대조 자료가 필요합니다.")
        if p.section in ("경쟁 가설", "시점 분석"):
            event = any(isinstance(s, Vote) or (isinstance(s, CheckedRecord) and s.kind == "record"
                        and not s.party and not s.is_statute) for s in cited)
            if not independent or len(cited) + len(news) < 2 or (not event and len(news) < 2):
                raise ValueError("가설과 시점 분석에 공식 근거와 대조 가능한 사건 기록이 필요합니다.")
        if isinstance(p, InterestParagraph):
            if p.effect != "판단 유보" and len(p.refs) < 2:
                raise ValueError("이해득실은 서로 다른 근거를 대조하세요.")
            if p.effect in ("확인된 이익", "확인된 손해", "권한과 책임"):
                event = any(isinstance(s, Vote) or (isinstance(s, CheckedRecord)
                            and s.kind == "record" and not s.party and not s.is_statute) for s in cited)
                if not event and not (independent and len(news) >= 2):
                    raise ValueError("정당 주장이나 여론조사만으로 손익과 권한 변화를 확정할 수 없습니다.")
        if p.section == "시나리오" and not re.search(r"면\b|경우|때는|때에는|따라|여부", p.text):
            raise ValueError("예상 결과의 조건을 명시하세요.")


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
    paragraphs: list[PublicParagraph] = Field(min_length=2, max_length=68)
    reviewed_on: date
    revision: int = Field(ge=1)

    @classmethod
    def from_release(cls, r: Released):
        return cls(issue_id=r.issue_id, headline=r.story.headline,
                   paragraphs=[PublicParagraph(text=text) for text in reader_lines(r.story)],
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
