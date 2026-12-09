"""오늘의집 리뷰 수집의 완료·도중 멈춤 판정 (브라우저 없이 페이지 응답만 흉내 낸다)."""

from contextlib import asynccontextmanager
from datetime import datetime

import pytest

from review_data.collectors.ohouse.collector import OhouseCollector
from review_data.core.exceptions import ParseError
from tests.ohouse_helpers import FakePage, make_collector


def _reviews(start: int, size: int) -> list[dict]:
    return [{"id": start + i, "review": {"comment": "튼튼하고 좋아요"}} for i in range(size)]


async def _collect(
    first: dict,
    pages: list[list[dict]],
    limit: int = 50,
    requested: list[int] | None = None,
) -> tuple[OhouseCollector, list]:
    collector = OhouseCollector()
    later = iter(pages)
    requested = [] if requested is None else requested

    @asynccontextmanager
    async def fake_page():
        yield object()

    async def noop(*args, **kwargs):
        return None

    async def first_page(page):
        return {"review": first}

    async def next_page(page, product_id, page_number):
        requested.append(page_number)
        return {"reviews": next(later)}

    collector.page = fake_page
    collector._open_page = noop
    collector._read_product_page_data = first_page
    collector._fetch_review_page = next_page
    collector.polite_wait = noop
    reviews = await collector.get_reviews("123", limit=limit)
    return collector, reviews


async def test_reviews_complete_when_total_count_reached():
    first = {"reviews": _reviews(0, 10), "totalCount": 13}
    collector, _ = await _collect(first, [_reviews(10, 3)])
    assert collector.reviews_complete is True


async def test_reviews_complete_for_product_without_reviews():
    collector, _ = await _collect({"reviews": [], "totalCount": 0}, [])
    assert collector.reviews_complete is True


@pytest.mark.parametrize(
    ("first", "pages", "limit"),
    [
        # 전체 13건인데 두 번째 페이지가 비어 돌아왔다.
        ({"reviews": _reviews(0, 10), "totalCount": 13}, [[]], 50),
        # 상한에 걸려 멈췄다.
        ({"reviews": _reviews(0, 10), "totalCount": 30}, [_reviews(10, 10)], 15),
        # 전체 리뷰 수를 알려주지 않았다.
        ({"reviews": _reviews(0, 10)}, [], 50),
    ],
)
async def test_reviews_incomplete_when_stopped_early(first, pages, limit):
    collector, _ = await _collect(first, pages, limit=limit)
    assert collector.reviews_complete is False


async def test_first_page_list_is_followed_from_api_page_two():
    requested: list[int] = []
    first = {"reviews": _reviews(0, 10), "totalCount": 13}
    await _collect(first, [_reviews(10, 3)], requested=requested)
    assert requested == [2]


async def test_reviews_fetched_from_api_when_product_page_has_no_list():
    # 상품 페이지가 건수만 싣고 목록은 싣지 않는다(2026-12 구조).
    requested: list[int] = []
    first = {"totalCount": 7, "reviewCount": 7, "averageAll": 4.5}
    collector, reviews = await _collect(
        first, [_reviews(0, 5), _reviews(5, 2)], requested=requested
    )
    assert requested == [1, 2]
    assert [review.review_id for review in reviews] == [str(i) for i in range(7)]
    assert collector.reviews_complete is True


async def test_no_list_and_zero_total_skips_api():
    requested: list[int] = []
    collector, reviews = await _collect({"totalCount": 0}, [], requested=requested)
    assert requested == []
    assert reviews == []
    assert collector.reviews_complete is True


async def test_no_list_and_no_total_reads_up_to_limit_and_stays_incomplete():
    requested: list[int] = []
    collector, reviews = await _collect(
        {}, [_reviews(0, 5), _reviews(5, 5), []], limit=8, requested=requested
    )
    assert requested == [1, 2]
    assert len(reviews) == 8
    assert collector.reviews_complete is False


async def test_malformed_review_list_still_fails():
    with pytest.raises(ParseError, match="리뷰 목록 형식"):
        await _collect({"reviews": {"items": []}, "totalCount": 3}, [])


