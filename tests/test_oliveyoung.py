"""올리브영 collector 단위 테스트 (네트워크 없이 파싱/변환 로직만 검증)."""

import json
from datetime import datetime

import httpx
import pytest

from review_data.collectors.oliveyoung.collector import (
    OliveyoungCollector,
    _parse_date,
)
from review_data.core.exceptions import ParseError

SEARCH_ITEM = {
    "goodsNumber": "A000000223414",
    "goodsName": "메디힐 에센셜 마스크팩",
    "priceToPay": 10000,
    "minimumPriceToPay": 10000,
    "onlineBrandName": "메디힐",
    "imagePath": "10/0000/0022/A000000223414117ko.jpg?l=ko",
    "middleCategoryName": "마스크팩",
    "goodsAssessmentTotalCount": 465003,
    "goodsEvaluationScoreValue": 4.9,
}

REVIEW_ITEM = {
    "reviewId": 63039348,
    "content": "진정 효과가 좋아요",
    "reviewScore": 5,
    "createdDateTime": "2026.07.20",
    "recommendCount": 23,
    "profileDto": {"memberNickname": "몽캔디"},
    "goodsDto": {"optionName": "마데카소사이드 흔적리페어 1매"},
    "photoReviewList": [
        {"imageSequence": 1, "imagePath": "2026/07/20/aaa.png"},
        {"imageSequence": 2, "imagePath": "2026/07/20/bbb.png"},
    ],
}


def _collector() -> OliveyoungCollector:
    return OliveyoungCollector()


def test_parse_date():
    assert _parse_date("2026.07.20") == datetime(2026, 7, 20)
    assert _parse_date("") is None
    assert _parse_date(None) is None


def test_parse_search_item():
    product = _collector()._parse_search_item(SEARCH_ITEM)
    assert product.product_id == "A000000223414"
    assert product.name == "메디힐 에센셜 마스크팩"
    assert product.price == 10000
    assert product.brand == "메디힐"
    assert product.category == "마스크팩"
    assert product.review_count == 465003
    assert product.rating == 4.9
    assert (
        product.url
        == "https://www.oliveyoung.co.kr/store/goods/getGoodsDetail.do?goodsNo=A000000223414"
    )
    assert product.thumbnail_url.endswith("10/0000/0022/A000000223414117ko.jpg?l=ko")


def test_parse_search_item_skips_incomplete():
    assert _collector()._parse_search_item({"goodsName": "이름만"}) is None
    assert _collector()._parse_search_item({"goodsNumber": "A1"}) is None


def test_parse_review_extracts_all_fields():
    review = _collector()._parse_review("A000000223414", REVIEW_ITEM)
    assert review.review_id == "63039348"
    assert review.content == "진정 효과가 좋아요"
    assert review.rating == 5.0
    assert review.author == "몽캔디"
    assert review.written_at == datetime(2026, 7, 20)
    assert review.option == "마데카소사이드 흔적리페어 1매"
    assert review.helpful_count == 23
    assert review.images == [
        "https://image.oliveyoung.co.kr/uploads/images/gdasEditor/2026/07/20/aaa.png",
        "https://image.oliveyoung.co.kr/uploads/images/gdasEditor/2026/07/20/bbb.png",
    ]


def test_parse_review_without_photos():
    item = {**REVIEW_ITEM, "photoReviewList": None}
    review = _collector()._parse_review("A1", item)
    assert review.images == []


async def test_search_empty_keyword_returns_empty():
    assert await _collector().search_products("", limit=10) == []


@pytest.mark.parametrize("content", [None, "", "   "])
def test_parse_review_without_content_is_skipped(content):
    # 별점만 남긴 리뷰 하나 때문에 상품의 리뷰 수집 전체가 실패하면 안 된다.
    assert _collector()._parse_review("A1", {**REVIEW_ITEM, "content": content}) is None


async def test_reviews_limit_zero_returns_empty():
    assert await _collector().get_reviews("A1", limit=0) == []


async def _noop() -> None:
    return None


