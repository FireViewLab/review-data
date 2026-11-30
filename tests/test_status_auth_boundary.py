"""운영 화면(/status)의 상태 변경 API 인증 경계."""

import importlib

from fastapi.testclient import TestClient

from review_data.api import status
from review_data.core.settings import Settings, get_settings

module = importlib.import_module("review_data.api.app")

# 로그인·로그아웃은 세션을 만드는 곳이고, 노드 지표는 AI 내부 토큰으로 따로 인증한다.
SEPARATE = {"/status/login", "/status/logout", "/status/node-metrics"}


def _mutating_paths():
    # 앱에 붙은 /status 라우터에서 읽는다. 새 API를 추가하면 자동으로 검사 대상이 된다.
    return sorted(
        route.path
        for route in status.router.routes
        if "POST" in (getattr(route, "methods", None) or set())
    )


def _settings(monkeypatch, **extra):
    settings = Settings(
        _env_file=None,
        database_url=get_settings().database_url,
        internal_token="data-only-secret",
        **extra,
    )
    monkeypatch.setattr(module, "get_settings", lambda: settings)
    monkeypatch.setattr(status, "get_settings", lambda: settings)
    return settings


def test_every_status_post_requires_login(engine, monkeypatch):
    _settings(monkeypatch)
    paths = [p for p in _mutating_paths() if p not in SEPARATE]
    # 경로 매개변수가 있는 API는 실제 값으로 채워 부른다.
    concrete = [p.replace("{target}", "analysis").replace("{action}", "pause") for p in paths]
    assert len(concrete) >= 5
    with TestClient(module.app) as client:
        for path in concrete:
            response = client.post(path, json={})
            assert response.status_code == 401, (path, response.status_code)


def test_node_metrics_rejects_dashboard_token(engine, monkeypatch):
    _settings(monkeypatch, ai_internal_token="node-secret")
    body = {"node_id": "pc"}
    with TestClient(module.app) as client:
        # 대시보드 로그인 토큰으로는 노드 지표를 보낼 수 없다.
        dashboard = {"X-Internal-Token": "data-only-secret"}
        assert client.post("/status/node-metrics", json=body, headers=dashboard).status_code == 401
        assert client.post("/status/node-metrics", json=body).status_code == 401
        ok = client.post(
            "/status/node-metrics", json=body, headers={"X-Internal-Token": "node-secret"}
        )
        assert ok.status_code == 200, ok.text
