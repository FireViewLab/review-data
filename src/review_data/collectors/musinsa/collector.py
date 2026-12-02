"""
무신사(musinsa.com) collector.

검색/상세 페이지는 Next.js SSR 로 렌더링되며, 응답 HTML 의 `__NEXT_DATA__`
스크립트 안에 react-query 의 dehydratedState 로 상품 데이터가 그대로 내려옵니다.
Cloudflare 챌린지가 없어 httpx 로 바로 받을 수 있어 BaseCollector 만으로 충분합니다.

리뷰는 상세 페이지가 호출하는 공개 API(goods.musinsa.com)를 그대로 사용합니다.
"""

import json
import re
from datetime import datetime
from typing import Any

from review_data.core.base import BaseCollector
from review_data.core.exceptions import ParseError, ProductNotFoundError
from review_data.core.models import Product, Review
from review_data.core.product_description import parse_description
from review_data.core.raw_payload import sanitize

IMAGE_BASE = "https://image.msscdn.net"
SEARCH_URL = "https://www.musinsa.com/search/goods"
PRODUCT_URL = "https://www.musinsa.com/products/{product_id}"
# 리뷰 API 는 pageSize 가 20 을 넘으면 400 을 준다 (2026-10 확인).
REVIEW_PAGE_SIZE_MAX = 20
REVIEW_API = "https://goods.musinsa.com/api2/review/v1/view/list"

_NEXT_DATA_RE = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)


def _extract_next_data(html: str) -> dict[str, Any]:
    match = _NEXT_DATA_RE.search(html)
    if match is None:
        raise ParseError("musinsa: __NEXT_DATA__ 를 찾을 수 없습니다. (페이지 구조 변경 가능성)")
    try:
        data = json.loads(match.group(1))
    except ValueError as exc:
        raise ParseError("musinsa: __NEXT_DATA__ JSON 형식이 올바르지 않습니다.") from exc
    return _object(data, "__NEXT_DATA__")


