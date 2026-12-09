"""컬리 상품 상세(__NEXT_DATA__) 읽기와 페이지 오류 테스트."""

import json

import httpx
import pytest

from review_data.collectors.kurly.collector import KurlyCollector
from review_data.core.exceptions import ParseError


def _html(next_data: str | None) -> str:
    if next_data is None:
        return "<html><body>상품 없음</body></html>"
    return f'<html><script id="__NEXT_DATA__">{next_data}</script></html>'


def _product_page(product: object) -> str:
    return _html(json.dumps({"props": {"pageProps": {"product": product}}}))


async def _get_product(response: httpx.Response | str, product_id: str = "5051972"):
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if isinstance(response, httpx.Response):
            return response
        return httpx.Response(200, text=response)

    collector = KurlyCollector()
    collector._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        product = await collector.get_product(product_id)
    finally:
        await collector._client.aclose()
    return product, requests


async def test_product_reads_fields() -> None:
    product, requests = await _get_product(
        _product_page(
            {
                "no": 5051972,
                "name": " 통살치킨 ",
                "basePrice": 9900,
                "discountedPrice": 7920,
                "reviewCount": 286,
                "sellerName": "컬리",
                "mainImageUrl": "https://example.com/main.jpg",
                "brandInfo": {"nameGate": {"name": " 애슐리 "}},
                "categoryNames": ["CATEGORY", "간편식", " ", None, "치킨"],
            }
        )
    )

    assert str(requests[0].url) == "https://www.kurly.com/goods/5051972"
    assert product.product_id == "5051972"
    assert product.name == "통살치킨"
    assert product.url == "https://www.kurly.com/goods/5051972"
    assert product.price == 7920
    assert product.review_count == 286
    assert product.seller == "컬리"
    assert product.thumbnail_url == "https://example.com/main.jpg"
    assert product.brand == "애슐리"
    assert product.category == "간편식 > 치킨"


async def test_product_falls_back_when_optional_fields_differ() -> None:
    product, _ = await _get_product(
        _product_page(
            {
                "no": 1,
                "name": "상품",
                "basePrice": 5000,
                "discountedPrice": None,
                "reviewCount": "많음",
                "sellerName": 3,
                "mainImageUrl": None,
                "brandInfo": {"nameGate": " "},
                "categoryNames": "간편식",
            }
        )
    )

    assert product.price == 5000
    assert product.review_count is None
    assert product.seller is None
    assert product.thumbnail_url is None
    assert product.brand is None
    assert product.category is None


@pytest.mark.parametrize(
    ("brand_info", "expected"),
    [
        ({"nameGate": "애슐리"}, "애슐리"),
        ({"nameGate": {"brandName": "애슐리"}}, "애슐리"),
        ({"nameGate": {"text": "애슐리"}}, "애슐리"),
        ({"nameGate": {"name": " "}}, None),
        ({"nameGate": None}, None),
        ("애슐리", None),
    ],
)
def test_extract_brand(brand_info, expected) -> None:
    assert KurlyCollector._extract_brand({"brandInfo": brand_info}) == expected


def test_extract_price_without_prices() -> None:
    assert KurlyCollector._extract_price({}) is None


@pytest.mark.parametrize(
    ("page", "message"),
    [
        (_html(None), "__NEXT_DATA__를 찾지 못했습니다"),
        (_html("{깨진 JSON"), "JSON 해석"),
        (_html("[1, 2]"), "pageProps 구조"),
        (_html('{"props": null}'), "pageProps 구조"),
        (_html('{"props": {"pageProps": []}}'), "pageProps 구조"),
        (_product_page(None), "정보를 찾지 못했습니다"),
        (_product_page({"no": 1, "name": " "}), "상품명이 없습니다"),
        (_product_page({"name": "상품"}), "상품 번호가 없습니다"),
    ],
)
async def test_product_raises_parse_error_on_unexpected_page(page, message) -> None:
    with pytest.raises(ParseError, match=message):
        await _get_product(page)


async def test_product_raises_on_http_error() -> None:
    with pytest.raises(httpx.HTTPStatusError):
        await _get_product(httpx.Response(404))
