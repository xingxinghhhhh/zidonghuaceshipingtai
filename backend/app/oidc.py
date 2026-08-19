"""Small, fail-closed OIDC adapter for the enterprise login boundary."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from dataclasses import dataclass
from typing import Any, cast
from urllib.parse import urlencode

import httpx
import jwt
from fastapi import HTTPException
from redis import Redis
from sqlalchemy import select
from sqlalchemy.orm import Session

from .auth import PLATFORM_ADMIN, PROJECT_ADMIN, TESTER, VIEWER, create_session
from .config import Settings, get_settings
from .models import ProjectMember, User

STATE_TTL_SECONDS = 300
ALLOWED_ALGORITHMS = {"RS256", "RS384", "RS512", "ES256", "ES384", "ES512"}
_DISCOVERY_CACHE: dict[str, tuple[float, OIDCDiscovery]] = {}
_JWKS_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}


class OIDCError(ValueError):
    """An OIDC response or configuration failed validation."""


@dataclass(frozen=True)
class OIDCDiscovery:
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    end_session_endpoint: str | None


def _settings(settings: Settings | None = None) -> Settings:
    return settings or get_settings()


def auth_mode(settings: Settings | None = None) -> str:
    value = _settings(settings).auth_mode.strip().lower()
    return value if value in {"local", "oidc"} else "invalid"


def local_login_allowed(username: str, settings: Settings | None = None) -> bool:
    current = _settings(settings)
    if auth_mode(current) == "local":
        return True
    return bool(current.break_glass_enabled and current.break_glass_username and username == current.break_glass_username)


def _require_oidc(settings: Settings) -> tuple[str, str, str, str, str]:
    values = (
        settings.oidc_issuer_url,
        settings.oidc_client_id,
        settings.oidc_client_secret,
        settings.oidc_allowed_audience,
        settings.oidc_redirect_uri,
    )
    if any(value is None or not value.strip() for value in values):
        raise OIDCError("OIDC configuration is incomplete")
    return (values[0], values[1], values[2], values[3], values[4])  # type: ignore[return-value]


def _redis(settings: Settings) -> Redis:
    return Redis.from_url(settings.celery_broker_url, decode_responses=True, socket_connect_timeout=1, socket_timeout=2)


def _state_key(state: str) -> str:
    return f"testops:oidc:state:{state}"


def _b64(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _http(settings: Settings) -> httpx.Client:
    return httpx.Client(timeout=settings.oidc_discovery_timeout_seconds, follow_redirects=False)


def _issuer_url(settings: Settings) -> str:
    issuer, *_ = _require_oidc(settings)
    return issuer.rstrip("/")


def discover(settings: Settings | None = None) -> OIDCDiscovery:
    current = _settings(settings)
    issuer = _issuer_url(current)
    cached = _DISCOVERY_CACHE.get(issuer)
    if cached is not None and cached[0] > time.monotonic():
        return cached[1]
    try:
        with _http(current) as client:
            response = client.get(f"{issuer}/.well-known/openid-configuration")
            response.raise_for_status()
            document = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise OIDCError("OIDC provider discovery is unavailable") from exc
    if document.get("issuer", issuer).rstrip("/") != issuer:
        raise OIDCError("OIDC discovery issuer mismatch")
    required = [document.get("authorization_endpoint"), document.get("token_endpoint"), document.get("jwks_uri")]
    if any(not isinstance(item, str) or not item for item in required):
        raise OIDCError("OIDC discovery document is incomplete")
    result = OIDCDiscovery(
        authorization_endpoint=required[0],
        token_endpoint=required[1],
        jwks_uri=required[2],
        end_session_endpoint=document.get("end_session_endpoint"),
    )
    _DISCOVERY_CACHE[issuer] = (time.monotonic() + max(current.oidc_jwks_cache_seconds, 1), result)
    return result


def start_login(settings: Settings | None = None) -> str:
    current = _settings(settings)
    if auth_mode(current) != "oidc":
        raise OIDCError("OIDC login is not enabled")
    issuer, client_id, _secret, _audience, redirect_uri = _require_oidc(current)
    discovery = discover(current)
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    verifier = _b64(secrets.token_bytes(48))
    challenge = _b64(hashlib.sha256(verifier.encode("ascii")).digest())
    payload = {"nonce": nonce, "verifier": verifier, "redirect_uri": redirect_uri}
    try:
        client = _redis(current)
        client.set(_state_key(state), json.dumps(payload, separators=(",", ":")), ex=STATE_TTL_SECONDS, nx=True)
        client.close()
    except Exception as exc:
        raise OIDCError("OIDC login state store is unavailable") from exc
    query = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": current.oidc_scope,
        "state": state,
        "nonce": nonce,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    del issuer
    return f"{discovery.authorization_endpoint}?{urlencode(query)}"


def _take_state(state: str, settings: Settings) -> dict[str, str]:
    try:
        client = _redis(settings)
        raw = client.getdel(_state_key(state))
        client.close()
    except Exception as exc:
        raise OIDCError("OIDC login state store is unavailable") from exc
    if not raw:
        raise OIDCError("OIDC state is missing or expired")
    try:
        value = json.loads(cast(str, raw))
    except json.JSONDecodeError as exc:
        raise OIDCError("OIDC state is invalid") from exc
    if not isinstance(value, dict) or not all(isinstance(value.get(key), str) for key in ("nonce", "verifier", "redirect_uri")):
        raise OIDCError("OIDC state is invalid")
    return value


def _jwks(discovery: OIDCDiscovery, settings: Settings) -> list[dict[str, Any]]:
    cached = _JWKS_CACHE.get(discovery.jwks_uri)
    if cached is not None and cached[0] > time.monotonic():
        return cached[1]
    try:
        with _http(settings) as client:
            response = client.get(discovery.jwks_uri)
            response.raise_for_status()
            keys = response.json().get("keys")
    except (httpx.HTTPError, ValueError, AttributeError) as exc:
        raise OIDCError("OIDC signing keys are unavailable") from exc
    if not isinstance(keys, list) or not all(isinstance(key, dict) for key in keys):
        raise OIDCError("OIDC signing keys are invalid")
    _JWKS_CACHE[discovery.jwks_uri] = (time.monotonic() + max(settings.oidc_jwks_cache_seconds, 1), keys)
    return keys


def _verify_id_token(token: str, discovery: OIDCDiscovery, expected_nonce: str, settings: Settings) -> dict[str, Any]:
    try:
        header = jwt.get_unverified_header(token)
        algorithm = header.get("alg")
        kid = header.get("kid")
    except jwt.PyJWTError as exc:
        raise OIDCError("OIDC ID token header is invalid") from exc
    if algorithm not in ALLOWED_ALGORITHMS or not isinstance(kid, str):
        raise OIDCError("OIDC ID token algorithm or key is not allowed")
    keys = _jwks(discovery, settings)
    key_data = next((key for key in keys if key.get("kid") == kid), None)
    if key_data is None:
        _JWKS_CACHE.pop(discovery.jwks_uri, None)
        key_data = next((key for key in _jwks(discovery, settings) if key.get("kid") == kid), None)
    if key_data is None:
        raise OIDCError("OIDC signing key is unknown")
    try:
        signing_key = jwt.algorithms.get_default_algorithms()[algorithm].from_jwk(json.dumps(key_data))
        claims = jwt.decode(
            token,
            signing_key,
            algorithms=[algorithm],
            audience=settings.oidc_allowed_audience,
            issuer=_issuer_url(settings),
            options={"require": ["iss", "sub", "aud", "exp", "iat", "nonce"]},
            leeway=5,
        )
    except (jwt.PyJWTError, TypeError, ValueError) as exc:
        raise OIDCError("OIDC ID token validation failed") from exc
    if claims.get("nonce") != expected_nonce:
        raise OIDCError("OIDC nonce mismatch")
    if "nbf" in claims and not isinstance(claims["nbf"], (int, float)):
        raise OIDCError("OIDC nbf claim is invalid")
    if "azp" in claims and claims.get("azp") != settings.oidc_client_id:
        raise OIDCError("OIDC authorized party mismatch")
    if not isinstance(claims.get("sub"), str) or not claims["sub"]:
        raise OIDCError("OIDC subject is invalid")
    return dict(claims)


def _claim_values(claims: dict[str, Any], name: str) -> set[str]:
    value = claims.get(name)
    if isinstance(value, str):
        return {value}
    if isinstance(value, list):
        return {item for item in value if isinstance(item, str)}
    return set()


def _role_mapping(settings: Settings) -> dict[str, Any]:
    try:
        value = json.loads(settings.oidc_project_role_map or "{}")
    except json.JSONDecodeError as exc:
        raise OIDCError("OIDC_PROJECT_ROLE_MAP is invalid JSON") from exc
    if not isinstance(value, dict):
        raise OIDCError("OIDC_PROJECT_ROLE_MAP must be an object")
    return value


def sync_identity(db: Session, claims: dict[str, Any], settings: Settings | None = None) -> User:
    current = _settings(settings)
    issuer = _issuer_url(current)
    subject = str(claims["sub"])
    user = db.scalar(select(User).where(User.oidc_issuer == issuer, User.oidc_subject == subject))
    if user is None:
        username = f"oidc:{hashlib.sha256(f'{issuer}|{subject}'.encode()).hexdigest()[:32]}"
        user = User(username=username, password_hash=None, oidc_issuer=issuer, oidc_subject=subject, active=True)
        db.add(user)
        db.flush()
    if not user.active:
        raise HTTPException(status_code=401, detail="user account is disabled")
    mapping = _role_mapping(current)
    groups = _claim_values(claims, current.oidc_groups_claim)
    roles = _claim_values(claims, current.oidc_role_claim)
    platform_groups = {str(item) for item in mapping.get("platform_admin", []) if isinstance(item, str)}
    user.platform_role = PLATFORM_ADMIN if groups.intersection(platform_groups) or roles.intersection(platform_groups) else None
    project_rules = mapping.get("projects", {})
    if not isinstance(project_rules, dict):
        raise OIDCError("OIDC project role mapping is invalid")
    configured_projects = {str(project_id): rules for project_id, rules in project_rules.items()}
    for project_id, rules in configured_projects.items():
        if not isinstance(rules, dict):
            raise OIDCError("OIDC project role mapping is invalid")
        selected: str | None = None
        for role in (PROJECT_ADMIN, TESTER, VIEWER):
            allowed = {str(item) for item in rules.get(role, []) if isinstance(item, str)}
            if groups.intersection(allowed) or roles.intersection(allowed):
                selected = role
                break
        member = db.scalar(select(ProjectMember).where(ProjectMember.project_id == project_id, ProjectMember.user_id == user.id))
        if selected is None:
            if member is not None and member.assignment_source == "oidc":
                db.delete(member)
        elif member is None:
            db.add(ProjectMember(project_id=project_id, user_id=user.id, role=selected, assignment_source="oidc"))
        elif member.assignment_source == "oidc":
            member.role = selected
    return user


def complete_login(db: Session, code: str, state: str, settings: Settings | None = None) -> tuple[User, Any, str, str]:
    current = _settings(settings)
    _issuer, client_id, client_secret, _audience, redirect_uri = _require_oidc(current)
    state_data = _take_state(state, current)
    if state_data["redirect_uri"] != redirect_uri:
        raise OIDCError("OIDC redirect URI mismatch")
    discovery = discover(current)
    try:
        with _http(current) as client:
            response = client.post(
                discovery.token_endpoint,
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": redirect_uri,
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "code_verifier": state_data["verifier"],
                },
            )
            response.raise_for_status()
            token_response = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise OIDCError("OIDC authorization code exchange failed") from exc
    id_token = token_response.get("id_token") if isinstance(token_response, dict) else None
    if not isinstance(id_token, str) or not id_token:
        raise OIDCError("OIDC provider did not return an ID token")
    claims = _verify_id_token(id_token, discovery, state_data["nonce"], current)
    user = sync_identity(db, claims, current)
    session, raw_token, raw_csrf = create_session(db, user)
    db.commit()
    return user, session, raw_token, raw_csrf


def ensure_release_oidc(settings: Settings | None = None) -> None:
    current = _settings(settings)
    if auth_mode(current) != "oidc":
        raise OIDCError("AUTH_MODE must be oidc")
    _require_oidc(current)
    if not current.oidc_post_logout_redirect_uri or not current.oidc_role_claim or not current.oidc_groups_claim:
        raise OIDCError("OIDC redirect and claim configuration is incomplete")
    _role_mapping(current)
