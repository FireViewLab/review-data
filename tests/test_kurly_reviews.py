"""컬리 리뷰 API 응답 오류와 리뷰 항목 읽기 테스트."""

import httpx
import pytest

from review_data.collectors.kurly.collector import KurlyCollector
from review_data.core.exceptions import ParseError


async def _noop() -> None:
    return None


async def _get_reviews(responses: list, limit: int = 50):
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
        reviews = await collector.get_reviews("1001196970", limit=limit)
    finally:
        await collector._client.aclose()
    return reviews, requests


async def test_reviews_follow_cursor_and_skip_invalid_items() -> None:
    reviews, requests = await _get_reviews(
        [
            {
                "success": True,
                "data": {
                    "reviews": [
                        "문자열",
                        {"contents": "번호 없음"},
                        {"no": 1, "contents": " "},
                        {"no": 2, "contents": "맛있어요"},
                    ],
                    "nextCursor": {"after": "c1"},
                },
            },
            {
                "success": True,
                "data": {
                    "reviews": [
                        {"no": 2, "contents": "맛있어요"},
                        {"id": 3, "contents": "또 살게요"},
                    ],
                    "nextCursor": {"after": " "},
                },
            },
        ]
    )

    assert [r.review_id for r in reviews] == ["2", "3"]
    assert "after" not in requests[0].url.params
    assert requests[1].url.params["after"] == "c1"
    assert requests[0].url.params["sortType"] == "RECENTLY"
    assert requests[0].headers["Referer"] == "https://www.kurly.com/goods/1001196970"


async def test_review_page_size_follows_remaining_limit() -> None:
    page = {
        "success": True,
        "data": {
            "reviews": [{"no": i, "contents": "좋아요"} for i in range(50)],
            "nextCursor": {"after": "c1"},
        },
    }
    _, requests = await _get_reviews([page, page], limit=70)

    assert [r.url.params["size"] for r in requests] == ["50", "20"]


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (httpx.Response(200, text="<html>"), "JSON"),
        ([1], "리뷰 응답 구조"),
        ({"success": False, "message": "없음"}, "실패를 반환"),
        ({"success": True, "data": []}, "리뷰 data 구조"),
        ({"success": True, "data": {"reviews": None}}, "reviews 구조"),
    ],
)
async def test_reviews_raise_parse_error_on_unexpected_response(response, message) -> None:
    with pytest.raises(ParseError, match=message):
        await _get_reviews([response])


async def test_reviews_raise_on_http_error() -> None:
    with pytest.raises(httpx.HTTPStatusError):
        await _get_reviews([httpx.Response(500)])


def test_parse_review_optional_fields() -> None:
    review = KurlyCollector()._parse_review(
        "1",
        {
            "id": 7,
            "contents": "좋아요",
            "ownerName": None,
            "author": "  ",
            "likeCount": "3",
            "registeredAt": "어제",
            "images": [
                "문자열",
                {"image": " ", "reviewSquareSmallUrl": "https://example.com/s.jpg"},
                {"image": "https://example.com/s.jpg"},
            ],
            "imageUrl": "https://example.com/extra.jpg",
        },
    )

    assert review is not None
    assert review.review_id == "7"
    assert review.author is None
    assert review.helpful_count is None
    assert review.written_at is None
    assert review.images == [
        "https://example.com/s.jpg",
        "https://example.com/extra.jpg",
    ]
