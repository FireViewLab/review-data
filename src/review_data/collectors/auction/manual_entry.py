"""
옥션 수동 데이터 입력 도구.

옥션은 Cloudflare 봇 감지로 자동 수집이 막혀 있습니다(collector.py 상단 주석 참고).
그래서 브라우저로 직접 옥션에 들어가 보면서 상품/리뷰 정보를 손으로 입력하면
표준 스키마(Product/Review)로 검증한 뒤 다른 collector 와 같은 테이블에 저장합니다.
입력·저장 흐름은 review_data.core.manual_entry 에 있습니다.

    python -m review_data.collectors.auction.manual_entry products
    python -m review_data.collectors.auction.manual_entry reviews
"""

from review_data.core.manual_entry import ManualEntry, main

ENTRY = ManualEntry(platform="auction", product_id_hint="URL 의 itemno 값, 예: B277448994")

if __name__ == "__main__":
    main(ENTRY)
