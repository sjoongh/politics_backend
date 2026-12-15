"""집필 시점에 공개 기사 페이지의 텍스트만 메모리로 읽는다."""
import re
from urllib.parse import urljoin, urlsplit

import httpx

from utils.issue_rules import PRESS_DOMAINS


def publisher(url):
    parts = urlsplit(url)
    host = parts.hostname or ""
    if (parts.scheme not in ("http", "https") or parts.port not in (None, 80, 443)
            or parts.username is not None or "\\" in url or not host.isascii()):
        raise ValueError("잘못된 보도 주소")
    for domain, name in PRESS_DOMAINS.items():
        if host == domain or host.endswith("." + domain):
            return name
    raise ValueError("RSS 매체 도메인과 일치하지 않습니다.")


def fetch_article_text(url):
    import trafilatura
    outlet = publisher(url)
    with httpx.Client(timeout=8, follow_redirects=False, trust_env=False,
                      headers={"User-Agent": "BriefingKoreaBot/1.0"}) as client:
        for _ in range(4):
            if publisher(url) != outlet:
                raise ValueError("다른 매체로 이동한 링크")
            with client.stream("GET", url) as r:
                if r.is_redirect and r.headers.get("location"):
                    url = urljoin(url, r.headers["location"])
                    continue
                r.raise_for_status()
                if "html" not in r.headers.get("content-type", "").lower():
                    raise ValueError("기사 HTML이 아닙니다.")
                data = bytearray()
                for chunk in r.iter_bytes(chunk_size=65536):
                    if len(data) + len(chunk) > 4_000_000:
                        raise ValueError("기사 페이지 용량 초과")
                    data.extend(chunk)
                text = trafilatura.extract(bytes(data), include_comments=False, include_tables=False,
                                           favor_precision=True) or ""
                text = " ".join(text.split())
                text = re.split(r"기사문의 및 제보|무단\s*(?:전재|복제)|ⓒ", text, maxsplit=1)[0].strip()
                text = re.sub(r"[\w.+-]+@[\w.-]+\.\w+", "", text)
                if len(text) < 150:
                    raise ValueError("기사 본문 부족")
                return text[:5000]
    raise ValueError("기사 링크 이동 횟수 초과")
