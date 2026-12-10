"""오늘의집 상품 상세(__NEXT_DATA__) 읽기와 페이지 접근 오류."""

import pytest
from playwright.async_api import Error as PlaywrightError

from review_data.core.exceptions import ParseError
from tests.ohouse_helpers import FakePage, make_collector, next_data, product_query

PRODUCTION = {
    "id": 777,
    "name": "원목 수납장",
    "brandName": "리빙브랜드",
    "sellingPrice": "29900",
    "originalImageUrl": "https://image.ohou.se/777.jpg",
    "reviewCount": 1234,
    "reviewAvg": "4.8",
}


async def _get_product(page: FakePage, product_id: str = "777"):
    return await make_collector(page).get_product(product_id)


async def test_product_fields_are_read_from_next_data():
    categories = [{"title": "가구"}, {"title": " 수납장 "}, {"id": 3}, "잘못된 항목"]
    queries = [
        "잘못된 항목",
        {"state": None},
        {"state": {"data": {"other": {}}}},
        product_query(PRODUCTION, categories=categories),
    ]
    page = FakePage(next_data=next_data(queries))

    product = await _get_product(page)

    assert page.visited == ["https://store.ohou.se/goods/777"]
    assert product.product_id == "777"
    assert product.name == "원목 수납장"
    assert product.brand == "리빙브랜드"
    assert product.price == 29900
    assert product.thumbnail_url == "https://image.ohou.se/777.jpg"
    assert product.category == "가구 > 수납장"
    assert product.review_count == 1234
    assert product.rating == 4.8


async def test_product_optional_fields_left_empty_when_missing_or_malformed():
    production = {
        "id": "777",
        "name": "원목 수납장",
        "sellingPrice": "가격 문의",
        "reviewAvg": True,
    }
    page = FakePage(next_data=next_data([product_query(production, categories=[])]))

    product = await _get_product(page)

    assert product.brand is None
    assert product.price is None
    assert product.rating is None
    assert product.review_count is None
    assert product.category is None


async def test_product_resets_reviews_complete():
    page = FakePage(next_data=next_data([product_query(PRODUCTION)]))
    collector = make_collector(page)
    collector.reviews_complete = True

    await collector.get_product("777")

    assert collector.reviews_complete is False


@pytest.mark.parametrize(
    ("production", "message"),
    [
        ({"id": 777, "name": " "}, "상품 필수 필드"),
        ({"name": "원목 수납장"}, "상품 필수 필드"),
        ({"id": 778, "name": "원목 수납장"}, r"요청 상품 ID\(777\)와 응답 ID\(778\)"),
    ],
)
async def test_product_required_fields_are_checked(production, message):
    page = FakePage(next_data=next_data([product_query(production)]))

    with pytest.raises(ParseError, match=message):
        await _get_product(page)


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        (None, "__NEXT_DATA__를 찾지 못했습니다"),
        ("", "__NEXT_DATA__가 비어 있습니다"),
        ("{not json", "구조가 예상과 다릅니다"),
        ('{"props": {}}', "구조가 예상과 다릅니다"),
        (next_data(None), "구조가 예상과 다릅니다"),
        (next_data({"state": {}}), "구조가 예상과 다릅니다"),
        (next_data([{"state": {"data": {"production": "777"}}}]), "상품 데이터를 찾지 못했습니다"),
    ],
)
async def test_malformed_next_data_fails_as_parse_error(raw, message):
    page = FakePage(next_data=raw)

    with pytest.raises(ParseError, match=message):
        await _get_product(page)


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"goto_timeout": True}, "페이지 로딩 시간이 초과됐습니다"),
        ({"status": 403}, "접근이 거부됐습니다"),
        ({"status": 200, "title": "Access Denied"}, "접근이 거부됐습니다"),
        ({"status": 404}, "HTTP 404"),
        ({"status": 500}, "HTTP 500"),
    ],
)
async def test_page_access_errors_fail_as_parse_errors(options, message):
    page = FakePage(next_data=next_data([product_query(PRODUCTION)]), **options)

    with pytest.raises(ParseError, match=message):
        await _get_product(page)


async def test_page_without_response_is_read_normally():
    page = FakePage(status=None, next_data=next_data([product_query(PRODUCTION)]))

    product = await _get_product(page)

    assert product.product_id == "777"

CONNECTION_RESET = (
    "Page.goto: net::ERR_CONNECTION_RESET at {url}\n"
    "Call log:\n"
    "  - navigating to \"{url}\", waiting until \"domcontentloaded\""
)


async def test_page_browser_error_is_parse_error_without_call_log():
    error = PlaywrightError(CONNECTION_RESET.format(url="https://ohou.se/productions/777"))
    page = FakePage(next_data=next_data([product_query(PRODUCTION)]), goto_error=error)

    with pytest.raises(ParseError, match="페이지를 열지 못했습니다") as caught:
        await _get_product(page)

    message = str(caught.value)
    assert "net::ERR_CONNECTION_RESET" in message
    assert "\n" not in message
    assert caught.value.__cause__ is error