async def test_missing_review_data_fails():
    collector = OhouseCollector()

    @asynccontextmanager
    async def fake_page():
        yield object()

    async def noop(*args, **kwargs):
        return None

    async def product_only(page):
        return {"production": {"id": 123}}

    collector.page = fake_page
    collector._open_page = noop
    collector._read_product_page_data = product_only

    with pytest.raises(ParseError, match="리뷰 데이터를 찾지 못했습니다"):
        await collector.get_reviews("123")


async def test_malformed_api_page_fails():
    with pytest.raises(ParseError, match="리뷰 2페이지 형식"):
        await _collect({"reviews": _reviews(0, 5), "totalCount": 9}, [None])


async def test_review_api_request_uses_product_page_and_size():
    page = FakePage(review_results=[{"ok": True, "status": 200, "data": {"reviews": []}}])
    data = await make_collector(page)._fetch_review_page(page, "123", 3)

    assert data == {"reviews": []}
    assert page.review_args == [
        {"path": "/api/goods/reviews", "productId": "123", "pageNumber": 3, "pageSize": 5}
    ]


@pytest.mark.parametrize(
    ("result", "message"),
    [
        ({"ok": False, "status": 429, "data": None}, "리뷰 2페이지 요청 실패: HTTP 429"),
        (None, "리뷰 2페이지 요청 실패: HTTP None"),
        ({"ok": True, "status": 200, "data": ["목록"]}, "JSON 객체가 아닙니다"),
    ],
)
async def test_review_api_errors_fail_as_parse_errors(result, message):
    page = FakePage(review_results=[result])

    with pytest.raises(ParseError, match=message):
        await make_collector(page)._fetch_review_page(page, "123", 2)


def test_review_fields_are_read():
    item = {
        "id": 55,
        "createdAt": "2026.11.30",
        "praiseCount": "3",
        "review": {"comment": " 튼튼하고 좋아요 ", "starAvg": 4.5},
        "productionInformation": {"explain": "색상: 화이트"},
        "card": {"imageUrl": "https://image.ohou.se/r55.jpg"},
    }
    review = OhouseCollector()._parse_review(item, "123")

    assert review is not None
    assert review.review_id == "55"
    assert review.product_id == "123"
    assert review.content == "튼튼하고 좋아요"
    assert review.rating == 4.5
    assert review.written_at == datetime(2026, 11, 30)
    assert review.option == "색상: 화이트"
    assert review.images == ["https://image.ohou.se/r55.jpg"]
    assert review.helpful_count == 3
    assert review.author is None


def test_review_optional_fields_left_empty():
    review = OhouseCollector()._parse_review({"id": 56, "review": {"comment": "좋아요"}}, "123")

    assert review is not None
    assert review.rating is None
    assert review.written_at is None
    assert review.option is None
    assert review.images == []
    assert review.helpful_count is None


@pytest.mark.parametrize(
    "item",
    [
        "not a dict",
        {"review": {"comment": "좋아요"}},
        {"id": 57, "review": "좋아요"},
        {"id": 58, "review": {"comment": "  "}},
    ],
)
def test_review_without_id_or_content_is_skipped(item):
    assert OhouseCollector()._parse_review(item, "123") is None


def test_unexpected_review_date_format_fails():
    # 작성일 형식이 바뀌면 조용히 비우지 않고 형식 변경으로 알린다.
    item = {"id": 59, "createdAt": "3일 전", "review": {"comment": "좋아요"}}

    with pytest.raises(ParseError, match="리뷰 작성일 형식"):
        OhouseCollector()._parse_review(item, "123")


async def test_reviews_without_content_or_duplicated_are_dropped():
    first = {
        "reviews": [*_reviews(0, 2), {"id": 1, "review": {"comment": "중복"}}, {"id": 9}],
        "totalCount": 4,
    }
    _, reviews = await _collect(first, [])

    assert [review.review_id for review in reviews] == ["0", "1"]
