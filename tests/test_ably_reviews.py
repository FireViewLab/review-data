"""에이블리 리뷰 수집 완료 판정: 공개 요약 리뷰만 받으므로 끝까지 받은 수집이 아니다."""

from contextlib import asynccontextmanager

from review_data.collectors.ably.collector import AblyCollector
from review_data.worker.collection_worker import _Collected, _received_all_reviews


async def _collect(summary: list[dict], limit: int = 50) -> tuple[AblyCollector, list]:
    collector = AblyCollector()

    @asynccontextmanager
    async def fake_page():
        yield object()

    async def noop(*args, **kwargs):
        return None

    async def summary_response(future):
        return {"review_summary": summary}

    collector.page = fake_page
    collector._capture_review_summary = lambda page, product_id: None
    collector._open_page = noop
    collector._wait_for_json_response = summary_response
    return collector, await collector.get_reviews("123", limit=limit)


async def test_summary_reviews_are_reported_as_partial():
    summary = [{"sno": i, "contents": "핏이 예뻐요"} for i in range(3)]
    collector, reviews = await _collect(summary)
    assert len(reviews) == 3
    assert collector.reviews_complete is False


async def test_worker_does_not_treat_short_summary_as_complete():
    collector, reviews = await _collect([{"sno": 1, "contents": "핏이 예뻐요"}])
    collected = _Collected(
        product=object(),
        reviews=reviews,
        review_limit=50,
        reviews_complete=collector.reviews_complete,
    )
    assert _received_all_reviews(collected) is False


def test_raw_payload_keeps_review_fields_without_identity():
    item = {
        "sno": 9,
        "contents": "핏이 예뻐요",
        "images": ["https://img/1.jpg"],
        "goods_option": "블랙 / M",
        "eval_values": {"size": "정사이즈"},
        "user_name": "김*희",
        "profile_image": "https://img/profile.jpg",
    }
    review = AblyCollector()._parse_review(item, "123")
    assert review.raw_payload == {
        "sno": 9,
        "images": ["https://img/1.jpg"],
        "goods_option": "블랙 / M",
        "eval_values": {"size": "정사이즈"},
    }