def _object(value: Any, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ParseError(f"musinsa: {field} 데이터가 없거나 형식이 올바르지 않습니다.")
    return value


def _find_query_data(queries: list[dict[str, Any]], predicate) -> Any | None:
    for query in queries:
        if not isinstance(query, dict):
            continue
        key = query.get("queryKey")
        if isinstance(key, list) and predicate(key):
            return _object(query.get("state") or {}, "query state").get("data")
    return None


def _is_goods_list_query(key: list[Any]) -> bool:
    return len(key) > 2 and key[0] == "search" and key[1] == "goods" and isinstance(key[2], dict)


def _image_url(path: str | None) -> str | None:
    if not path:
        return None
    return path if path.startswith("http") else f"{IMAGE_BASE}{path}"


def _parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _parse_search_items(items: list[dict[str, Any]], limit: int) -> list[Product]:
    """검색 결과 항목을 상품으로 바꾼다.

    목록에는 상품 사이에 배너 같은 항목이 섞여 온다. 그런 항목에는 상품 이름과 링크가
    없으므로 건너뛴다. 하나 때문에 검색 전체가 실패하면 안 된다.
    """
    products: list[Product] = []
    for item in items:
        if not item.get("goodsName") or not item.get("goodsLinkUrl"):
            continue
        review_score = item.get("reviewScore")
        products.append(
            Product(
                platform="musinsa",
                product_id=str(item["goodsNo"]),
                name=item["goodsName"],
                url=item["goodsLinkUrl"],
                brand=item.get("brandName") or item.get("brand"),
                price=item.get("finalPrice") or item.get("price"),
                thumbnail_url=item.get("thumbnail"),
                review_count=item.get("reviewCount"),
                rating=round(review_score / 20, 1) if review_score is not None else None,
            )
        )
        if len(products) >= limit:
            break
    return products


def _parse_review(item: dict[str, Any], product_id: str) -> Review | None:
    """리뷰 한 건을 표준 모델로 바꾼다. 내용이 없는 리뷰(별점만)는 저장할 수 없어 버린다."""
    content = (item.get("content") or "").strip()
    if not content:
        return None
    grade = item.get("grade")
    profile = item.get("userProfileInfo") or {}
    return Review(
        platform="musinsa",
        product_id=product_id,
        review_id=str(item["no"]),
        content=content,
        rating=float(grade) if grade is not None else None,
        author=profile.get("userNickName"),
        written_at=_parse_datetime(item.get("createDate")),
        option=item.get("goodsOption"),
        images=[
            # images 키는 있는데 값이 null 로 올 때가 있다.
            url
            for img in item.get("images") or []
            if (url := _image_url(img.get("imageUrl")))
        ],
        helpful_count=item.get("likeCount"),
        raw_payload=sanitize(item, content),
    )


class MusinsaCollector(BaseCollector):
    platform = "musinsa"
    label = "무신사"

    async def search_products(self, keyword: str, limit: int = 20) -> list[Product]:
        response = await self.client.get(SEARCH_URL, params={"keyword": keyword, "gf": "A"})
        response.raise_for_status()

        next_data = _extract_next_data(response.text)
        queries = next_data["props"]["pageProps"]["dehydratedState"]["queries"]
        goods_data = _find_query_data(queries, _is_goods_list_query)

        items: list[dict[str, Any]] = []
        if goods_data:
            for page in goods_data.get("pages", []):
                items.extend(page.get("items", []))

        return _parse_search_items(items, limit)

    async def get_product(self, product_id: str) -> Product:
        url = PRODUCT_URL.format(product_id=product_id)
        response = await self.client.get(url)
        response.raise_for_status()

        next_data = _extract_next_data(response.text)
        props = _object(_object(next_data.get("props"), "props").get("pageProps"), "pageProps")
        meta = _object(props.get("meta") or {}, "상품 meta")
        status = _object(meta.get("meta") or {}, "상품 meta 상태")
        if (
            props.get("hasDetail") is False
            and meta.get("data") is None
            and status.get("result") == "FAIL"
            and status.get("errorCode") == "DISPLAY_000_0006"
        ):
            raise ProductNotFoundError(
                f"musinsa: {product_id} 유효하지 않은 상품입니다 (DISPLAY_000_0006)."
            )

        state = _object(props.get("dehydratedState") or {}, "dehydratedState")
        queries = state.get("queries")
        if queries is None:
            queries = []
        if not isinstance(queries, list):
            raise ParseError("musinsa: queries 형식이 올바르지 않습니다.")
        detail = _find_query_data(
            queries,
            lambda key: len(key) >= 2 and key[0] == "Detail" and str(key[1]) == product_id,
        )
        if detail is None:
            # 쿼리가 없는 페이지도 meta에 실제 상품 데이터가 있으면 읽는다.
            detail = meta

        goods = _object(_object(detail, "상품 응답").get("data"), "상품 정보")
        if not isinstance(goods.get("goodsNm"), str) or not goods["goodsNm"].strip():
            raise ParseError(f"musinsa: {product_id} 상품명을 찾을 수 없습니다.")
        price_info = _object(goods.get("goodsPrice") or {}, "상품 가격")
        review_info = _object(goods.get("goodsReview") or {}, "상품 평점")
        brand_info = _object(goods.get("brandInfo") or {}, "상품 브랜드")
        description_text, description_images = parse_description(goods.get("goodsContents"), url)

        return Product(
            platform=self.platform,
            product_id=product_id,
            name=goods.get("goodsNm", ""),
            url=url,
            brand=brand_info.get("brandName") or goods.get("brand"),
            price=price_info.get("salePrice"),
            thumbnail_url=_image_url(goods.get("thumbnailImageUrl")),
            description_text=description_text,
            description_images=description_images,
            category=goods.get("baseCategoryFullPath"),
            review_count=review_info.get("totalCount"),
            rating=review_info.get("satisfactionScore"),
        )

    async def get_reviews(self, product_id: str, limit: int = 50) -> list[Review]:
        reviews: list[Review] = []
        page_size = max(min(limit, REVIEW_PAGE_SIZE_MAX), 1)
        page = 0
        # 끝 페이지를 확인한 경우에만 True 로 바꾼다. 상한에 걸리거나 빈 페이지로 멈추면 False.
        self.reviews_complete = False

        while len(reviews) < limit:
            response = await self.client.get(
                REVIEW_API,
                params={
                    "page": page,
                    "pageSize": page_size,
                    "goodsNo": product_id,
                    "sort": "up_cnt_desc",
                    "selectedSimilarNo": product_id,
                    "myFilter": "false",
                    "hasPhoto": "false",
                    "isExperience": "false",
                },
            )
            response.raise_for_status()
            payload = response.json()["data"]
            batch = payload.get("list", [])
            total_pages = (payload.get("page") or {}).get("totalPages")
            if not batch:
                # 첫 페이지가 비었고 전체 페이지도 0이면 리뷰가 없는 상품이다. 그 밖의 빈
                # 페이지는 도중에 끊긴 것일 수 있다.
                self.reviews_complete = page == 0 and total_pages == 0
                break

            for item in batch:
                review = _parse_review(item, product_id)
                if review is not None:
                    reviews.append(review)

            page += 1
            if total_pages is None or page >= total_pages:
                # 전체 페이지 수를 모르면 끝까지 받았는지 알 수 없다.
                self.reviews_complete = total_pages is not None and len(reviews) <= limit
                break
            await self.polite_wait()

        return reviews[:limit]
