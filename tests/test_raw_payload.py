"""리뷰 원본 저장: 식별 정보 제거, API 비노출, 재수집 시 보존."""

from sqlalchemy import select, update

from review_data.core.db.models import ProductRow, ReviewRow
from review_data.core.db.repository import ProductRepository, ReviewRepository
from review_data.core.models import Product, Review
from review_data.core.raw_payload import MAX_BYTES, from_html, sanitize


def test_sanitize_drops_identity_keys_and_duplicate_content():
    raw = {
        "reviewId": 1,
        "content": "본문",
        "isRepurchase": True,
        "reviewType": "MONTH",
        "profileDto": {"memberNickname": "닉", "skinType": "건성"},
        "maskedWriterId": "ab***",
        "ownerName": "홍*동",
        "orderNo": "2026112100001",
        "goodsDto": {"optionName": "50ml", "userId": "u1"},
        "photos": [{"url": "https://img"}],
    }
    assert sanitize(raw, " 본문 ") == {
        "reviewId": 1,
        "isRepurchase": True,
        "reviewType": "MONTH",
        "goodsDto": {"optionName": "50ml"},
        "photos": [{"url": "https://img"}],
    }


def test_sanitize_rejects_non_dict_and_oversized():
    assert sanitize(["x"], "본문") is None
    assert sanitize({"content": "본문"}, "본문") is None
    assert sanitize({"blob": "x" * (MAX_BYTES + 1)}, "본문") is None


def test_raw_payload_is_not_serialized():
    review = Review(
        platform="t", product_id="p", review_id="r", content="본문", raw_payload={"a": 1}
    )
    assert "raw_payload" not in review.model_dump(mode="json")


async def test_raw_payload_is_stored_kept_and_does_not_invalidate_cache(session):
    await ProductRepository(session).upsert(
        Product(platform="test", product_id="p", name="상품", url="https://example.com")
    )
    repo = ReviewRepository(session)
    review = Review(
        platform="test",
        product_id="p",
        review_id="r",
        content="본문",
        raw_payload={"isRepurchase": True},
    )
    await repo.upsert_many("test", "p", [review])
    assert await session.scalar(select(ReviewRow.raw_payload)) == {"isRepurchase": True}

    await session.execute(update(ProductRow).values(analysis_input_hash="cached"))
    # 원본만 바뀌면 분석 입력 캐시는 그대로다.
    await repo.upsert_many(
        "test", "p", [review.model_copy(update={"raw_payload": {"isRepurchase": False}})]
    )
    assert await session.scalar(select(ReviewRow.raw_payload)) == {"isRepurchase": False}
    assert await session.scalar(select(ProductRow.analysis_input_hash)) == "cached"

    # 원본을 넘기지 않는 경로는 기존 원본을 지우지 않는다.
    await repo.upsert_many("test", "p", [review.model_copy(update={"raw_payload": None})])
    assert await session.scalar(select(ReviewRow.raw_payload)) == {"isRepurchase": False}


def test_sanitize_drops_reply_text_but_keeps_reply_metadata():
    # 운영 응답 모양을 본뜬 합성 데이터. 답글 본문만 빠지고 번호·시각은 남는다.
    kurly = {
        "no": 1,
        "type": "NORMAL",
        "contentsProductName": "상품",
        "comments": [
            {"no": 7, "contents": "김*수 고객님 감사합니다", "registeredAt": "2026-11-01"}
        ],
    }
    assert sanitize(kurly, "본문")["comments"] == [{"no": 7, "registeredAt": "2026-11-01"}]
    assert sanitize(kurly, "본문")["contentsProductName"] == "상품"

    naver = {
        "id": 1,
        "reviewContentClassType": "TEXT",
        "reviewComments": [
            {
                "commentId": 3,
                "commentContent": "홍길동님 감사합니다",
                "unescapeCommentContent": "홍길동님 감사합니다",
                "createDate": "2026-11-01",
            }
        ],
    }
    cleaned = sanitize(naver, "본문")
    assert cleaned["reviewComments"] == [{"commentId": 3, "createDate": "2026-11-01"}]
    assert cleaned["reviewContentClassType"] == "TEXT"


def test_sanitize_masks_contact_inside_strings_but_keeps_ids_and_urls():
    raw = {
        "eventTitle": "문의 help@example.com 또는 010-1234-5678",
        "memo": ["연락 010 9876 5432"],
        "imagePath": "/review/2026/01012345678/a.jpg",
        "legacyGoodsNumber": "A010123456789",
    }
    assert sanitize(raw, "본문") == {
        "eventTitle": "문의 [email] 또는 [phone]",
        "memo": ["연락 [phone]"],
        "imagePath": "/review/2026/01012345678/a.jpg",
        "legacyGoodsNumber": "A010123456789",
    }


def test_sanitize_drops_buyer_and_login_keys():
    raw = {"buyerName": "홍*동", "customerNo": 1, "loginId": "id", "uid": "u", "mbrNo": 2, "ok": 1}
    assert sanitize(raw, "본문") == {"ok": 1}


HTML_REVIEW = """
<li class="review" data-review-seq="77" data-member-no="123" data-photo-yn="Y" title="x">
  <div class="writer"><span>홍*동</span><em>VIP</em></div>
  <em>한달 사용</em><span>구매확정</span><span>구매확정</span>
  <p><span>생각보다 튼튼하고 좋아요</span></p>
  <strong>이 문구는 배지라고 보기에는 너무 길어서 남기지 않는다</strong>
</li>
"""


def test_from_html_keeps_badges_and_data_attributes_without_writer():
    from bs4 import BeautifulSoup

    element = BeautifulSoup(HTML_REVIEW, "lxml").select_one("li")
    payload = from_html(element, "생각보다 튼튼하고 좋아요", skip=".writer")
    # 작성자 영역·회원 번호·본문·긴 문구는 빠지고, 같은 배지는 한 번만 남는다.
    assert payload == {
        "attributes": {"data-review-seq": "77", "data-photo-yn": "Y"},
        "labels": ["한달 사용", "구매확정"],
    }


def test_from_html_without_anything_to_keep_is_none():
    from bs4 import BeautifulSoup

    element = BeautifulSoup("<li><span>본문</span></li>", "lxml").select_one("li")
    assert from_html(element, "본문", skip=".writer") is None
