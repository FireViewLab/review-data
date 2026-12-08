"""수집기별 원본 정제 회귀 테스트.

플랫폼마다 운영 응답 모양을 본뜬 합성 리뷰를 수집기 파서에 넣고, 저장될 원본(raw_payload)에
작성자 정보·리뷰 본문·답글 본문이 남지 않는지 본다. 식별 값은 모두 LEAK 를 넣어 두어
원본 어디에든 남으면 바로 드러나게 했다. 공통 정제 규칙 자체는 test_raw_payload.py 가 본다.
"""

import json

import pytest

from review_data.collectors.ably.collector import AblyCollector
from review_data.collectors.kurly.collector import KurlyCollector
from review_data.collectors.musinsa.collector import _parse_review as parse_musinsa_review
from review_data.collectors.naver.collector import parse_reviews as parse_naver_reviews
from review_data.collectors.ohouse.collector import OhouseCollector
from review_data.collectors.oliveyoung.collector import OliveyoungCollector
from review_data.core.models import Review

BODY = "배송이 빨랐고 마감도 깔끔해서 재구매 의사 있어요"
MARKER = "LEAK"


def _oliveyoung() -> Review:
    item = {
        "reviewId": 101,
        "content": BODY,
        "reviewScore": 5,
        "reviewType": "MONTH",
        "isRepurchase": True,
        "createdDateTime": "2026.11.01",
        "recommendCount": 2,
        "profileDto": {"memberNickname": "LEAK닉", "memberNo": "LEAK1", "skinType": "건성"},
        "maskedWriterId": "LEAK***",
        "goodsDto": {"optionName": "50ml", "userId": "LEAK2"},
        "photoReviewList": [{"imageSequence": 1, "imagePath": "2026/11/01/a.png"}],
    }
    return OliveyoungCollector()._parse_review("A000000000001", item)


def _naver() -> Review:
    data = {
        "contents": [
            {
                "id": 201,
                "productNo": "6000252751",
                "reviewContent": BODY,
                "reviewScore": 5,
                "reviewServiceType": "SELLBLOG",
                "repurchase": True,
                "freeTrial": False,
                "createDate": "2026-11-01T10:00:00",
                "helpCount": 1,
                "writerId": "LEAK3",
                "maskedWriterId": "LEAK***",
                "writerMemberProfileImageUrl": "https://img/LEAK.jpg",
                "orderNo": "LEAK2026110100001",
                "reviewComments": [
                    {
                        "commentId": 9,
                        "commentContent": "LEAK님 감사합니다",
                        "unescapeCommentContent": "LEAK님 감사합니다",
                        "createDate": "2026-11-02",
                    }
                ],
            }
        ]
    }
    (review,) = parse_naver_reviews(data, "zinus:6000252751", limit=20)
    return review


def _kurly() -> Review:
    raw = {
        "no": 301,
        "type": "NORMAL",
        "contents": BODY,
        "contentsProductName": "상품",
        "registeredAt": "2026-11-01T10:00:00",
        "likeCount": 4,
        "ownerName": "LEAK동",
        "ownerGrade": "LEAK등급",
        "ownerType": "LEAK",
        "comments": [{"no": 7, "contents": "LEAK 고객님 감사합니다", "registeredAt": "2026-11-02"}],
    }
    return KurlyCollector()._parse_review(product_id="1001196970", raw_review=raw)


def _ohouse() -> Review:
    item = {
        "id": "401",
        "createdAt": "2026.11.01",
        "praiseCount": 5,
        "review": {"comment": BODY, "starAvg": 4.5},
        "writer": {"nickname": "LEAK닉", "id": "LEAK4"},
        "user": {"profileImageUrl": "https://img/LEAK.jpg"},
        "productionInformation": {"explain": "화이트"},
        "card": {"imageUrl": "https://img/card.jpg"},
    }
    return OhouseCollector()._parse_review(item, "123")


def _musinsa() -> Review:
    item = {
        "no": 501,
        "content": BODY,
        "grade": "5",
        "type": "STYLE",
        "createDate": "2026-11-01T10:00:00",
        "goodsOption": "M",
        "likeCount": 3,
        "userProfileInfo": {"userNickName": "LEAK닉", "userImage": "https://img/LEAK.jpg"},
        "userId": "LEAK5",
        "images": None,
    }
    return parse_musinsa_review(item, "7217502")


def _ably() -> Review:
    item = {
        "sno": 601,
        "contents": BODY,
        "goods_option": "블랙 / M",
        "eval_values": {"size": "정사이즈"},
        "user_name": "LEAK희",
        "profile_image": "https://img/LEAK.jpg",
        "images": ["https://img/1.jpg"],
    }
    return AblyCollector()._parse_review(item, "123")


PARSERS = {
    "oliveyoung": _oliveyoung,
    "naver": _naver,
    "kurly": _kurly,
    "ohouse": _ohouse,
    "musinsa": _musinsa,
    "ably": _ably,
}

BODY_FRAGMENTS = ("배송이 빨랐고", "마감도 깔끔해서", "재구매 의사 있어요")


@pytest.mark.parametrize("platform", PARSERS)
def test_raw_payload_has_no_identity_or_review_text(platform):
    review = PARSERS[platform]()
    assert review is not None
    # 남길 것이 있는 응답이라 원본은 저장돼야 한다.
    assert review.raw_payload
    stored = json.dumps(review.raw_payload, ensure_ascii=False)
    assert MARKER not in stored
    assert all(fragment not in stored for fragment in BODY_FRAGMENTS)
