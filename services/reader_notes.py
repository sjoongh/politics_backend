"""검수용 제도 설명. 기준일·근거를 붙이고, 개별 사건의 결론이나 시행 여부를 추정하지 않는다."""
from dataclasses import dataclass
import re

from utils.original_report import Draft, Statute, Vote


def law(name, article):
    return Statute(kind="statute", law=name, article=article).url


@dataclass(frozen=True)
class Comparison:
    place: str
    rule: str
    scope: str
    source: str
    url: str


@dataclass(frozen=True)
class Note:
    checked: str
    question: str
    answer: str
    detail: str
    comparison: str
    rows: tuple[Comparison, ...]
    limit: str
    sources: tuple[tuple[str, str], ...]


US = "https://www.archives.gov/founding-docs/constitution-transcript"
DE = "https://www.gesetze-im-internet.de/englisch_gg/englisch_gg.html"
CUSTOMS_BILL = "PRC_3A36F335E7C14BE1BBCC79BDF1FAF7"
BILL_PAGE = "https://likms.assembly.go.kr/bill/bi/billDetailPage.do?billId=" + CUSTOMS_BILL + "&currMenuNo=2600044"
BILL_PDF = "https://likms.assembly.go.kr/filegate/servlet/FileGate?bookId=df6fffbc-5403-479d-9e17-29edc7d92e04&type=1"

CUSTOMS = Note(
    "2026-12-16",
    "수입 신고 기한이 줄면 배송도 빨라질까?",
    "개정안은 특정 수입품의 신고 기한을 30일에서 20일로 줄인다. 업체가 신고할 수 있는 기간이 10일 짧아진다. 소비자 배송일이나 판매가격을 정한 조항은 아니다.",
    "국회에서 12월 2일 가결돼 11일 정부로 이송됐다. 확인 시점에 국회 기록에서 공포일은 확인되지 않았다. "
    "의안은 이 조항을 2027년 1월 1일부터 시행하고, 시행 뒤 지정장치장·보세창고에 반입하거나 보세구역 밖에 장치하는 물품부터 적용하도록 했다. "
    "할당관세 집중관리품목 등 대통령령으로 정하는 대상에 한한다. 반입·장치 뒤 집중관리품목이 되면 관리 시작일부터 20일째와 원래 반입·장치일부터 30일째 중 이른 날이 기한이다. "
    "예를 들어 반입 15일 뒤 관리가 시작되면 35일째가 아니라 30일째가 한도다. 실제 적용 전 공포문과 시행령을 확인해야 한다.",
    "수입 화물에 어떤 기한이 붙을까?",
    (
        Comparison("한국", "30일 → 20일", "개정안상 지정 물품의 신고 기한. 원칙적으로 반입일 또는 장치일부터 계산한다.", "의안 제2223412호 14·18·19쪽", BILL_PDF),
        Comparison("미국", "15일", "일반 수입신고 대상은 하역 후 달력일로 계산한다. 보세운송 화물은 목적항 도착이 기준이다.", "미국 연방규정 19 CFR §141.5, 2025년판", "https://www.govinfo.gov/content/pkg/CFR-2025-title19-vol2/pdf/CFR-2025-title19-vol2-sec141-5.pdf"),
        Comparison("일본", "1개월 경과", "지정보세지역에 들어온 외국 화물을 세관장이 법정 사유에 따라 수용할 수 있는 시점이다.", "일본 관세법 제80조 제1항 제1호", "https://laws.e-gov.go.jp/law/329AC0000000061#Mp-At_80"),
        Comparison("스위스", "다음 근무일까지", "제시·요약신고된 물품은 세관 제시 다음 근무일까지 신고하는 것이 원칙이다. 세관이 운영 여건에 따라 조정할 수 있다.", "스위스 ZV-BAZG 제4조", "https://www.fedlex.admin.ch/eli/cc/2007/253/de#art_4"),
        Comparison("유럽연합", "최대 90일", "독일·프랑스 등 EU 관세영역에서 비연합 물품을 임시보관할 수 있는 기간이다. 그 안에 세관절차에 넣거나 재수출해야 한다.", "유럽위원회 · 연합관세법 제149조", "https://taxation-customs.ec.europa.eu/customs/customs-procedure-imports-and-exports/importation_en"),
    ),
    "한국의 기한 단축 폭은 10일, 약 33%다. 각국의 대상·기산점·절차가 달라 이 숫자로 통관 속도나 소비자 배송 순위를 매길 수 없다.",
    (("국회 의안 제2223412호", BILL_PAGE), ("관세법 제241조", law("관세법", 241))),
)

