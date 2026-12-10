"""네이버 상품 페이지 방문 흐름 테스트 (가짜 페이지로 응답 처리만 확인한다)."""

import json
from pathlib import Path

import pytest
from playwright.async_api import Error as PlaywrightError

from review_data.core.exceptions import AccessBlockedError, ParseError
from tests.naver_helpers import (
    GROUP_REVIEW_API,
    PRODUCT_API,
    RELATED_API,
    REVIEW_API,
    FakePage,
    FakeResponse,
    NotJson,
    collector_with_pages,
)

FIXTURES = Path(__file__).parent / "fixtures" / "naver"
PRODUCT_ID = "zinus:6000252751"


def _load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


async def test_product_and_reviews_come_from_one_visit(monkeypatch):
    page = FakePage(
        on_open=[FakeResponse(PRODUCT_API, _load("product.json"))],
        on_tab=[FakeResponse(REVIEW_API, _load("reviews.json"))],
    )
    collector = collector_with_pages(monkeypatch, page)

    product = await collector.get_product(PRODUCT_ID)
    reviews = await collector.get_reviews(PRODUCT_ID, limit=50)

    assert product.name == "지누스 1500H 침대 프레임 (슈퍼싱글)"
    assert reviews
    assert page.visited == ["https://brand.naver.com/zinus/products/6000252751"]
    assert page.tab_clicks == 1


async def test_reviews_already_loaded_with_page_skip_review_tab(monkeypatch):
    page = FakePage(
        on_open=[
            FakeResponse(PRODUCT_API, _load("product.json")),
            FakeResponse(REVIEW_API, _load("reviews.json")),
        ],
    )
    collector = collector_with_pages(monkeypatch, page)

    assert await collector.get_reviews(PRODUCT_ID, limit=50)
    assert page.tab_clicks == 0


async def test_group_review_response_keeps_only_requested_product(monkeypatch):
    data = _load("reviews.json")
    data["contents"][0]["productNo"] = 6000252751
    data["contents"][1]["productNo"] = 999
    for item in data["contents"][2:]:
        item.pop("productNo", None)
        item.pop("originProductNo", None)
    page = FakePage(
        on_open=[FakeResponse(PRODUCT_API, _load("product.json"))],
        on_tab=[FakeResponse(GROUP_REVIEW_API, data)],
    )
    collector = collector_with_pages(monkeypatch, page)

    reviews = await collector.get_reviews(PRODUCT_ID, limit=50)

    assert [r.review_id for r in reviews] == [str(data["contents"][0]["id"])]


async def test_first_review_response_wins_and_unusable_ones_are_skipped(monkeypatch):
    first = _load("reviews.json")
    second = {**_load("reviews.json"), "contents": first["contents"][:1]}
    page = FakePage(
        on_open=[FakeResponse(PRODUCT_API, _load("product.json"))],
        on_tab=[
            FakeResponse(REVIEW_API, NotJson()),
            FakeResponse(REVIEW_API, ["not", "an", "object"]),
            FakeResponse(REVIEW_API, {"contents": None}),
            FakeResponse(REVIEW_API, first),
            FakeResponse(REVIEW_API, second),
        ],
    )
    collector = collector_with_pages(monkeypatch, page)

    reviews = await collector.get_reviews(PRODUCT_ID, limit=50)

    assert len(reviews) > 1


async def test_review_failure_status_is_the_first_failed_review_request(monkeypatch):
    page = FakePage(
        on_open=[FakeResponse(PRODUCT_API, _load("product.json"))],
        on_tab=[
            FakeResponse(REVIEW_API, None, status=429),
            FakeResponse(REVIEW_API, None, status=500),
        ],
    )
    collector = collector_with_pages(monkeypatch, page)

    with pytest.raises(Exception, match="HTTP 429"):
        await collector.get_reviews(PRODUCT_ID, limit=50)


@pytest.mark.parametrize("payload", [NotJson(), ["not", "an", "object"]])
async def test_unusable_product_response_is_reported_as_format_error(monkeypatch, payload):
    # 상품 응답 형식이 바뀌면 처리기 예외로 묻히지 않고 형식 오류로 끝나야 한다.
    page = FakePage(on_open=[FakeResponse(PRODUCT_API, payload)])
    collector = collector_with_pages(monkeypatch, page)

    with pytest.raises(ParseError, match="상품 정보 응답을 받지 못했습니다"):
        await collector.get_product(PRODUCT_ID)


async def test_other_product_responses_are_ignored(monkeypatch):
    other = PRODUCT_API.replace("6000252751", "60002527510")
    page = FakePage(
        on_open=[
            FakeResponse(other, {**_load("product.json"), "name": "다른 상품"}),
            FakeResponse(PRODUCT_API + "?withWindow=false", _load("product.json")),
        ],
    )
    collector = collector_with_pages(monkeypatch, page)

    product = await collector.get_product(PRODUCT_ID)

    assert product.name == "지누스 1500H 침대 프레임 (슈퍼싱글)"


