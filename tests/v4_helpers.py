"""v4 테스트 공용 도우미: 목표 설정과 가짜 v4 응답."""

from review_data.core import v4_client
from tests.test_analysis_pipeline import config

MODEL, POLICY = "ptext-koelectra-v4.0", "text-first-v1"


def v4_settings(**extra):
    return config(
        ai_contract_version="v4",
        ai_model_version=MODEL,
        ai_policy_version=POLICY,
        v4_analyze_url="http://v4.invalid/v4/analyze",
        v4_internal_token="secret",
        **extra,
    )


def v4_response(reviews, level="WARN"):
    """본문이 있는 리뷰마다 같은 값을 돌려주는 가짜 v4 응답."""
    return v4_client.V4Response(
        MODEL,
        POLICY,
        [
            v4_client.V4Result(r["review_id"], 0.42, 58, 61.2, level)
            for r in reviews
            if r.get("content")
        ],
    )
