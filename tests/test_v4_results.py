"""v4.0 클라이언트 응답 검증, 진행률, 서비스 상태."""

import httpx
import pytest

from review_data.core import v4_client
from review_data.core.settings import Settings
from review_data.worker.analysis_worker import run_once
from tests.test_analysis_pipeline import seed
from tests.v4_helpers import v4_response, v4_settings


def test_parse_rejects_wrong_ids_and_out_of_range_values():
    ok = {
        "model_version": "m",
        "policy_version": "p",
        "results": [
            {
                "review_id": "a",
                "text_probability": 0.1,
                "text_score": 90,
                "policy_index": 91.0,
                "level": "SAFE",
            }
        ],
    }
    assert v4_client.parse(ok, {"a"}).results[0].level == "SAFE"
    with pytest.raises(v4_client.V4Error):
        v4_client.parse(ok, {"a", "b"})
    bad = {**ok, "results": [{**ok["results"][0], "policy_index": 120}]}
    with pytest.raises(v4_client.V4Error):
        v4_client.parse(bad, {"a"})


async def test_analyze_sends_token_and_skips_blank_content():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["token"] = request.headers["X-Internal-Token"]
        body = request.read().decode()
        seen["body"] = body
        return httpx.Response(
            200,
            json={
                "model_version": "m",
                "policy_version": "p",
                "results": [
                    {
                        "review_id": "a",
                        "text_probability": 0.9,
                        "text_score": 10,
                        "policy_index": 20.0,
                        "level": "DANGER",
                    }
                ],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        response = await v4_client.analyze(
            "http://v4.invalid/v4/analyze",
            "secret",
            "kurly",
            "p",
            [{"review_id": "a", "content": "본문"}, {"review_id": "b", "content": " "}],
            client=client,
        )
    assert seen["token"] == "secret" and '"b"' not in seen["body"]
    assert response.results[0].level == "DANGER"


def test_v4_url_requires_token():
    with pytest.raises(ValueError):
        Settings(_env_file=None, v4_analyze_url="http://v4.invalid/v4/analyze")


async def test_progress_counts_filled_jobs_and_reports_service(session_factory, monkeypatch):
    from review_data.core.service import v4_status

    settings = v4_settings()
    await seed(session_factory, settings)

    async def fake_analyze(url, token, platform, product_id, reviews, **kwargs):
        return v4_response(reviews)

    def health(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/health"
        return httpx.Response(
            200, json={"model_version": "ptext-koelectra-v4.0", "policy_version": "text-first-v1"}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(health)) as client:
        async with session_factory() as s:
            before = await v4_status.v4_progress(s, settings, client)
        monkeypatch.setattr(v4_client, "analyze", fake_analyze)
        assert await run_once(session_factory, "w", settings=settings)
        async with session_factory() as s:
            after = await v4_status.v4_progress(s, settings, client)
    assert before["target_jobs"] == 0
    assert after["target_jobs"] == 1 and after["filled_jobs"] == 1 and after["filled_15m"] == 1
    assert after["service"] == {
        "state": "ok",
        "model_version": "ptext-koelectra-v4.0",
        "policy_version": "text-first-v1",
    }


async def test_service_health_reports_unreachable():
    from review_data.core.service import v4_status

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    async with httpx.AsyncClient(transport=httpx.MockTransport(down)) as client:
        assert (await v4_status.service_health(v4_settings(), client)) == {"state": "unreachable"}
    # 분석을 끄고 주소를 비우면 확인하지 않는다.
    assert (await v4_status.service_health(Settings(_env_file=None))) == {"state": "disabled"}
