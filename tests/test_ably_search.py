"""에이블리 검색: 네이버 웹 검색 색인에서 상품 후보를 고르는 흐름(네트워크 없음)."""

import httpx
import pytest

from review_data.collectors.ably.collector import (
    NAVER_SEARCH_PAGE_SIZE,
    NAVER_WEB_SEARCH_URL,
    AblyCollector,
)
from review_data.core.exceptions import MissingCredentialError, ParseError
from review_data.core.models import Product
from review_data.core.settings import Settings


def _settings(**values) -> Settings:
    base = {
        "naver_client_id": "id",
        "naver_client_secret": "secret",
        "request_delay": 0,
    }
    return Settings(_env_file=None, **{**base, **values})


def _product(product_id: str, name: str = "린넨 셔츠", category: str | None = None) -> Product:
    return Product(
        platform="ably",
        product_id=product_id,
        name=name,
        url=f"https://m.a-bly.com/goods/{product_id}",
        category=category,
    )


def _item(link: str) -> dict:
    return {"title": "상품", "link": link}


def _goods(product_id: int | str) -> dict:
    return _item(f"https://m.a-bly.com/goods/{product_id}")


async def _search(
    pages: list[dict | httpx.Response],
    keyword: str = "셔츠",
    limit: int = 20,
    products: dict[str, Product] | None = None,
    settings: Settings | None = None,
) -> tuple[list[Product], list[httpx.Request], list[str]]:
    requests: list[httpx.Request] = []
    detail_calls: list[str] = []
    remaining = list(pages)

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        page = remaining.pop(0)
        return page if isinstance(page, httpx.Response) else httpx.Response(200, json=page)

    collector = AblyCollector(settings or _settings())

    async def get_product(product_id: str) -> Product:
        detail_calls.append(product_id)
        if products is not None:
            if product_id not in products:
                raise ParseError("보안 확인 페이지")
            return products[product_id]
        return _product(product_id)

    collector.get_product = get_product
    collector._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        result = await collector.search_products(keyword, limit=limit)
    finally:
        await collector._client.aclose()
    return result, requests, detail_calls


async def test_search_requires_naver_credentials():
    collector = AblyCollector(_settings(naver_client_id=None))

    with pytest.raises(MissingCredentialError):
        await collector.search_products("셔츠")


@pytest.mark.parametrize(("keyword", "limit"), [("  ", 5), ("셔츠", 0)])
async def test_empty_keyword_or_limit_returns_nothing_without_request(keyword, limit):
    collector = AblyCollector(_settings(naver_client_id=None))

    assert await collector.search_products(keyword, limit=limit) == []


async def test_search_sends_site_query_with_credentials():
    _, requests, _ = await _search([{"total": 1, "items": [_goods(1)]}], keyword=" 린넨 셔츠 ")

    request = requests[0]
    assert str(request.url).startswith(NAVER_WEB_SEARCH_URL)
    assert request.headers["X-Naver-Client-Id"] == "id"
    assert request.headers["X-Naver-Client-Secret"] == "secret"
    assert request.url.params["query"] == "site:m.a-bly.com/goods 린넨 셔츠"
    assert request.url.params["display"] == str(NAVER_SEARCH_PAGE_SIZE)
    assert request.url.params["start"] == "1"


async def test_search_keeps_only_ably_goods_links_once():
    items = [
        _goods(1),
        _item("https://m.a-bly.com/goods/1/"),
        _item("https://m.a-bly.com/goods/2?utm=x"),
        _item("http://m.a-bly.com/goods/3"),
        _item("https://a-bly.com/goods/4"),
        _item("https://m.a-bly.com/search?keyword=5"),
        _item("https://m.a-bly.com/goods/abc"),
        _item("https://user@m.a-bly.com/goods/6"),
        _item("https://m.a-bly.com:8443/goods/7"),
        {"title": "링크 없음"},
        "문자열 항목",
    ]

    products, _, detail_calls = await _search([{"total": len(items), "items": items}])

    assert detail_calls == ["1", "2"]
    assert [product.product_id for product in products] == ["1", "2"]


async def test_search_reads_next_page_only_when_page_is_full():
    first = {"total": 150, "items": [_goods(n) for n in range(NAVER_SEARCH_PAGE_SIZE)]}
    second = {"total": 150, "items": [_goods(n) for n in range(100, 150)]}

    _, requests, detail_calls = await _search([first, second], limit=200)

    assert [request.url.params["start"] for request in requests] == ["1", "101"]
    assert len(detail_calls) == 150


async def test_search_stops_at_total_even_if_page_is_full():
    page = {"total": NAVER_SEARCH_PAGE_SIZE, "items": [_goods(n) for n in range(100)]}

    _, requests, _ = await _search([page], limit=200)

    assert len(requests) == 1


async def test_search_limits_detail_candidates_to_five_per_result():
    page = {"total": 100, "items": [_goods(n) for n in range(100)]}
    products = {str(n): _product(str(n), name="원피스") for n in range(100)}

    result, _, detail_calls = await _search([page], limit=2, products=products)

    assert result == []
    assert len(detail_calls) == 10


async def test_search_skips_failed_details_and_irrelevant_products():
    page = {
        "total": 4,
        "items": [_goods(1), _goods(2), _goods(3), _goods(4)],
    }
    products = {
        "2": _product("2", name="데님 팬츠"),
        "3": _product("3", name="오버핏 셔츠"),
        "4": _product("4", name="기본 티", category="여성 셔츠"),
    }

    result, _, detail_calls = await _search([page], products=products)

    assert detail_calls == ["1", "2", "3", "4"]
    assert [product.product_id for product in result] == ["3", "4"]


async def test_search_stops_detail_requests_after_limit():
    page = {"total": 5, "items": [_goods(n) for n in range(5)]}

    result, _, detail_calls = await _search([page], limit=2)

    assert [product.product_id for product in result] == ["0", "1"]
    assert detail_calls == ["0", "1"]


@pytest.mark.parametrize("status", [401, 403])
async def test_search_reports_naver_auth_failure(status):
    with pytest.raises(ParseError, match=f"인증 실패: HTTP {status}"):
        await _search([httpx.Response(status, json={"errorCode": "024"})])


async def test_search_reports_naver_error_code():
    response = httpx.Response(429, json={"errorCode": "012", "errorMessage": "limit"})

    with pytest.raises(ParseError, match="HTTP 429 error_code=012"):
        await _search([response])


async def test_search_reports_naver_error_without_json_body():
    with pytest.raises(ParseError, match=r"HTTP 500$"):
        await _search([httpx.Response(500, text="Internal Server Error")])


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="<html>"),
        httpx.Response(200, json=["items"]),
        httpx.Response(200, json={"items": "없음"}),
    ],
)
async def test_search_rejects_malformed_naver_response(response):
    with pytest.raises(ParseError):
        await _search([response])


@pytest.mark.parametrize(
    ("keyword", "name", "category", "expected"),
    [
        ("셔츠", "오버핏 셔츠", None, True),
        ("Ｔ셔츠", "반팔 t-셔츠", None, True),
        ("린넨 셔츠", "셔츠 (린넨)", None, True),
        ("린넨 셔츠", "린넨 팬츠", None, False),
        ("니트", "가디건", "니트/가디건", True),
        ("셔츠", "데님 팬츠", None, False),
        ("!!", "아무 상품", None, True),
    ],
)
def test_keyword_relevance(keyword, name, category, expected):
    product = _product("1", name=name, category=category)

    assert AblyCollector._is_keyword_relevant(product, keyword) is expected
