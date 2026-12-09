"""
쿠팡 수동 데이터 입력 도구.

쿠팡 웹은 Akamai 차단으로 상세·리뷰 자동 수집이 막혀 있습니다(collector.py 상단 주석 참고).
그래서 브라우저로 직접 쿠팡에 들어가 보면서 상품/리뷰 정보를 손으로 입력하면
표준 스키마(Product/Review)로 검증한 뒤 다른 collector 와 같은 테이블에 저장합니다.
입력·저장 흐름은 review_data.core.manual_entry 에 있습니다.

    python -m review_data.collectors.coupang.manual_entry products
    python -m review_data.collectors.coupang.manual_entry reviews
"""

from review_data.core.manual_entry import ManualEntry, main

ENTRY = ManualEntry(
    platform="coupang",
    product_id_hint="URL 의 /vp/products/<숫자> 값, 예: 7334792436",
)

if __name__ == "__main__":
    main(ENTRY)
