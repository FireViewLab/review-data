"""수집기별 원본 정제 회귀 테스트.

플랫폼마다 운영 응답 모양을 본뜬 합성 리뷰를 수집기 파서에 넣고, 저장될 원본(raw_payload)에
작성자 정보·리뷰 본문·답글 본문이 남지 않는지 본다. 식별 값은 모두 LEAK 를 넣어 두어
원본 어디에든 남으면 바로 드러나게 했다. 공통 정제 규칙 자체는 test_raw_payload.py 가 본다.
"""

import json

import pytest
from bs4 import BeautifulSoup

from review_data.collectors.ably.collector import AblyCollector
from review_data.collectors.auction.collector import _parse_review_page as parse_auction_page
from review_data.collectors.elevenst.collector import ElevenstCollector
from review_data.collectors.gmarket.collector import GmarketCollector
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


# 본문은 짧은 태그로 나뉘어 있어 조각 하나하나가 배지 길이 안에 든다.
SPLIT_BODY = (
    "<span>배송이 빨랐고</span> <span>마감도 깔끔해서</span> <span>재구매 의사 있어요</span>"
)


def _elevenst() -> Review:
    html = f"""
    <li class="review_list_element" data-productno="123" data-contmapno="701">
      <span class="c_product_reviewer">LEAK01</span>
      <div class="c_product_review_cont"><span>평점 별 5점 중 4</span></div>
      <div class="cont_review_hide">{SPLIT_BODY}</div>
      <span class="date">2026.11.01</span><em>한달 사용</em>
    </li>
    """
    element = BeautifulSoup(html, "lxml").select_one("li")
    return ElevenstCollector()._parse_review("123", element)


def _gmarket() -> Review:
    html = f"""
    <table><tbody><tr data-review-type="premium">
      <td class="comment-content">
        <p class="comment-tit"><span>LEAK 제목</span></p>
        <span class="badge">프리미엄 상품평</span>
        <p class="con">{SPLIT_BODY}</p>
      </td>
      <td class="info"><dl class="writer-info">
        <dt>작성자 :</dt><dd><span>LEAK****</span></dd><dt>등록일 :</dt><dd>2026.11.01</dd>
      </dl></td>
    </tr></tbody></table>
    """
    (review,) = GmarketCollector()._parse_review_page("1", html)
    return review


def _auction() -> Review:
    html = f"""
    <ul><li class="list-item" data-review-seq="801" data-member-id="LEAK6" data-is-photo="Y">
      <span class="text__writer">LEAK***</span>
      <span class="text__badge">재구매</span>
      <div class="box__review-text"><span class="text">{SPLIT_BODY}</span></div>
    </li></ul>
    """
    (review,) = parse_auction_page(html, "auction", "A1")
    return review


PARSERS = {
    "oliveyoung": _oliveyoung,
    "naver": _naver,
    "kurly": _kurly,
    "ohouse": _ohouse,
    "musinsa": _musinsa,
    "ably": _ably,
    "elevenst": _elevenst,
    "gmarket": _gmarket,
    "auction": _auction,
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
