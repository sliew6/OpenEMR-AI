"""OIDC / SMART-on-FHIR Authorization Code + PKCE, server-side sessions, CSRF, roles, rate limits
(SRS-MVP-SEC-001..004, 013, 014)."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import secrets
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt

from config import Settings
from openemr import HttpFactory

COOKIE_NAME = "cds_sid"
PENDING_TTL = 600


class AuthError(Exception):
    pass


@dataclass
class Session:
    sid: str
    user_id: str
    display_name: str
    role: str
    access_class: str
    access_token: str
    refresh_token: str | None
    token_expires_at: float          # wall-clock seconds
    csrf: str
    created_at: float
    last_seen: float
    hard_expiry: float               # min(absolute lifetime, refreshable token lifetime)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)


class SessionStore:
    """In-memory, server-side. Tokens never leave the server. A restart ends all sessions (re-login)."""

    def __init__(self, settings: Settings, clock=time.time) -> None:
        self.s, self.clock = settings, clock
        self._sessions: dict[str, Session] = {}

    def create(self, *, user_id: str, display_name: str, access_token: str, refresh_token: str | None,
               expires_in: int) -> Session:
        now = self.clock()
        if len(self._sessions) > 100:
            expired = [
                sid for sid, s in self._sessions.items()
                if now > s.hard_expiry or now - s.last_seen > self.s.session_idle_minutes * 60
            ]
            for sid in expired:
                self._sessions.pop(sid, None)
        role = self.s.role_for(user_id)
        absolute = now + self.s.session_absolute_hours * 3600
        # Session may not outlive the delegated token unless it can be refreshed.
        hard = absolute if refresh_token else min(absolute, now + expires_in)
        sess = Session(
            sid=secrets.token_urlsafe(32), user_id=user_id, display_name=display_name, role=role,
            access_class=self.s.access_class_for(role), access_token=access_token, refresh_token=refresh_token,
            token_expires_at=now + expires_in, csrf=secrets.token_urlsafe(24), created_at=now, last_seen=now,
            hard_expiry=hard,
        )
        self._sessions[sess.sid] = sess
        return sess

    def get(self, sid: str | None) -> Session | None:
        if not sid:
            return None
        sess = self._sessions.get(sid)
        if not sess:
            return None
        now = self.clock()
        if now > sess.hard_expiry or now - sess.last_seen > self.s.session_idle_minutes * 60:
            self._sessions.pop(sid, None)
            return None
        sess.last_seen = now
        return sess

    def delete(self, sid: str | None) -> None:
        if sid:
            self._sessions.pop(sid, None)

    def __len__(self) -> int:
        return len(self._sessions)


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


class OidcClient:
    def __init__(self, settings: Settings, http_factory: HttpFactory) -> None:
        self.s, self.http_factory = settings, http_factory
        self._meta: dict[str, Any] | None = None
        self._jwks: tuple[float, dict[str, Any]] | None = None
        self._pending: dict[str, tuple[str, str, float]] = {}

    async def _discover(self) -> dict[str, Any]:
        if self._meta:
            return self._meta
        base = f"{self.s.openemr_base_url}/oauth2/default"
        meta: dict[str, Any] = {}
        try:
            async with self.http_factory(10.0) as client:
                resp = await client.get(f"{base}/.well-known/openid-configuration")
                if resp.status_code == 200:
                    meta = resp.json()
        except (httpx.HTTPError, ValueError):
            meta = {}
        meta.setdefault("issuer", self.s.oidc_issuer or base)
        meta.setdefault("authorization_endpoint", f"{base}/authorize")
        meta.setdefault("token_endpoint", f"{base}/token")
        meta.setdefault("jwks_uri", f"{base}/jwks")
        if self.s.oidc_issuer:
            meta["issuer"] = self.s.oidc_issuer
        self._meta = meta
        return meta

    async def login_url(self) -> str:
        meta = await self._discover()
        now = time.time()
        self._pending = {k: v for k, v in self._pending.items() if now - v[2] < PENDING_TTL}
        state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        verifier = _b64url(secrets.token_bytes(48))
        self._pending[state] = (verifier, nonce, now)
        challenge = _b64url(hashlib.sha256(verifier.encode()).digest())
        params = {
            "response_type": "code", "client_id": self.s.oidc_client_id, "redirect_uri": self.s.oidc_redirect_uri,
            "scope": self.s.openemr_scopes, "state": state, "nonce": nonce,
            "code_challenge": challenge, "code_challenge_method": "S256",
        }
        return f"{meta['authorization_endpoint']}?{urlencode(params)}"

    async def _token_request(self, data: dict[str, str]) -> dict[str, Any]:
        meta = await self._discover()
        data = {**data, "client_id": self.s.oidc_client_id, "client_secret": self.s.oidc_client_secret}
        try:
            async with self.http_factory(15.0) as client:
                resp = await client.post(meta["token_endpoint"], data=data,
                                         headers={"Content-Type": "application/x-www-form-urlencoded"})
        except httpx.HTTPError as exc:
            raise AuthError("identity provider unreachable") from exc
        if resp.status_code != 200:
            raise AuthError("token request rejected")
        try:
            return resp.json()
        except ValueError as exc:
            raise AuthError("invalid token response") from exc

    async def _jwks_keys(self, force: bool = False) -> dict[str, Any]:
        now = time.time()
        if self._jwks and not force and now - self._jwks[0] < 600:
            return self._jwks[1]
        meta = await self._discover()
        try:
            async with self.http_factory(10.0) as client:
                resp = await client.get(meta["jwks_uri"])
            resp.raise_for_status()
            jwks = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise AuthError("JWKS unavailable") from exc
        self._jwks = (now, jwks)
        return jwks

    async def verify_id_token(self, id_token: str, nonce: str) -> dict[str, Any]:
        meta = await self._discover()
        try:
            header = jwt.get_unverified_header(id_token)
        except jwt.PyJWTError as exc:
            raise AuthError("malformed id_token") from exc
        if header.get("alg") not in ("RS256", "RS384", "RS512", "ES256"):
            raise AuthError("unsupported id_token algorithm")
        for force in (False, True):
            jwks = await self._jwks_keys(force)
            match = [k for k in jwks.get("keys", []) if k.get("kid") == header.get("kid")] or (
                jwks.get("keys", []) if not header.get("kid") else [])
            if match:
                break
        else:
            raise AuthError("signing key not found")
        try:
            key = jwt.PyJWK(match[0]).key
            claims = jwt.decode(id_token, key, algorithms=[header["alg"]], audience=self.s.oidc_client_id,
                                issuer=meta["issuer"], options={"require": ["exp", "iss", "aud", "sub"]})
        except jwt.PyJWTError as exc:
            raise AuthError("id_token validation failed") from exc
        if claims.get("nonce") != nonce:
            raise AuthError("nonce mismatch")
        return claims

    async def complete_login(self, code: str, state: str, store: SessionStore) -> Session:
        pending = self._pending.pop(state, None)
        if not pending or time.time() - pending[2] > PENDING_TTL:
            raise AuthError("unknown or expired login state")
        verifier, nonce, _ = pending
        tokens = await self._token_request({
            "grant_type": "authorization_code", "code": code, "redirect_uri": self.s.oidc_redirect_uri,
            "code_verifier": verifier})
        if not tokens.get("access_token") or not tokens.get("id_token"):
            raise AuthError("token response incomplete (is the 'openid' scope enabled for the client?)")
        claims = await self.verify_id_token(tokens["id_token"], nonce)
        user_id = str(claims.get("preferred_username") or claims.get("sub"))
        name = str(claims.get("name") or claims.get("preferred_username") or user_id)
        return store.create(user_id=user_id, display_name=name, access_token=tokens["access_token"],
                            refresh_token=tokens.get("refresh_token"), expires_in=int(tokens.get("expires_in", 300)))

    async def ensure_token(self, sess: Session, store: SessionStore, force: bool = False) -> str:
        """Return a valid delegated access token, refreshing if needed. Failure ends the session."""
        async with sess.lock:
            if not force and time.time() < sess.token_expires_at - 30:
                return sess.access_token
            if not sess.refresh_token:
                store.delete(sess.sid)
                raise AuthError("token expired and cannot be refreshed")
            try:
                tokens = await self._token_request({"grant_type": "refresh_token", "refresh_token": sess.refresh_token})
            except AuthError:
                store.delete(sess.sid)
                raise
            if not tokens.get("access_token"):
                store.delete(sess.sid)
                raise AuthError("refresh failed")
            sess.access_token = tokens["access_token"]
            sess.refresh_token = tokens.get("refresh_token", sess.refresh_token)
            sess.token_expires_at = time.time() + int(tokens.get("expires_in", 300))
            return sess.access_token


class RateLimiter:
    """Sliding-window limiter (per key, per minute)."""

    def __init__(self, clock=time.monotonic) -> None:
        self.clock = clock
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str, limit: int) -> bool:
        now = self.clock()
        if len(self._hits) > 1000:
            stale = [k for k, q in self._hits.items() if not q or now - q[-1] > 60]
            for k in stale:
                self._hits.pop(k, None)
        dq = self._hits[key]
        while dq and now - dq[0] > 60:
            dq.popleft()
        if len(dq) >= limit:
            return False
        dq.append(now)
        return True
