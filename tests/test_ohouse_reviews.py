"""오늘의집 리뷰 수집의 완료·도중 멈춤 판정 (브라우저 없이 페이지 응답만 흉내 낸다)."""

from contextlib import asynccontextmanager

import pytest

from review_data.collectors.ohouse.collector import OhouseCollector
from review_data.core.exceptions import ParseError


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
