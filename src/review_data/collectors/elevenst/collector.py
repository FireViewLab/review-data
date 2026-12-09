"""
11번가 collector.

인증 키 없이 웹에서 공개적으로 접근 가능한 경로만 사용합니다.

- 검색  : apis.11st.co.kr 통합검색 JSON API (groupName == "list" 인 정식 노출 상품만)
- 상세  : 상품 페이지 HTML 안의 JSON-LD(application/ld+json) 파싱. 리뷰 수·평점은
          aggregateRating 에서 읽는다. JSON-LD 가 없는 T다이렉트 기기 상품은
          app.init({...}) 인자의 productFromOM 에서 읽는다.
- 리뷰  : 상품 리뷰 목록 HTML 조각(review-list)을 pageNo 로 순회하며 수집
"""

import json
import re
from datetime import datetime

from bs4 import BeautifulSoup

from review_data.core.base import BaseCollector
from review_data.core.exceptions import ParseError, ProductNotFoundError
from review_data.core.models import Product, Review
from review_data.core.raw_payload import from_html

SEARCH_API = "https://apis.11st.co.kr/search/api/tab/total"
PRODUCT_PAGE = "https://www.11st.co.kr/products/{pid}"
REVIEW_LIST = "https://www.11st.co.kr/products/{pid}/review-list"

REVIEW_PAGE_SIZE = 20

# 리뷰 조각은 XHR 로만 정상 응답하므로 브라우저 요청처럼 헤더를 맞춰준다.
_XHR_HEADERS = {"X-Requested-With": "XMLHttpRequest"}

_RATING_RE = re.compile(r"평점 별\s*\d+\s*점\s*중\s*(\d+(?:\.\d+)?)")
_DATE_RE = re.compile(r"(20\d{2})\.(\d{2})\.(\d{2})")
_BG_URL_RE = re.compile(r"url\(['\"]?(https?://[^'\")]+)")
# 판매 중지 상품은 200 응답에 안내 alert 와 history.back() 만 담는다.
_BACK_ALERT_RE = re.compile(r"alert\(\s*['\"]([^'\"]{1,100})['\"]\s*\)\s*;?\s*history\.back\(")
_LOGIN_HOST = "login.11st.co.kr"
# T다이렉트 기기(휴대폰·스마트워치) 상품 페이지는 JSON-LD 없이 상품 정보를 이 호출 인자로 넘긴다.
_APP_INIT_RE = re.compile(r"\bapp\.init\(\s*")


def _raw_payload(element, content: str) -> dict | None:
    """11번가는 HTML이라 원본 객체가 없다. 작성자·본문 영역을 뺀 data 속성과 배지 문구를 남긴다.

    본문이 짧은 태그로 나뉘어 있으면 조각마다 배지 길이 안에 들어 배지로 저장되므로 본문 영역도
    뺀다(G마켓·옥션과 같다).
    """
    return from_html(element, content, skip=".c_product_reviewer, .cont_review_hide")


def _to_int(text: str | None) -> int | None:
    """'2,402' 같은 표기를 정수로. 숫자가 없으면 None."""
    if not text:
        return None
    digits = re.sub(r"[^\d]", "", text)
    return int(digits) if digits else None


def _aggregate_rating(data: dict) -> tuple[int | None, float | None]:
    """JSON-LD aggregateRating 에서 (리뷰 수, 평점)을 읽는다.

    리뷰가 없는 상품도 reviewCount 0, ratingValue 0.0 으로 온다. 0점은 평점이 아니라
    평가가 없다는 뜻이므로 평점은 비운다.
    """
    aggregate = data.get("aggregateRating")
    if not isinstance(aggregate, dict):
        return None, None

    count = aggregate.get("reviewCount")
    if isinstance(count, bool):
        count = None
    elif isinstance(count, str):
        count = _to_int(count)
    elif not isinstance(count, int):
        count = None

    value = aggregate.get("ratingValue")
    try:
        rating = float(value) if value is not None and not isinstance(value, bool) else None
    except (TypeError, ValueError):
        rating = None
    if not rating or count == 0:
        rating = None

    return count, rating


def _om_product_data(html: str) -> dict:
    """app.init({...}) 인자의 productFromOM 객체. 없거나 읽을 수 없으면 빈 dict."""
    match = _APP_INIT_RE.search(html)
    if not match:
        return {}
    try:
        data, _ = json.JSONDecoder().raw_decode(html, match.end())
    except json.JSONDecodeError:
        return {}
    om = data.get("productFromOM") if isinstance(data, dict) else None
    return om if isinstance(om, dict) else {}


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _om_price(om: dict) -> int | None:
    price = _dict(om.get("productPrice"))
    for key in ("finalDiscountPrice", "sellPrice"):
        value = price.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
    return None