async def _collect_with_pages(pages: list[dict], limit: int = 50) -> OliveyoungCollector:
    """커서 순서대로 pages 를 돌려주는 가짜 리뷰 API 로 수집한다."""
    calls = iter(pages)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": next(calls)})

    collector = _collector()
    collector._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    collector.polite_wait = _noop
    try:
        await collector.get_reviews("A1", limit=limit)
    finally:
        await collector._client.aclose()
    return collector


def _page(start: int, size: int, has_next: bool | None) -> dict:
    items = [{**REVIEW_ITEM, "reviewId": start + i} for i in range(size)]
    page = {"goodsReviewList": items, "nextCursorId": start + size, "nextCursorScore": 1.0}
    if has_next is not None:
        page["hasNext"] = has_next
    return page


async def test_reviews_complete_when_no_next_page():
    collector = await _collect_with_pages([_page(0, 10, True), _page(10, 3, False)])
    assert collector.reviews_complete is True


async def test_reviews_complete_for_product_without_reviews():
    collector = await _collect_with_pages([{"goodsReviewList": [], "hasNext": False}])
    assert collector.reviews_complete is True


@pytest.mark.parametrize(
    "pages,limit",
    [
        # 다음 페이지가 있다고 했는데 빈 페이지가 왔다.
        ([_page(0, 10, True), {"goodsReviewList": [], "hasNext": False}], 50),
        # 상한에 걸려 멈췄다.
        ([_page(0, 10, True), _page(10, 10, True)], 15),
        # 마지막 페이지지만 상한 때문에 일부만 담았다.
        ([_page(0, 10, False)], 5),
        # 다음 페이지 여부를 알려주지 않았다.
        ([_page(0, 10, None)], 50),
        # 다음 페이지가 있다는데 커서가 없다.
        ([{**_page(0, 10, True), "nextCursorId": None}], 50),
    ],
)
async def test_reviews_incomplete_when_stopped_early(pages, limit):
    collector = await _collect_with_pages(pages, limit=limit)
    assert collector.reviews_complete is False


# --- 검색 흐름 ---------------------------------------------------------------


async def _search_with(handler, keyword: str = "마스크팩", limit: int = 20) -> list:
    collector = _collector()
    collector._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        return await collector.search_products(keyword, limit=limit)
    finally:
        await collector._client.aclose()


def _search_response(goods: list) -> dict:
    return {"data": {"oliveGoods": {"data": goods}}}


async def test_search_sends_query_and_parses_goods():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=_search_response([SEARCH_ITEM]))

    products = await _search_with(handler, keyword="마스크팩", limit=5)

    assert [p.product_id for p in products] == ["A000000223414"]
    sent = json.loads(requests[0].content)
    assert sent["query"] == "마스크팩"
    assert sent["from"] == 0
    # 한 번에 받는 최소 개수는 20이다.
    assert sent["size"] == 20
    assert requests[0].method == "POST"


async def test_search_requests_limit_when_larger_than_default():
    sizes: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sizes.append(json.loads(request.content)["size"])
        return httpx.Response(200, json=_search_response([]))

    assert await _search_with(handler, limit=50) == []
    assert sizes == [50]


async def test_search_skips_incomplete_items_and_stops_at_limit():
    goods = [
        {"goodsName": "번호 없음"},
        "문자열 항목",
        {**SEARCH_ITEM, "goodsNumber": "A1"},
        {**SEARCH_ITEM, "goodsNumber": "A2"},
        {**SEARCH_ITEM, "goodsNumber": "A3"},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_search_response(goods))

    products = await _search_with(handler, limit=2)
    assert [p.product_id for p in products] == ["A1", "A2"]


async def test_search_item_without_optional_fields():
    item = {
        "goodsNumber": "A1",
        "goodsName": "이름",
        "minimumPriceToPay": 5000,
        "displayCategoryName": "스킨케어",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_search_response([item]))

    [product] = await _search_with(handler)
    assert product.price == 5000
    assert product.category == "스킨케어"
    assert product.brand is None
    assert product.thumbnail_url is None
    assert product.rating is None


@pytest.mark.parametrize(
    "body",
    [
        b"<html>blocked</html>",
        b"[]",
        b'{"data": null}',
        b'{"data": {"oliveGoods": null}}',
        b'{"data": {"oliveGoods": {"data": {}}}}',
    ],
)
async def test_search_unexpected_response_is_parse_error(body):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body)

    with pytest.raises(ParseError):
        await _search_with(handler)