async def test_missing_review_tab_without_reviews_is_a_format_error(monkeypatch):
    page = FakePage(on_open=[FakeResponse(PRODUCT_API, _load("product.json"))], review_tab=False)
    collector = collector_with_pages(monkeypatch, page)

    with pytest.raises(ParseError, match="리뷰 목록을 받지 못했습니다: "):
        await collector.get_reviews(PRODUCT_ID, limit=50)
    assert page.tab_clicks == 0


def _product_page(**kwargs) -> FakePage:
    return FakePage(
        on_open=[FakeResponse(PRODUCT_API, _load("product.json"))],
        on_tab=[FakeResponse(REVIEW_API, _load("reviews.json"))],
        **kwargs,
    )


async def test_related_products_scroll_and_reuse_visit(monkeypatch):
    page = _product_page(
        on_scroll=[
            FakeResponse(RELATED_API, NotJson()),
            FakeResponse(RELATED_API, _load("related.json")),
        ]
    )
    collector = collector_with_pages(monkeypatch, page)

    related = await collector.related_products(PRODUCT_ID, limit=20)
    # 관련 상품을 받아 둔 방문은 상품·리뷰 수집에도 그대로 쓴다.
    await collector.get_product(PRODUCT_ID)
    await collector.get_reviews(PRODUCT_ID, limit=50)

    assert related
    assert all(item.startswith("zinus:") for item in related)
    assert PRODUCT_ID not in related
    assert page.scrolls > 0
    assert len(page.visited) == 1


async def test_related_products_revisit_when_first_visit_did_not_scroll(monkeypatch):
    first = _product_page()
    second = _product_page(on_scroll=[FakeResponse(RELATED_API, _load("related.json"))])
    collector = collector_with_pages(monkeypatch, first, second)

    await collector.get_product(PRODUCT_ID)
    related = await collector.related_products(PRODUCT_ID, limit=20)

    assert related
    assert first.scrolls == 0
    assert second.scrolls > 0


async def test_related_products_need_store_identity(monkeypatch):
    data = _load("product.json")
    data["channel"] = {"channelName": "지누스몰"}
    page = FakePage(
        on_open=[FakeResponse(PRODUCT_API, data)],
        on_scroll=[FakeResponse(RELATED_API, _load("related.json"))],
    )
    collector = collector_with_pages(monkeypatch, page)

    with pytest.raises(ParseError, match="스토어 정보를 찾지 못했습니다"):
        await collector.related_products(PRODUCT_ID, limit=20)


async def test_zero_limits_do_not_open_page(monkeypatch):
    collector = collector_with_pages(monkeypatch)

    assert await collector.get_reviews(PRODUCT_ID, limit=0) == []
    assert await collector.related_products(PRODUCT_ID, limit=0) == []


@pytest.mark.parametrize(
    ("page", "error", "message"),
    [
        (FakePage(status=429), AccessBlockedError, "HTTP 429"),
        (FakePage(html="<div>보안 확인을 완료해 주세요</div>"), AccessBlockedError, "차단"),
        (FakePage(final_url="https://nid.naver.com/nidlogin.login"), AccessBlockedError, "차단"),
        (FakePage(status=404), ParseError, "HTTP 404"),
        (FakePage(goto_timeout=True), ParseError, "시간이 초과"),
        (FakePage(status=None), ParseError, "상품 정보 응답을 받지 못했습니다"),
    ],
)
async def test_page_open_failures(monkeypatch, page, error, message):
    collector = collector_with_pages(monkeypatch, page)

    with pytest.raises(error, match=message):
        await collector.get_product(PRODUCT_ID)


async def test_failed_visit_is_not_reused(monkeypatch):
    collector = collector_with_pages(monkeypatch, FakePage(status=429), _product_page())

    with pytest.raises(AccessBlockedError):
        await collector.get_product(PRODUCT_ID)
    product = await collector.get_product(PRODUCT_ID)

    assert product.product_id == PRODUCT_ID

CONNECTION_RESET = (
    "Page.goto: net::ERR_CONNECTION_RESET at {url}\n"
    "Call log:\n"
    "  - navigating to \"{url}\", waiting until \"domcontentloaded\""
)


async def test_page_open_browser_error_is_parse_error_without_call_log(monkeypatch):
    error = PlaywrightError(CONNECTION_RESET.format(url="https://brand.naver.com/zinus"))
    collector = collector_with_pages(monkeypatch, FakePage(goto_error=error))

    with pytest.raises(ParseError, match="페이지를 열지 못했습니다") as caught:
        await collector.get_product(PRODUCT_ID)

    message = str(caught.value)
    assert "net::ERR_CONNECTION_RESET" in message
    assert "\n" not in message
    assert "Call log" not in message
    assert caught.value.__cause__ is error
