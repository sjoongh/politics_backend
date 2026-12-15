from datetime import datetime
try:
    import feedparser
except ImportError:
    feedparser = None
from urllib.parse import urlsplit
from typing import Dict, Any, Optional
from firebase.firebase_config import db
from google.cloud import firestore
from utils.issue_rules import article_public, press_source
from utils.collect_config import press_feeds_enabled
import hashlib
import re
import asyncio
import threading
import requests
from utils.digest import matches_interests
from utils.gemini_rest import parse_query
from utils.search_rank import rank_articles
from utils.personalize import build_profile, pick_reason, diversify
from utils.ttl_cache import TTLCache

# 공개 API(검색·AI검색·맞춤·다이제스트·목록 앞쪽 페이지)가 공유하는 최근 기사 후보.
# 호출마다 300건을 새로 읽던 것을 warm 인스턴스당 5분에 한 번으로 줄인다(Firestore 무료 읽기 보호).
RECENT_POOL = 300
_recent_cache = TTLCache(maxsize=1, ttl=300)
_recent_lock = threading.Lock()   # 만료 순간 동시 요청이 각자 300건을 읽지 않게(한 번만 로드)


def reset_recent_cache():
    _recent_cache.clear()


def recent_articles():
    """최근순 기사 RECENT_POOL건. 호출자마다 사본을 준다(개인화 사유 등 변형이 캐시에 새지 않게)."""
    rows = _recent_cache.get("recent")
    if rows is None:
        with _recent_lock:
            rows = _recent_cache.get("recent")
            if rows is None:
                docs = (db.collection("articles")
                        .order_by("published_at", direction=firestore.Query.DESCENDING)
                        .limit(RECENT_POOL).stream())
                rows = [article_public(doc.to_dict()) for doc in docs]
                _recent_cache.set("recent", rows)
    return [dict(r) for r in rows]

READ_ERROR_BREAKER = 3   # 중복판정 읽기 오류가 이만큼 쌓이면 남은 피드는 다음 실행으로 미룬다