async def test_search_http_error_is_raised():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403)

    with pytest.raises(httpx.HTTPStatusError):
        await _search_with(handler)


# --- 상품 상세 ---------------------------------------------------------------

DETAIL_HTML = """<html><head>
<meta property="og:title" content="메디힐 에센셜 마스크팩 | 올리브영">
<meta property="og:image" content="https://image.oliveyoung.co.kr/a.jpg">
</head><body><script>
self.__next_f.push([1,"{\\"onlineBrandName\\":\\"메디힐\\",\\"finalPrice\\":10000,\\"middleCategoryName\\":\\"마스크팩\\"}"])
</script></body></html>"""


async def _product_with(handler, product_id: str = "A000000223414"):
    collector = _collector()
    collector._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        return await collector.get_product(product_id)
    finally:
        await collector._client.aclose()


async def test_get_product_reads_og_tags_and_embedded_json():
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, text=DETAIL_HTML)

    product = await _product_with(handler)

    assert requests[0].url.params["goodsNo"] == "A000000223414"
    assert product.name == "메디힐 에센셜 마스크팩"
    assert product.thumbnail_url == "https://image.oliveyoung.co.kr/a.jpg"
    assert product.brand == "메디힐"
    assert product.price == 10000
    assert product.category == "마스크팩"
    assert product.url.endswith("goodsNo=A000000223414")


async def test_get_product_reads_unescaped_json():
    html = (
        '<meta property="og:title" content="이름">'
        '<script>{"onlineBrandName":"브랜드","finalPrice":3000}</script>'
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=html)

    product = await _product_with(handler)
    assert product.name == "이름"
    assert product.brand == "브랜드"
    assert product.price == 3000
    assert product.category is None
    assert product.thumbnail_url is None


@pytest.mark.parametrize(
    "html",
    [
        "<html><body>점검 중</body></html>",
        '<meta property="og:title" content=" | 올리브영">',
    ],
)
async def test_get_product_without_name_is_parse_error(html):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=html)

    with pytest.raises(ParseError):
        await _product_with(handler)


async def test_get_product_http_error_is_raised():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403)

    with pytest.raises(httpx.HTTPStatusError):
        await _product_with(handler)


# --- 리뷰 응답 ---------------------------------------------------------------


def test_parse_date_without_date_pattern():
    assert _parse_date("어제") is None


async def test_reviews_follow_cursor_and_skip_duplicates():
    bodies: list[dict] = []
    pages = iter(
        [
            {**_page(0, 3, True), "nextCursorId": 3, "nextCursorScore": 0.5},
            {
                "goodsReviewList": [
                    {**REVIEW_ITEM, "reviewId": 2},
                    "문자열 항목",
                    {**REVIEW_ITEM, "reviewId": 3, "content": ""},
                    {**REVIEW_ITEM, "reviewId": 4},
                ],
                "hasNext": False,
            },
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"data": next(pages)})

    collector = _collector()
    collector._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    collector.polite_wait = _noop
    try:
        reviews = await collector.get_reviews("A1", limit=50)
    finally:
        await collector._client.aclose()

    assert [r.review_id for r in reviews] == ["0", "1", "2", "4"]
    assert collector.reviews_complete is True
    assert "cursorId" not in bodies[0]
    assert bodies[1]["cursorId"] == 3
    assert bodies[1]["cursorScore"] == 0.5


@pytest.mark.parametrize(
    "body",
    [
        b"<html>blocked</html>",
        b'"text"',
        b'{"data": []}',
        b'{"data": {"goodsReviewList": {"reviewId": 1}}}',
    ],
)
async def test_reviews_unexpected_response_is_parse_error(body):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body)

    collector = _collector()
    collector._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(ParseError):
            await collector.get_reviews("A1", limit=10)
    finally:
        await collector._client.aclose()
    assert collector.reviews_complete is False


async def test_reviews_http_error_is_raised():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403)

    collector = _collector()
    collector._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(httpx.HTTPStatusError):
            await collector.get_reviews("A1", limit=10)
    finally:
        await collector._client.aclose()
