"""11번가 리뷰 수집 완료 판정 (네트워크 없이 페이지별 응답 조각만 흉내 낸다)."""

import httpx
import pytest

from review_data.collectors.elevenst.collector import ElevenstCollector
from review_data.core.settings import Settings


def _li(review_id: int, content: str = "좋아요") -> str:
    return (
        f'<li class="review_list_element" data-contmapno="{review_id}">'
        f'<div class="cont_review_hide">{content}</div></li>'
    )


def _page(start: int, size: int, content: str = "좋아요") -> str:
    return "<ul>" + "".join(_li(start + i, content) for i in range(size)) + "</ul>"


async def _collect(pages: dict[int, str], limit: int = 50) -> tuple[ElevenstCollector, list]:
    """pages[n] 은 n 페이지 응답 조각이다. 없는 페이지는 빈 목록으로 돌려준다."""

    def handler(request: httpx.Request) -> httpx.Response:
        page_no = int(request.url.params["pageNo"])
        return httpx.Response(200, text=pages.get(page_no, "<ul></ul>"))

    collector = ElevenstCollector(Settings(_env_file=None, request_delay=0))
    collector._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        reviews = await collector.get_reviews("1", limit=limit)
    finally:
        await collector._client.aclose()
        collector._client = None
    return collector, reviews


async def test_reviews_complete_when_empty_page_reached():
    collector, reviews = await _collect({1: _page(0, 20), 2: _page(20, 3)})
    assert len(reviews) == 23
    assert collector.reviews_complete is True


async def test_product_without_reviews_is_complete():
    collector, reviews = await _collect({})
    assert reviews == []
    assert collector.reviews_complete is True


async def test_page_of_contentless_reviews_does_not_end_collection():
    # 별점만 남긴 리뷰로 채워진 페이지 뒤에도 리뷰가 이어질 수 있다.
    pages = {1: _page(0, 20, content=""), 2: _page(20, 5)}
    collector, reviews = await _collect(pages)
    assert [r.review_id for r in reviews] == [str(i) for i in range(20, 25)]
    assert collector.reviews_complete is True


@pytest.mark.parametrize(
    ("pages", "limit"),
    [
        # 상한에 걸려 멈췄다.
        ({1: _page(0, 20), 2: _page(20, 20)}, 30),
        # 상한과 정확히 같은 수에서 멈춰 다음 페이지를 확인하지 못했다.
        ({1: _page(0, 20), 2: _page(20, 3)}, 20),
        # 두 번째 페이지가 첫 페이지를 반복했다.
        ({1: _page(0, 20), 2: _page(0, 20)}, 50),
    ],
)
async def test_reviews_incomplete_when_stopped_early(pages, limit):
    collector, _ = await _collect(pages, limit=limit)
    assert collector.reviews_complete is False


async def test_http_error_leaves_incomplete():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params["pageNo"] == "1":
            return httpx.Response(200, text=_page(0, 20))
        return httpx.Response(503)

    collector = ElevenstCollector(Settings(_env_file=None, request_delay=0))
    collector._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(httpx.HTTPStatusError):
            await collector.get_reviews("1", limit=50)
    finally:
        await collector._client.aclose()
        collector._client = None
    assert collector.reviews_complete is False