def _om_thumbnail(om: dict) -> str | None:
    images = _dict(om.get("productImage")).get("images")
    if not isinstance(images, list) or not images:
        return None
    first = _dict(images[0])
    for key in ("imageSize410Url", "imageSize64Url", "imageSize48Url"):
        url = first.get(key)
        if isinstance(url, str) and url:
            return url
    return None


class ElevenstCollector(BaseCollector):
    platform = "elevenst"
    label = "11번가"

    async def search_products(self, keyword: str, limit: int = 20) -> list[Product]:
        if not keyword or limit <= 0:
            return []

        response = await self.client.get(SEARCH_API, params={"kwd": keyword})
        response.raise_for_status()
        payload = response.json()

        products: list[Product] = []
        seen: set[str] = set()
        for module in payload.get("data", []):
            # groupName == "list" 만 정식 검색 노출 상품. 나머지는 광고/추천 영역.
            if module.get("groupName") != "list":
                continue
            for item in module.get("items", []):
                product = self._parse_search_item(item)
                if product is None or product.product_id in seen:
                    continue
                seen.add(product.product_id)
                products.append(product)
                if len(products) >= limit:
                    return products

        return products

    def _parse_search_item(self, item: dict) -> Product | None:
        pid = item.get("id")
        name = item.get("title")
        if not pid or not name:
            return None

        # linkUrl 은 광고 추적 주소인 경우가 있어 상품 페이지 표준 URL 로 통일한다.
        rating = item.get("satisfactionScore")

        return Product(
            platform=self.platform,
            product_id=str(pid),
            name=name,
            url=PRODUCT_PAGE.format(pid=pid),
            brand=item.get("brandEngNm") or None,
            seller=item.get("sellerNickName") or None,
            price=item.get("finalPrc"),
            thumbnail_url=item.get("imageUrl") or None,
            review_count=_to_int(item.get("reviewCountText")),
            rating=float(rating) if rating else None,
        )

    async def get_product(self, product_id: str) -> Product:
        response = await self.client.get(PRODUCT_PAGE.format(pid=product_id))
        response.raise_for_status()

        data = self._extract_ld_json(response.text)
        # 11번가는 없는 상품에도 200 을 준다. JSON-LD 가 없으면 상품이 없거나 페이지
        # 구조가 바뀐 것이므로, 이름 없는 상품을 만들어 성공으로 넘기면 안 된다.
        name = data.get("name")
        if not name:
            product = self._om_product(product_id, response.text)
            if product is not None:
                return product
            self._raise_if_unavailable(product_id, response)
            raise ParseError(
                f"[{self.platform}] 상품 정보를 찾지 못했습니다 (product_id={product_id}). "
                "없는 상품이거나 페이지 구조가 바뀌었습니다."
            )

        offers = data.get("offers") or {}
        brand = data.get("brand") or {}
        # 상세에서 비워 두면 재수집 때마다 검색에서 채운 리뷰 수·평점이 지워진다.
        review_count, rating = _aggregate_rating(data)

        return Product(
            platform=self.platform,
            product_id=product_id,
            name=name,
            url=PRODUCT_PAGE.format(pid=product_id),
            brand=brand.get("name") or None,
            price=offers.get("price"),
            thumbnail_url=data.get("image") or None,
            category=data.get("category") or None,
            review_count=review_count,
            rating=rating,
        )

    def _om_product(self, product_id: str, html: str) -> Product | None:
        """T다이렉트 기기 상품 페이지에서 상품 정보를 읽는다. 상품명이 없으면 None."""
        om = _om_product_data(html)
        name = om.get("productName")
        if not isinstance(name, str) or not name.strip():
            return None

        title = _dict(om.get("titleArea"))
        # 화면 제목 영역 값이라 문자열로 온다. JSON-LD 와 같은 규칙(0점은 평점 없음)으로 읽는다.
        review_count, rating = _aggregate_rating(
            {
                "aggregateRating": {
                    "reviewCount": title.get("reviewCnt"),
                    "ratingValue": title.get("reviewSatisfy"),
                }
            }
        )

        return Product(
            platform=self.platform,
            product_id=product_id,
            name=name.strip(),
            url=PRODUCT_PAGE.format(pid=product_id),
            price=_om_price(om),
            thumbnail_url=_om_thumbnail(om),
            review_count=review_count,
            rating=rating,
        )

    def _raise_if_unavailable(self, product_id: str, response) -> None:
        """판매 중지·성인 인증 상품은 상품 없음으로 알린다.

        형식 변경(ParseError)으로 두면 짧은 간격으로 다시 시도하고, 차단으로 두면 플랫폼
        전체 수집이 멈춘다. 공개 접근으로 볼 수 없는 상품이라 상품 없음이 맞다.
        """
        url = response.url
        if url.host == _LOGIN_HOST and url.params.get("adultLoginRequired") == "Y":
            raise ProductNotFoundError(
                f"[{self.platform}] 성인 인증이 필요한 상품입니다 (product_id={product_id})."
            )
        match = _BACK_ALERT_RE.search(response.text)
        if match:
            raise ProductNotFoundError(
                f"[{self.platform}] 상품 페이지가 열리지 않습니다 (product_id={product_id}): "
                f"{match.group(1)}"
            )

    def _extract_ld_json(self, html: str) -> dict:
        soup = BeautifulSoup(html, "lxml")
        for tag in soup.find_all("script", type="application/ld+json"):
            try:
                data = json.loads(tag.string or "")
            except (json.JSONDecodeError, TypeError):
                continue
            if isinstance(data, dict) and data.get("@type") == "Product":
                return data
        return {}

    async def get_reviews(self, product_id: str, limit: int = 50) -> list[Review]:
        if limit <= 0:
            return []

        reviews: list[Review] = []
        # 본문이 없어 건너뛴 리뷰도 포함해 이미 본 리뷰 번호.
        seen: set[str] = set()
        page = 1
        referer = PRODUCT_PAGE.format(pid=product_id)
        # 빈 페이지로 끝을 확인하고 상한 안에서 멈춘 경우에만 True 로 바꾼다.
        self.reviews_complete = False

        while len(reviews) < limit:
            response = await self.client.get(
                REVIEW_LIST.format(pid=product_id),
                params={"pageSize": REVIEW_PAGE_SIZE, "pageNo": page},
                headers={**_XHR_HEADERS, "Referer": referer},
            )
            response.raise_for_status()

            elements = BeautifulSoup(response.text, "lxml").select("li.review_list_element")
            if not elements:
                self.reviews_complete = True
                break

            new_on_page = 0
            for element in elements:
                review_id = element.get("data-contmapno")
                if not review_id or review_id in seen:
                    continue
                seen.add(review_id)
                new_on_page += 1
                review = self._parse_review(product_id, element)
                if review is None:
                    continue
                reviews.append(review)
                if len(reviews) >= limit:
                    break

            # 앞 페이지를 반복해서 돌려주면 끝인지 알 수 없어 도중 멈춤으로 남긴다.
            # 본문 없는 리뷰만 있는 페이지는 새 리뷰 번호가 있으므로 다음 페이지로 간다.
            if new_on_page == 0:
                break

            page += 1
            await self.polite_wait()

        return reviews

    def _parse_review(self, product_id: str, element) -> Review | None:
        review_id = element.get("data-contmapno")
        if not review_id:
            return None

        content_el = element.select_one(".cont_review_hide")
        content = content_el.get_text(" ", strip=True) if content_el else ""
        # 내용 없이 별점만 남긴 리뷰는 표준 모델이 받지 않는다. 한 건 때문에 상품의 리뷰
        # 수집 전체가 실패하지 않도록 건너뛴다.
        if not content:
            return None

        author_el = element.select_one(".c_product_reviewer")
        author = author_el.get_text(strip=True) if author_el else None

        block_text = element.get_text(" ", strip=True)

        rating_match = _RATING_RE.search(block_text)
        rating = float(rating_match.group(1)) if rating_match else None

        date_el = element.select_one(".date")
        written_at = self._parse_date(date_el.get_text(strip=True) if date_el else "")

        option_el = element.select_one(".c_product_review_cont .option")
        option = None
        if option_el:
            option = option_el.get_text(" ", strip=True).replace("선택 옵션", "").strip() or None

        images = [
            match.group(1)
            for tag in element.select(".c_product_review_thumbnail2 [style*=background-image]")
            if (match := _BG_URL_RE.search(tag.get("style", "")))
        ]

        kkuk_el = element.select_one("[class*=kkuk]")
        helpful = _to_int(kkuk_el.get_text(strip=True)) if kkuk_el else None

        return Review(
            platform=self.platform,
            product_id=product_id,
            review_id=str(review_id),
            content=content,
            rating=rating,
            author=author,
            written_at=written_at,
            option=option,
            images=images,
            helpful_count=helpful,
            raw_payload=_raw_payload(element, content),
        )

    def _parse_date(self, text: str) -> datetime | None:
        match = _DATE_RE.search(text)
        if not match:
            return None
        year, month, day = (int(g) for g in match.groups())
        return datetime(year, month, day)
