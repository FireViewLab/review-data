"""네이버 상품 페이지 방문 흐름 테스트 (가짜 페이지로 응답 처리만 확인한다)."""

import json
from pathlib import Path

import pytest

from review_data.core.exceptions import ParseError
from tests.naver_helpers import (
    GROUP_REVIEW_API,
    PRODUCT_API,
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
