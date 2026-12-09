"""컬리 검색 API 흐름 테스트 (가짜 응답만 쓴다)."""

import httpx
import pytest

from review_data.collectors.kurly.collector import KurlyCollector
from review_data.core.exceptions import ParseError


async def _noop() -> None:
    return None


def _item(no: int, **extra) -> dict:
    return {"no": no, "name": f"상품 {no}", "salesPrice": 1000 + no, **extra}


def _search_page(items: list, total_pages: int | None = None) -> dict:
    data: dict = {"listSections": [{"data": {"items": items}}]}
    if total_pages is not None:
        data["meta"] = {"pagination": {"totalPages": total_pages}}
    return {"success": True, "data": data}


async def _search(responses: list, limit: int = 20, keyword: str = " 우유 "):
    """요청 순서대로 responses 를 돌려주고 (상품, 요청 목록)을 돌려준다."""
    calls = iter(responses)
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        response = next(calls)
        if isinstance(response, httpx.Response):
            return response
        return httpx.Response(200, json=response)

    collector = KurlyCollector()
    collector._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    collector.polite_wait = _noop
    try:
        products = await collector.search_products(keyword, limit=limit)
    finally:
        await collector._client.aclose()
    return products, requests


async def test_search_reads_items_across_pages() -> None:
    products, requests = await _search(
        [
            _search_page([_item(1), _item(2)], total_pages=2),
            _search_page([_item(3)], total_pages=2),
        ]
    )

    assert [p.product_id for p in products] == ["1", "2", "3"]
    assert [r.url.params["page"] for r in requests] == ["1", "2"]
    assert requests[0].url.params["keyword"] == "우유"
    assert requests[0].headers["Referer"] == "https://www.kurly.com/search"


async def test_search_stops_at_limit() -> None:
    products, requests = await _search(
        [_search_page([_item(1), _item(2), _item(3)], total_pages=5)], limit=2
    )

    assert [p.product_id for p in products] == ["1", "2"]
    assert len(requests) == 1


async def test_search_stops_on_empty_page() -> None:
    products, requests = await _search([_search_page([_item(1)]), _search_page([])])

    assert [p.product_id for p in products] == ["1"]
    assert len(requests) == 2


async def test_search_stops_when_page_has_no_new_products() -> None:
    # 페이지 정보 없이 같은 상품만 계속 돌려주는 응답
    repeated = _search_page([_item(1), _item(2)])
    products, requests = await _search([repeated, repeated, repeated])

    assert [p.product_id for p in products] == ["1", "2"]
    assert len(requests) == 2


async def test_search_skips_invalid_items_and_sections() -> None:
    payload = {
        "success": True,
        "data": {
            "meta": {"pagination": {"totalPages": 1}},
            "listSections": [
                "광고",
                {"data": None},
                {"data": {"items": "없음"}},
                {
                    "data": {
                        "items": [
                            "문자열",
                            {"name": "번호 없음"},
                            {"no": 9, "name": "  "},
                            _item(1, listImageUrl=None, discountedPrice=500),
                            _item(1),
                        ]
                    }
                },
            ],
        },
    }
    products, _ = await _search([payload])

    assert len(products) == 1
    assert products[0].product_id == "1"
    assert products[0].price == 500
    assert products[0].thumbnail_url is None


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx.Response(200, text="<html>"), "JSON"),
        ([1, 2], "응답 구조"),
        ({"success": False, "message": "점검 중"}, "실패를 반환"),
        ({"success": True, "data": None}, "data 구조"),
        ({"success": True, "data": {"listSections": None}}, "listSections"),
    ],
)
async def test_search_raises_parse_error_on_unexpected_response(response, message) -> None:
    with pytest.raises(ParseError, match=message):
        await _search([response])


async def test_search_raises_on_http_error() -> None:
    with pytest.raises(httpx.HTTPStatusError):
        await _search([httpx.Response(503)])


async def test_search_with_zero_limit_sends_no_request() -> None:
    products, requests = await _search([], limit=0)

    assert products == []
    assert requests == []
