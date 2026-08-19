"""Exercise the OIDC flow through API, Redis and a dedicated test provider."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from e2e.release_deployment_compose_smoke import (
    RUNTIME_ROOT,
    _free_port,
    _port,
    _release_values,
    _run,
    _wait_status,
    _write_env,
)

BASE_COMPOSE = ROOT / "docker-compose.yml"
RELEASE_COMPOSE = ROOT / "infra" / "docker-compose.release.yml"
OIDC_COMPOSE = ROOT / "infra" / "docker-compose.oidc-test.yml"


def main() -> None:
    stamp = uuid4().hex
    project = f"testops-oidc-{stamp[:12]}"
    RUNTIME_ROOT.mkdir(parents=True, exist_ok=True)
    work_dir = Path(tempfile.mkdtemp(prefix="testops-oidc-", dir=RUNTIME_ROOT))
    env_file = work_dir / "oidc.env"
    values = _release_values(project)
    values.update(
        {
            "OIDC_PROVIDER_PORT": str(_free_port()),
            "WEB_ORIGIN": f"http://127.0.0.1:{values['WEB_PORT']}",
            "AUTH_MODE": "oidc",
            "OIDC_ISSUER_URL": "http://oidc-provider:8081",
            "OIDC_CLIENT_ID": "testops",
            "OIDC_CLIENT_SECRET": f"oidc-{stamp}",
            "OIDC_ALLOWED_AUDIENCE": "testops",
            "OIDC_REDIRECT_URI": f"http://127.0.0.1:{values['WEB_PORT']}/api/v1/auth/oidc/callback",
            "OIDC_POST_LOGOUT_REDIRECT_URI": f"http://127.0.0.1:{values['WEB_PORT']}/login",
            "OIDC_ROLE_CLAIM": "roles",
            "OIDC_GROUPS_CLAIM": "groups",
            "OIDC_PROJECT_ROLE_MAP": "{}",
            "OIDC_SCOPE": "openid profile email",
            "OIDC_DISCOVERY_TIMEOUT_SECONDS": "5",
            "OIDC_JWKS_CACHE_SECONDS": "30",
            "OIDC_ALLOW_INSECURE_HTTP": "true",
            "BREAK_GLASS_ENABLED": "false",
            "BREAK_GLASS_USERNAME": "",
        }
    )
    _write_env(env_file, values)
    compose = ["docker", "compose", "-p", project, "--env-file", str(env_file), "-f", str(BASE_COMPOSE), "-f", str(RELEASE_COMPOSE), "-f", str(OIDC_COMPOSE)]
    env = os.environ.copy()
    env.update(values)
    api_url = ""
    try:
        _run([*compose, "config", "--quiet"], env=env)
        _run([*compose, "build", "api", "worker", "web", "oidc-provider"], env=env)
        _run([*compose, "up", "-d"], env=env)
        api_port = _port(project, env_file, "api", 8000)
        provider_port = _port(project, env_file, "oidc-provider", 8081)
        api_url = f"http://127.0.0.1:{api_port}"
        _wait_status(f"{api_url}/readyz")
        _wait_status(f"http://127.0.0.1:{provider_port}/healthz")
        with httpx.Client(base_url=api_url, timeout=15, follow_redirects=False) as client:
            start = client.get("/api/v1/auth/oidc/start")
            if start.status_code != 307:
                raise AssertionError(f"OIDC start did not return a redirect: {start.status_code} {start.text}")
            location = start.headers["location"]
            parsed = urlparse(location)
            provider_location = f"http://127.0.0.1:{provider_port}{parsed.path}?{parsed.query}"
            authorize = client.get(provider_location)
            if authorize.status_code != 302:
                raise AssertionError("synthetic provider authorize failed")
            callback_location = urlparse(authorize.headers["location"])
            callback_url = callback_location._replace(netloc=f"127.0.0.1:{api_port}").geturl()
            callback = client.get(callback_url)
            if callback.status_code != 303:
                raise AssertionError("OIDC callback did not establish a session")
            session = callback.cookies.get("testops_session")
            csrf = callback.cookies.get("testops_csrf")
            if not session or not csrf:
                raise AssertionError("OIDC callback did not set session cookies")
            client.cookies.set("testops_session", session)
            client.cookies.set("testops_csrf", csrf)
            me = client.get("/api/v1/auth/me")
            if me.status_code != 200 or not me.json()["username"].startswith("oidc:"):
                raise AssertionError("OIDC session identity was not mapped")
            replay = client.get(callback_url)
            if replay.status_code == 303:
                raise AssertionError("OIDC callback state was replayable")
        print(json.dumps({"status": "passed", "config_contract": "pass", "provider_discovery": "pass", "pkce_state_nonce": "pass", "oidc_session": "pass", "replay_rejected": "pass"}, ensure_ascii=False))
    finally:
        _run([*compose, "down", "-v", "--remove-orphans"], env=env, check=False)
        shutil.rmtree(work_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
