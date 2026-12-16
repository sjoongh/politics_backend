"""검수용 카드 이미지와 채널 문구. 외부 전송과 생성 API를 사용하지 않는다."""
from io import BytesIO
from urllib.parse import urlencode

from PIL import Image, ImageDraw

from services.reader_notes import Note
from utils.og_image import BRAND, DOMAIN, _font, wrap_text

INK, GREEN, PAPER = '#102535', '#086457', '#faf9f4'
CHANNELS = (
    ("X", "x"), ("Threads", "threads"), ("Instagram", "instagram"),
    ("Facebook", "facebook"), ("네이버 블로그", "naver_blog"),
    ("LinkedIn", "linkedin"), ("카카오톡 채널", "kakao_channel"),
)


def posts(issue_id, headline, note, lead):
    hook = note.question if note else headline
    summary = note.answer if note else lead
    # 긴 문단은 결론이나 단서가 잘릴 수 있어 통째로 빼고 링크로 연결한다.
    short = summary if len(summary) < 175 else ""
    full = f"{hook}\n\n{summary}" if summary else hook
    captions = (
        hook + ("\n\n" + summary if len(hook + summary) <= 116 else ""),
        full + "\n\n어떤 부분이 가장 궁금한가요?",
        full + "\n\n#브리핑코리아 #정책브리핑",
        full + "\n\n관련 이슈와 자료를 한곳에서 확인하세요.",
        full + ("\n\n" + note.detail if note else "") + "\n\n관련 이슈",
        ((note.comparison + "\n\n" + note.limit) if note else full) + "\n\n브리핑 코리아",
        f"{BRAND} | {hook}" + ("\n\n" + short if short else ""),
    )
    result = []
    for (name, source), text in zip(CHANNELS, captions, strict=True):
        query = urlencode(dict(utm_source=source, utm_medium="social", utm_campaign="bk_" + issue_id))
        result.append(dict(channel=name, text=text, url=f"https://{DOMAIN}/issues/{issue_id}?{query}"))
    return result


def card(title, subtitle, stamp, *, comparison: Note | None = None, source=""):
    """1080×1350. 수치나 예외 조건을 말줄임으로 잘라 내지 않는다."""
    image = Image.new("RGB", (1080, 1350), PAPER)
    draw = ImageDraw.Draw(image)

    def label(x, y, text, size, color=INK, weight="bold", anchor="lt"):
        draw.text((x, y), text, font=_font(weight, size), fill=color, anchor=anchor)

    def block(y, text, height, size, *, weight="bold", x=72, width=936, color=INK):
        for pts in range(size, 25, -2):
            font = _font(weight, pts)
            lines = wrap_text(text, font, width, len(text)+1)
            spacing = round(pts * 1.4)
            if len(lines) * spacing <= height:
                for line in lines:
                    label(x, y, line, pts, color, weight)
                    y += spacing
                return y
        raise ValueError("카드에 원문을 온전히 표시할 수 없습니다.")

    label(72, 66, BRAND, 46)
    label(1008, 77, stamp, 29, GREEN, anchor="rt")
    draw.line((72, 147, 1008, 147), fill=INK, width=4)
    if comparison:
        block(194, comparison.comparison, 174, 60)
        for i, row in enumerate(comparison.rows):
            y = 370 + i * 141
            draw.line((72, y, 1008, y), fill='#bccbc6', width=2)
            label(72, y+28, row.place, 34, GREEN)
            label(268, y+19, row.rule, 34)
            block(y+66, row.scope, 72, 26, weight="regular", x=268, width=740)
        block(1090, comparison.limit, 158, 32, weight="regular")
    else:
        label(72, 235, "생활과 제도" if source else "오늘의 이슈", 36, GREEN)
        end = block(334, title, 464, 86)
        if subtitle:
            draw.rectangle((72, end+37, 181, end+46), fill=GREEN)
            bottom = 1080 if source else 1205
            block(end+102, subtitle, bottom-end-102, 48, weight="regular")
        if source:
            label(72, 1116, "근거", 30, GREEN)
            block(1116, source, 106, 30, x=172, width=836, weight="regular")
    draw.line((72, 1245, 1008, 1245), fill=INK, width=2)
    label(72, 1277, DOMAIN, 29)
    label(1008, 1277, "제도 비교" if comparison else "이슈 브리핑", 28, GREEN, anchor="rt")
    out = BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()