class NewsService:
    def __init__(self):
        self.rss_feeds = {
            "정치": [
                "https://www.yna.co.kr/rss/politics.xml", # 연합뉴스 정치
                "https://www.yonhapnewstv.co.kr/category/news/politics/feed/", # 연합뉴스TV 정치
                "https://www.hankyung.com/feed/politics", # 한국경제 정치
                "https://www.segye.com/Articles/RSSList/segye_politic.xml", # 세계일보 정치
                "http://www.hani.co.kr/rss/politics/", # 한겨레 정치
                "https://rss.donga.com/politics.xml",  # 동아일보 정치
                "https://feeds.bbci.co.uk/korean/rss.xml",  # BBC 코리아 (외신)
                "http://www.khan.co.kr/rss/rssdata/politic_news.xml",  # 경향신문 정치
                "https://news.sbs.co.kr/news/SectionRssFeed.do?sectionId=01",  # SBS 정치
                "http://rss.ohmynews.com/rss/politics.xml",  # 오마이뉴스 정치
                "https://www.chosun.com/arc/outboundfeeds/rss/category/politics/?outputType=xml",  # 조선일보(보수)
                "https://www.pressian.com/api/v3/site/rss/section/65",  # 프레시안(진보)
                "https://www.newsis.com/RSS/politics.xml",  # 뉴시스(통신)
                "https://www.seoul.co.kr/xml/rss/rss_politics.xml",  # 서울신문
                "https://news-ex.jtbc.co.kr/v1/get/rss/section/politics",  # JTBC 정치
            ],
            # korea.kr 정책브리핑 RSS(대통령·정책·정부)는 2026-07-01 중단. 정부 보도자료는 source_ingest_service가 source_items(gov_policy)로 수집한다.
        }
        self.request_delay = 3  # RSS 요청 간 3초 지연

    def _generate_article_id(self, title: str, source_url: str) -> str:
        """기사 고유 ID 생성"""
        content = f"{title}{source_url}"
        return hashlib.md5(content.encode()).hexdigest()

    def _clean_text(self, text: str) -> str:
        """텍스트 정리 (HTML 태그 제거 등)"""
        # HTML 태그 제거
        clean = re.compile('<.*?>')
        text = re.sub(clean, '', text)

        # 연속된 공백 제거
        text = re.sub(r'\s+', ' ', text)

        return text.strip()

    async def collect_news_from_rss(self, category: str = None) -> Dict[str, Any]:
        try:
            if not press_feeds_enabled():
                return {"success": True, "message": "언론사 피드 비활성", "data": {"articles": []}}
            if feedparser is None:
                return {"success": False, "message": "수집 비활성(feedparser 미설치). 수집은 GitHub Actions에서 실행."}
            collected_articles = []
            feeds_to_process = self.rss_feeds.items() if not category else [(category, self.rss_feeds.get(category, []))]
            self.read_errors = 0

            for category_name, feed_urls in feeds_to_process:
                for feed_url in feed_urls:
                    if self.read_errors >= READ_ERROR_BREAKER:
                        print(f"[collect] 읽기 오류 {self.read_errors}회 → 이번 수집 중단(쿼터 보호)")
                        break
                    try:
                        # 일부 언론사는 기본 UA 차단 + 무한대기 방지 위해 UA·타임아웃 지정
                        response = requests.get(
                            feed_url, timeout=15,
                            headers={"User-Agent": "Mozilla/5.0 (compatible; BriefingKoreaBot/1.0)"})
                        response.encoding = 'utf-8'
                        feed = feedparser.parse(response.text)
                        if feed.bozo:
                            print(f"Error parsing feed {feed_url}: {feed.bozo_exception}")
                            continue

                        for entry in feed.entries[:10]:
                            if self.read_errors >= READ_ERROR_BREAKER:
                                break
                            title = self._clean_text(entry.get('title', ''))
                            source_url = entry.get("link") or ""
                            parts = urlsplit(source_url)
                            if not title or parts.scheme not in ("https", "http") or not parts.hostname:
                                continue
                            article_id = self._generate_article_id(title, source_url)
                            if await self._doc_exists("articles", article_id):
                                continue
                            now = datetime.utcnow()
                            article_data = {
                                "id": article_id, "title": title,
                                "source": press_source(feed.feed.get("title") or parts.hostname, source_url),
                                "source_url": source_url, "category": category_name,
                                # 기존 정렬·수집 중단 감지는 수집 시각 기준.
                                "published_at": now.strftime("%Y-%m-%d %H:%M:%S"),
                                "created_at": now, "updated_at": now, "view_count": 0, "bookmark_count": 0,
                            }
                            db.collection("articles").document(article_id).set(article_data)
                            collected_articles.append(article_data)

                        await asyncio.sleep(self.request_delay)

                    except Exception as e:
                        print(f"RSS 피드 처리 오류 ({feed_url}): {e}")
                        continue

            return {
                "success": True,
                "message": "수집 완료",
                "data": {"articles": collected_articles[:5], "count": len(collected_articles),
                         "presidents": [], "parliamentary_activities": [], "statements": []},
            }

        except Exception as e:
            return {"success": False, "message": f"뉴스 수집 중 오류가 발생했습니다: {str(e)}"}
    
    read_errors = 0   # 이번 수집에서 난 읽기 오류 수(인스턴스 속성으로 덮어씀)

    async def _doc_exists(self, collection_name: str, doc_id: str) -> bool:
        """지정 컬렉션에 문서 존재 여부. 읽기 실패(쿼터 429 등)면 '있음'으로 본다(fail-closed):
        모르는 기사를 신규로 오인해 재쓰기를 반복하는 폭주를 막는다."""
        try:
            return db.collection(collection_name).document(doc_id).get().exists
        except Exception as e:
            self.read_errors = self.read_errors + 1
            print(f"[dedupe] read failed ({collection_name}/{doc_id}): {e!r} → skip")
            return True

    async def get_articles(self, 
                          category: Optional[str] = None, 
                          limit: int = 20, 
                          offset: int = 0) -> Dict[str, Any]:
        """기사 목록 조회. 앞쪽 페이지는 공유 후보 풀에서 잘라 준다(offset 건너뛴 문서도 읽기로 과금됨)."""
        try:
            if offset + limit <= RECENT_POOL:
                pool = recent_articles()
                rows = [a for a in pool if not category or a.get("category") == category]
                # 카테고리로 걸러 모자라면(풀이 꽉 찬 경우) 아래 정식 쿼리로 넘어간다
                if len(rows) >= offset + limit or len(pool) < RECENT_POOL:
                    page = rows[offset:offset + limit]
                    return {"success": True, "message": "뉴스 목록 조회 성공",
                            "data": {"articles": page, "count": len(page)}}
            articles_ref = db.collection("articles")

            # 카테고리 필터
            if category:
                query = articles_ref.where("category", "==", category)
            else:
                print("카테고리 필터 없음")
                query = articles_ref

            # 정렬 및 페이징
            query = query.order_by("published_at", direction=firestore.Query.DESCENDING)
            query = query.limit(limit).offset(offset)

            docs = query.stream()
            articles = [article_public(doc.to_dict()) for doc in docs]

            return {
                "success": True,
                "message": "뉴스 목록 조회 성공",
                "data": {"articles": articles, "count": len(articles)}
            }

        except Exception as e:
            return {"success": False, "message": f"기사 조회 중 오류가 발생했습니다: {str(e)}"}

    async def ai_search(self, query: str, include_briefing: bool = False,
                        limit: int = 20, candidate_pool: int = 300) -> Dict[str, Any]:
        """질의만 구조화하고 보도 제목은 로컬에서 검색한다."""
        import time as _time
        from datetime import datetime, timezone
        t0 = _time.monotonic()
        try:
            # 1) 후보 기사 로드(최근순). Firestore stream은 동기 I/O라 스레드로 오프로드.
            candidates = (await asyncio.to_thread(recent_articles))[:candidate_pool]

            # 2) Gemini 질의 구조화(실패 시 폴백)
            parsed, reason = await parse_query(query)
            ai_used = parsed is not None

            # 3) 랭킹
            ranked = rank_articles(candidates, parsed, query, limit=limit,
                                   now=datetime.now(timezone.utc))

            # 구 클라이언트 요청도 기사 데이터를 생성 모델에 넘기지 않는다.
            briefing = None
            brief_reason = "disabled" if include_briefing else None

            latency_ms = int((_time.monotonic() - t0) * 1000)
            return {
                "success": True,
                "message": "AI 검색 성공",
                "data": {
                    "query": query,
                    "mode": "ai_structured" if ai_used else "fallback_keyword",
                    "ai": {"used": ai_used, "cached": reason == "cache",
                           "fallback_reason": None if ai_used else reason,
                           "briefing_requested": include_briefing, "briefing_reason": brief_reason,
                           "latency_ms": latency_ms},
                    "parsed": parsed,
                    "items": ranked,
                    "count": len(ranked),
                    "briefing": briefing,
                },
            }
        except Exception as e:
            print(f"[ai_search] error: {e!r}")  # 상세는 로그로만
            return {"success": False, "message": "AI 검색 중 오류가 발생했습니다."}

    async def personalized_feed(self, user_id: str, interests, limit: int = 30,
                                candidate_pool: int = 300) -> Dict[str, Any]:
        """개인 맞춤 'For You' 피드. 순수 랭킹(Gemini 미사용) + 다양성 강제 + 추천 사유.
        관심사·북마크가 모두 없으면 '시작 추천'(최신+다양성) 모드로 정직하게 처리."""
        from datetime import datetime, timezone
        try:
            def _load_recent():
                return recent_articles()[:candidate_pool]

            def _load_bookmark_articles():
                if not user_id:
                    return []
                try:
                    # order_by 없이 단일 필터(복합 인덱스 회피). 키워드 추출엔 순서 불필요.
                    bms = (db.collection("bookmarks")
                           .where("user_id", "==", user_id).limit(30).stream())
                    ids = [bm.to_dict().get("article_id") for bm in bms]
                    refs = [db.collection("articles").document(a) for a in ids if a]
                    if not refs:
                        return []
                    # 배치 조회(개별 get N회 → 1회 get_all)
                    return [{"keywords": re.findall(r"[가-힣A-Za-z0-9]{2,}", d.to_dict().get("title") or "")}
                            for d in db.get_all(refs) if d.exists]
                except Exception as be:  # 북마크 조회 실패해도 관심사만으로 개인화 지속
                    print(f"[personalized_feed] bookmark load skipped: {be!r}")
                    return []

            candidates = await asyncio.to_thread(_load_recent)
            bookmark_articles = await asyncio.to_thread(_load_bookmark_articles)

            parsed, explicit, implicit = build_profile(interests, bookmark_articles)
            has_profile = bool(parsed["keywords"])

            ranked = []
            if has_profile:
                ranked = rank_articles(candidates, parsed, query="", limit=candidate_pool,
                                       now=datetime.now(timezone.utc))
                ranked = diversify(ranked, limit=limit)
                for it in ranked:
                    it["reason"] = pick_reason(it, explicit, implicit)

            if ranked:
                mode = "personalized"
            else:
                # 콜드스타트 또는 관심사 매칭 0건 → '맞춤' 아닌 '시작 추천'으로 정직하게(codex)
                mode = "no_match" if has_profile else "starter"
                ranked = diversify(list(candidates), limit=limit)
                for it in ranked:
                    it["reason"] = "지금 주목받는 정치뉴스"

            return {
                "success": True,
                "message": "맞춤 피드 조회 성공",
                "data": {
                    "mode": mode,
                    "profile": {"explicit": explicit, "implicit": implicit},
                    "items": ranked,
                    "count": len(ranked),
                },
            }
        except Exception as e:
            print(f"[personalized_feed] error: {e!r}")
            return {"success": False, "message": "맞춤 피드 조회 중 오류가 발생했습니다."}

    async def search_articles(self,
                             query: str,
                             category: Optional[str] = None,
                             limit: int = 20) -> Dict[str, Any]:
        """기사 검색: 최근 RECENT_POOL건 범위의 제목 부분일치.
        (예전엔 컬렉션 전체를 stream — 검색 1회가 전 문서 읽기라 무료 쿼터를 소진시켰다)"""
        try:
            matched_articles = []
            for article in recent_articles():
                if category and article.get("category") != category:
                    continue
                if query.lower() in (article.get("title") or "").lower():
                    matched_articles.append(article)

                if len(matched_articles) >= limit:
                    break

            return {
                "success": True,
                "message": "기사 검색 성공",
                "data": {"articles": matched_articles, "query": query, "count": len(matched_articles)}
            }

        except Exception as e:
            return {"success": False, "message": f"기사 검색 중 오류가 발생했습니다: {str(e)}"}

    async def get_article_by_id(self, article_id: str) -> Dict[str, Any]:
        """특정 기사 조회"""
        try:
            doc_ref = db.collection("articles").document(article_id)
            doc = doc_ref.get()

            if doc.exists:
                article = article_public(doc.to_dict())

                doc_ref.update({"view_count": firestore.Increment(1)})

                return {"success": True, "data": {"article": article}}
            else:
                return {"success": False, "message": "기사를 찾을 수 없습니다."}

        except Exception as e:
            return {"success": False, "message": f"기사 조회 중 오류가 발생했습니다: {str(e)}"}

    async def get_digest(self, interests, limit: int = 30) -> Dict[str, Any]:
        """관심 키워드로 최근 기사 필터."""
        try:
            if not interests:
                return {"success": True, "message": "관심사가 없습니다.", "data": {"articles": [], "count": 0}}
            matched = []
            for a in recent_articles()[:100]:
                if matches_interests(a, interests):
                    matched.append(a)
                if len(matched) >= limit:
                    break
            return {"success": True, "message": "맞춤 조회 성공", "data": {"articles": matched, "count": len(matched)}}
        except Exception as e:
            return {"success": False, "message": f"맞춤 조회 오류: {str(e)}"}


# 뉴스 서비스 인스턴스 생성
news_service = NewsService()
