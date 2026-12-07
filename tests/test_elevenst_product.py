"""11번가 상품 상세 수집 (JSON-LD 응답을 흉내 내 네트워크 없이 확인한다)."""

import json

import httpx
import pytest

from review_data.collectors.elevenst.collector import ElevenstCollector, _aggregate_rating
from review_data.core.settings import Settings


def _detail_html(aggregate: dict | None) -> str:
    data = {
        "@type": "Product",
        "name": "테스트 텀블러",
        "image": "https://x/t.jpg",
        "brand": {"name": "브랜드A", "@type": "Brand"},
        "productID": "123",
        "category": "주방>물병",
        "offers": {"price": 9900, "@type": "Offer"},
    }
    if aggregate is not None:
        data["aggregateRating"] = {**aggregate, "@type": "AggregateRating"}
    return (
        '<html><head><script type="application/ld+json">'
        f"{json.dumps(data, ensure_ascii=False)}"
        "</script></head><body></body></html>"
    )


async def _get_product(html: str):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=html)

    collector = ElevenstCollector(Settings(_env_file=None, request_delay=0))
    collector._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        return await collector.get_product("123")
    finally:
        await collector._client.aclose()
        collector._client = None


async def test_get_product_reads_review_count_and_rating():
    product = await _get_product(_detail_html({"ratingValue": 4.56, "reviewCount": 2705}))

    assert product.review_count == 2705
    assert product.rating == 4.56
    assert product.name == "테스트 텀블러"
    assert product.price == 9900


async def test_product_without_reviews_has_zero_count_and_no_rating():
    # 리뷰가 없는 상품도 aggregateRating 을 0, 0.0 으로 준다. 0점을 평점으로 저장하지 않는다.
    product = await _get_product(_detail_html({"ratingValue": 0.0, "reviewCount": 0}))

    assert product.review_count == 0
    assert product.rating is None


async def test_product_without_aggregate_rating_leaves_both_empty():
    product = await _get_product(_detail_html(None))

    assert product.review_count is None
    assert product.rating is None


@pytest.mark.parametrize(
    ("aggregate", "expected"),
    [
        ({"reviewCount": "1,234", "ratingValue": "4.5"}, (1234, 4.5)),
        ({"reviewCount": None, "ratingValue": None}, (None, None)),
        ({"reviewCount": "없음", "ratingValue": "별점"}, (None, None)),
        ({"reviewCount": True, "ratingValue": True}, (None, None)),
        ({"reviewCount": 3.0, "ratingValue": 4.0}, (None, 4.0)),
        ({}, (None, None)),
    ],
)
def test_aggregate_rating_ignores_values_that_are_not_numbers(aggregate, expected):
    assert _aggregate_rating({"aggregateRating": aggregate}) == expected


def test_aggregate_rating_not_an_object_is_ignored():
    assert _aggregate_rating({"aggregateRating": [4.5, 10]}) == (None, None)
    assert _aggregate_rating({"aggregateRating": "4.5"}) == (None, None)
