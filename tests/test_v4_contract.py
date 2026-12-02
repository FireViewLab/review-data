"""Data↔AI v4 계약 v2.1: 공용 예시 파일로 요청·응답·오류를 확인한다.

예시 파일은 tests/fixtures/v4_contract.json이다.

AI 서버 저장소도 같은 예시 파일로 응답을 확인한다. 한쪽만 바뀌면 양쪽 테스트 중 하나가 깨진다.
"""

import copy
import json
from pathlib import Path

import httpx
import pytest

from review_data.core import v4_client

CONTRACT = json.loads((Path(__file__).parent / "fixtures" / "v4_contract.json").read_text())
REQUEST, RESPONSE = CONTRACT["request"], CONTRACT["response"]
IDS = {r["review_id"] for r in REQUEST["reviews"]}


async def _call(handler, reviews=None):
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        return await v4_client.analyze(
            "http://ai.invalid" + CONTRACT["endpoint"]["path"],
            "token",
            REQUEST["platform"],
            REQUEST["product_id"],
            reviews or REQUEST["reviews"],
            client=client,
        )


async def test_request_matches_contract_and_drops_other_fields():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"], seen["path"] = request.method, request.url.path
        seen["token"] = request.headers.get(CONTRACT["endpoint"]["auth_header"])
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=RESPONSE)

    # 저장된 입력에는 별점·작성일 등이 더 있다. 계약에 없는 필드는 보내지 않는다.
    extra = [
        {**r, "rating": 5, "written_at": "2026-12-01", "image_count": 0} for r in REQUEST["reviews"]
    ]
    response = await _call(handler, extra)
    assert (seen["method"], seen["path"]) == ("POST", CONTRACT["endpoint"]["path"])
    assert seen["token"] == "token" and seen["body"] == REQUEST
    assert {r.review_id for r in response.results} == IDS
    assert (response.model_version, response.policy_version) == (
        RESPONSE["model_version"],
        RESPONSE["policy_version"],
    )


def test_example_response_follows_level_bands():
    for r in RESPONSE["results"]:
        low, high = CONTRACT["level_bands"][r["level"]]
        assert low <= r["policy_index"] <= high
        assert abs(r["text_score"] - (1 - r["text_probability"]) * 100) <= 1.5
    assert v4_client.LEVEL_BANDS == {
        k: tuple(map(float, v)) for k, v in CONTRACT["level_bands"].items()
    }
    assert v4_client.SCORE_TOLERANCE == CONTRACT["text_score_tolerance"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("level", "SAFE"),  # 지수 20.1은 DANGER 구간이다.
        ("policy_index", 39.5),  # 구간 사이 값은 나오지 않는다.
        ("text_score", 40),  # 확률 0.93이면 점수는 7 근처다.
    ],
)
def test_parse_rejects_contract_violations(field, value):
    broken = copy.deepcopy(RESPONSE)
    broken["results"][2][field] = value
    with pytest.raises(v4_client.V4Error):
        v4_client.parse(broken, IDS)


@pytest.mark.parametrize("error", CONTRACT["errors"], ids=lambda e: str(e["status"]))
async def test_error_statuses_follow_contract(error):
    def handler(request):
        return httpx.Response(error["status"], json={"detail": "x"})

    with pytest.raises(v4_client.V4Error) as caught:
        await _call(handler)
    assert caught.value.kind == "http" and caught.value.retryable is error["retryable"]