JUDGES = Note(
    "2026-12-16",
    "대법원장이 직무를 못 하면 내 재판도 멈출까?",
    "대법원장이 직무를 수행할 수 없으면 선임대법관이 권한을 대행한다. 탄핵 논의만으로 개별 사건의 재판 날짜나 판결 효력이 바뀐다고 볼 수 없다.",
    "국회가 법관에 대한 탄핵소추를 의결하면 심판이 있을 때까지 당사자의 권한 행사가 정지된다. "
    "국회 소추와 헌법재판소의 파면 결정은 별개다. 사건 당사자는 담당 법원의 기일 통지를 확인해야 한다. "
    "이 절차 설명만으로 특정 소추안의 의결 여부나 개별 재판의 지연 여부를 판단할 수 없다.",
    "법관의 파면은 누가 결정할까?",
    (
        Comparison("한국", "재판관 6명 이상", "헌법재판소의 정원은 9명이다. 탄핵을 인용하려면 재판관 6명 이상이 찬성해야 한다.", "대한민국헌법 제113조", law("대한민국헌법", 113)),
        Comparison("미국", "출석 상원의원 3분의 2 이상", "하원이 소추하고 상원이 심판한다. 100명이 출석하면 유죄에 67명 이상이 찬성해야 한다.", "미국 헌법 제1조 제2·3절", US),
        Comparison("일본", "참여 재판원 3분의 2 이상", "양원 의원 7명씩이 재판소를 구성한다. 14명 모두 심리에 참여하면 파면에 10명 이상이 필요하다.", "일본 재판관탄핵재판소 · 심리와 판결", "https://www.dangai.go.jp/intro/intro3.html"),
        Comparison("독일", "연방헌법재판소", "연방하원이 신청한다. 헌법질서 침해 시 3분의 2 다수로 전보·퇴직 명령, 고의라면 파면도 가능하다.", "독일 기본법 제98조 제2항", DE),
        Comparison("스위스", "연방대법원장 임기 2년", "연방의회가 법원장을 선출한다. 한 차례 재선할 수 있다. 연방대법관 임기는 6년이다.", "스위스 연방대법원법 제5·9·14조", "https://www.fedlex.admin.ch/eli/cc/2006/218/de#art_14"),
    ),
    "한국은 필요한 최소 찬성 인원이 고정되고 미국·일본은 참여 인원이 기준이다. 스위스는 임기를 비교했다. 한국 대법원장은 6년 단임으로 스위스의 한 임기보다 4년 길다.",
    (("헌법 제65조 · 소추의 효과", law("대한민국헌법", 65)), ("법원조직법 제13조 · 권한대행", law("법원조직법", 13)),
     ("헌법 제111조 · 헌법재판소 구성", law("대한민국헌법", 111)), ("헌법 제105조 · 임기", law("대한민국헌법", 105))),
)

MINISTERS = Note(
    "2026-12-16",
    "장관 청문회가 늦어지면 지원금도 늦어질까?",
    "장관 후보자 검증 일정만으로 지원금 지급일이나 신청 자격이 바뀌지는 않는다. 내 신청에 영향이 있는지는 해당 사업의 공고와 지급 일정을 확인해야 한다.",
    "국회는 요청안 제출일부터 원칙적으로 20일 안에 청문을 마쳐야 한다. 부득이하게 보고서를 보내지 못하면 대통령 등은 다음 날부터 10일 이내의 범위에서 송부를 다시 요청할 수 있다. "
    "이 기간에도 보고서가 오지 않으면 장관을 임명할 수 있다. 국회 임명동의가 필요한 국무총리 등은 다른 절차를 따른다.",
    "장관을 정할 때 의회는 어떤 역할을 할까?",
    (
        Comparison("한국", "국회 인사청문", "국무총리가 국무위원 중에서 제청하고 대통령이 임명한다. 장관 인사청문 보고서 채택과 국회 임명동의는 구별된다.", "헌법 제94조", law("대한민국헌법", 94)),
        Comparison("미국", "상원 인준", "연방 부처 장관은 대통령이 지명하고 상원의 동의를 받아 임명한다.", "미국 헌법 제2조 제2절", US),
        Comparison("일본", "총리가 임명", "국무대신의 과반수는 국회의원 중에서 뽑아야 한다.", "일본 헌법 제68조", "https://laws.e-gov.go.jp/law/321CONSTITUTION#Mp-At_68"),
        Comparison("독일", "총리 제안", "연방총리가 제안하면 연방대통령이 연방장관을 임명한다.", "독일 기본법 제64조", DE),
        Comparison("스위스", "연방의회가 선출", "연방정부를 구성하는 연방평의원 7명을 의회가 4년 임기로 선출한다.", "스위스 연방정부 · 선거", "https://www.admin.ch/en/federal-council-election"),
    ),
    "한국에서 청문 기한 20일과 추가 송부 요청 기간 최대 10일은 서로 다른 절차다. 스위스는 합의제 정부여서 한국의 개별 장관 인선과 일대일로 대응하지 않는다.",
    (("국회법 제65조의2", Statute(kind="statute", law="국회법", article=65, sub=2).url),
     ("인사청문회법 제6조", law("인사청문회법", 6)), ("헌법 제87조", law("대한민국헌법", 87)),
     ("헌법 제86조 · 국무총리", law("대한민국헌법", 86))),
)


def note_for(draft: Draft) -> Note | None:
    """검수 후보만 연결한다. 제목의 주제어만으로 숫자나 해외 규정을 붙이지 않는다."""
    if any(isinstance(s, Vote) and s.bill_id == CUSTOMS_BILL for s in draft.sources):
        return CUSTOMS
    laws = {(s.law, s.article, s.sub) for s in draft.sources if isinstance(s, Statute)}
    text = ' '.join(p.text for p in draft.story.paragraphs)
    if ({("대한민국헌법", 65, 0), ("국회법", 130, 0)} <= laws and
            re.search(r"대법원장(?:에 대한|의)?\s*탄핵", text)):
        return JUDGES
    if ({("국회법", 65, 2), ("인사청문회법", 6, 0)} <= laws and
            re.search(r"장관\s*후보자(?:의)?\s*(?:인사)?청문회", text)):
        return MINISTERS
    return None
