"""옥션 리뷰 원본: 작성자와 본문을 뺀 data 속성과 배지 문구만 남긴다."""

from review_data.collectors.auction.collector import _parse_review_page

REVIEW_LIST = """
<ul>
  <li class="list-item" data-review-seq="501" data-member-id="abc" data-is-photo="Y">
    <span class="text__writer">ab***</span>
    <span class="text__date">2026.11.01</span>
    <span class="text__badge">재구매</span>
    <div class="box__review-text"><span class="text">튼튼하고 좋아요</span></div>
    <div class="box__helpful"><span class="text__count">3</span></div>
  </li>
</ul>
"""


def test_raw_payload_keeps_badges_without_writer_or_body():
    (review,) = _parse_review_page(REVIEW_LIST, "auction", "A1")
    assert review.author == "ab***"
    assert review.raw_payload == {
        "attributes": {"data-review-seq": "501", "data-is-photo": "Y"},
        "labels": ["2026.11.01", "재구매", "3"],
    }
