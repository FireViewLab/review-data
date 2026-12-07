"""deploy 워크플로: 서버가 직접 쓰는 파일이 매 배포마다 올라간다."""

import os
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "deploy.yml"


def _uploaded_files() -> set[str]:
    steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["deploy"]["steps"]
    sources = [
        step["with"]["source"]
        for step in steps
        if str(step.get("uses", "")).startswith("appleboy/scp-action")
    ]
    assert len(sources) == 1, "scp 단계가 하나여야 한다"
    return {item.strip() for item in sources[0].split(",") if item.strip()}


def test_deploy_uploads_compose_and_caddyfile():
    assert {"docker-compose.yml", "Caddyfile"} <= _uploaded_files()


def test_deploy_uploads_every_server_script():
    scripts = {f"scripts/{path.name}" for path in (ROOT / "scripts").glob("*.sh")}
    missing = scripts - _uploaded_files()
    assert scripts and not missing, f"배포 대상에 빠진 스크립트: {sorted(missing)}"


def test_uploaded_files_exist_and_scripts_are_executable():
    for name in _uploaded_files():
        path = ROOT / name
        assert path.is_file(), f"없는 파일을 올린다: {name}"
        if name.startswith("scripts/"):
            assert os.access(path, os.X_OK), f"서버 cron 이 실행할 수 없다: {name}"


def test_deploy_keeps_upload_paths():
    steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["deploy"]["steps"]
    scp = next(s for s in steps if str(s.get("uses", "")).startswith("appleboy/scp-action"))
    # scripts/ 를 벗겨 내면 서버 cron 이 부르는 ~/review-data/scripts/ 경로가 어긋난다.
    assert int(scp["with"].get("strip_components", 0)) == 0
    assert scp["with"]["target"] == "~/review-data"
