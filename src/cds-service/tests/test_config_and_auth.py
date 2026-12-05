import time
from urllib.parse import parse_qs, urlsplit

import httpx
import jwt
import pytest

from config import ConfigError, Settings, check_embedding_cache, load_settings, validate_settings
from conftest import Env, make_settings

GOOD = {"OIDC_CLIENT_ID": "real-id", "OIDC_CLIENT_SECRET": "real-secret", "OPENEMR_BASE_URL": "https://emr.clinic.lan",
        "APP_ENV": "prod"}


def v(env_over=None, **kw):
    e = {**GOOD, **(env_over or {})}
    return validate_settings(load_settings(e), **kw)


# ── SRS-MVP-SEC-005/007/008, CDS-001, OPS-005 ──
@pytest.mark.parametrize("over,needle", [
    ({"OIDC_CLIENT_ID": "YOUR_ID"}, "placeholders"),
    ({"OIDC_CLIENT_SECRET": "pass"}, "placeholders"),
    ({"OPENEMR_SCOPES": "openid user/*.*"}, "not allowed"),
    ({"OPENEMR_SCOPES": "openid user/Patient.write"}, "not allowed"),
    ({"OPENEMR_SCOPES": "openid system/*.*"}, "not allowed"),
    ({"CORS_ORIGINS": "*"}, "explicit list"),
    ({"CDS_ENABLED": "true"}, "CDS Hooks service is unavailable"),
    ({"DEV_INSECURE_TLS": "true"}, "only permitted with APP_ENV=dev"),
    ({"OPENEMR_BASE_URL": "http://emr.clinic.lan"}, "https in production"),
    ({"COOKIE_SECURE": "false"}, "only permitted with APP_ENV=dev"),
    ({"LLM_BASE_URL": "http://llm.example.com:1234/v1"}, "rejected"),
    ({"MAX_CONCURRENT_LLM": "0"}, "MAX_CONCURRENT_LLM"),
    ({"ACCESS_CLASS_MAP": "Support:Bad Class"}, "Access class"),
])
def test_startup_refuses_bad_config(over, needle):
    with pytest.raises(ConfigError) as exc:
        v(over)
    assert needle in str(exc.value)


def test_good_config_and_loopback_llm_ok():
    assert v() == []
    assert v({"LLM_BASE_URL": "http://127.0.0.1:1234/v1"}) == []


def test_plaintext_llm_allowlist_requires_private_resolution():
    over = {"LLM_BASE_URL": "http://host.docker.internal:1234/v1", "LLM_ALLOWED_PLAINTEXT_HOSTS": "host.docker.internal"}
    assert "allowlisted" in v(over, resolver=lambda h: True)[0]
    with pytest.raises(ConfigError, match="does not resolve"):
        v(over, resolver=lambda h: False)


def test_dev_insecure_tls_only_with_dev_and_warns():
    w = validate_settings(load_settings({**GOOD, "APP_ENV": "dev", "DEV_INSECURE_TLS": "true"}))
    assert any("DISABLED" in x for x in w)
    s = load_settings({**GOOD, "APP_ENV": "dev", "DEV_INSECURE_TLS": "true"})
    assert s.tls_verify is False
    assert load_settings(GOOD).tls_verify is True
    assert load_settings({**GOOD, "OPENEMR_CA_BUNDLE": "/ca.pem"}).tls_verify == "/ca.pem"


def test_prod_requires_precached_embedding_model(tmp_path):
    s = Settings(app_env="prod", fastembed_cache_dir=tmp_path / "empty")
    with pytest.raises(ConfigError, match="FASTEMBED_CACHE_DIR"):
        check_embedding_cache(s)
    (tmp_path / "empty").mkdir()
    (tmp_path / "empty" / "model").write_text("x")
    check_embedding_cache(s)


def test_create_app_fails_fast_on_cds(tmp_path):
    from main import create_app
    with pytest.raises(ConfigError, match="CDS"):
        create_app(make_settings(tmp_path, cds_enabled=True))


# ── SRS-MVP-CDS-001 ──
async def test_cds_routes_not_mounted(env):
    c = env.client()
    for path in ("/cds-services", "/cds-services/ai-patient-brief"):
        assert (await c.get(path)).status_code == 404
    assert (await c.post("/cds-services/ai-patient-brief", json={})).status_code == 404


# ── SRS-MVP-SEC-001 ──
async def test_api_requires_session_but_live_is_public(env):
    c = env.client()
    assert (await c.get("/health/live")).json() == {"status": "ok"}
    for path in ("/api/me", "/api/health", "/api/patients", "/api/patients/p1/summary", "/api/admin/audit"):
        assert (await c.get(path)).status_code == 401, path
    r = await c.get("/")
    assert r.status_code == 302 and r.headers["location"] == "/auth/login"
    assert (await c.post("/api/chat", json={"message": "x"})).status_code == 401


# ── SRS-MVP-SEC-002: PKCE + id_token validation + cookie flags ──
async def test_login_uses_pkce_and_sets_secure_cookie(env):
    c = env.client()
    r = await c.get("/auth/login")
    q = parse_qs(urlsplit(r.headers["location"]).query)
    assert q["code_challenge_method"] == ["S256"] and q["response_type"] == ["code"]
    assert "offline_access" in q["scope"][0] and "user/*.*" not in q["scope"][0]
    code, state = env.emr.issue_code("alice", r.headers["location"])
    r = await c.get("/auth/callback", params={"code": code, "state": state})
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=lax" in cookie
    assert (await c.get("/api/me")).json()["role"] == "Admin"


async def test_tokens_never_reach_browser(env):
    c = await env.login("alice")
    sess = next(iter(env.app.state.sessions._sessions.values()))
    blob = (await c.get("/api/me")).text + str(dict(c.cookies))
    assert sess.access_token not in blob and sess.refresh_token not in blob


async def test_bad_state_and_code_reuse_rejected(env):
    c = env.client()
    r = await c.get("/auth/login")
    code, state = env.emr.issue_code("alice", r.headers["location"])
    assert (await c.get("/auth/callback", params={"code": code, "state": "nope"})).status_code == 401
    r2 = await c.get("/auth/callback", params={"code": code, "state": state})
    assert r2.status_code == 302
    c2 = env.client()
    assert (await c2.get("/auth/callback", params={"code": code, "state": state})).status_code == 401  # state is single-use


async def test_id_token_validation_failures(env):
    for mutate in ("aud", "iss", "nonce", "sig"):
        e = Env(env.settings.data_dir.parent / mutate)
        c = e.client()
        r = await c.get("/auth/login")
        if mutate == "aud":
            e.emr.bad_aud = True
        orig = e.emr.make_id_token

        def patched(user, nonce, _o=orig, _m=mutate, **kw):
            if _m == "iss":
                return _o(user, nonce, iss="https://evil.example/oauth2/default")
            if _m == "nonce":
                return _o(user, "different-nonce")
            if _m == "sig":
                other = __import__("cryptography.hazmat.primitives.asymmetric.rsa", fromlist=["x"]).generate_private_key(65537, 2048)
                return jwt.encode({"iss": f"https://emr.test/oauth2/default", "aud": "cds-test-client", "sub": user,
                                   "nonce": nonce, "exp": int(time.time()) + 60}, other, algorithm="RS256", headers={"kid": "test-key"})
            return _o(user, nonce)
        e.emr.make_id_token = patched
        code, state = e.emr.issue_code("alice", r.headers["location"])
        r = await c.get("/auth/callback", params={"code": code, "state": state})
        assert r.status_code == 401, mutate
        assert (await c.get("/api/me")).status_code == 401


async def test_pkce_verifier_is_checked_by_idp(env):
    c = env.client()
    r = await c.get("/auth/login")
    code, state = env.emr.issue_code("alice", r.headers["location"])
    env.emr.codes[code]["challenge"] = "tampered"
    assert (await c.get("/auth/callback", params={"code": code, "state": state})).status_code == 401


# ── SRS-MVP-SEC-013: CSRF ──
async def test_csrf_required_on_post_and_delete(env):
    c = await env.login("alice")
    token = c.headers.pop("X-CSRF-Token")
    assert (await c.post("/api/patients/p1/sync")).status_code == 403
    assert (await c.delete("/api/patients/p1/rag")).status_code == 403
    c.headers["X-CSRF-Token"] = "wrong"
    assert (await c.post("/api/chat", json={"message": "hi"})).status_code == 403
    c.headers["X-CSRF-Token"] = token
    assert (await c.post("/api/patients/p1/sync")).status_code == 200


async def test_security_headers(env):
    c = env.client()
    r = await c.get("/health/live")
    assert r.headers["content-security-policy"] == "default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'"
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["referrer-policy"] == "no-referrer"
    assert "x-correlation-id" in r.headers


# ── SRS-MVP-SEC-002: lifetimes ──
async def test_idle_and_absolute_timeouts(env):
    c = await env.login("alice")
    env.clock_offset = 29 * 60
    assert (await c.get("/api/me")).status_code == 200
    env.clock_offset = 29 * 60 + 29 * 60          # still within idle window thanks to activity
    assert (await c.get("/api/me")).status_code == 200
    env.clock_offset += 31 * 60                    # idle > 30 min
    assert (await c.get("/api/me")).status_code == 401
    env.clock_offset = 0
    c2 = await env.login("alice")
    env.settings.session_idle_minutes = 100000
    env.clock_offset = 9 * 3600                    # > absolute 8 h
    assert (await c2.get("/api/me")).status_code == 401


async def test_session_without_refresh_token_capped_to_token_lifetime(env):
    s = env.app.state.sessions.create(user_id="x", display_name="x", access_token="a", refresh_token=None, expires_in=120)
    assert s.hard_expiry - s.created_at <= 120
    s2 = env.app.state.sessions.create(user_id="x", display_name="x", access_token="a", refresh_token="r", expires_in=120)
    assert s2.hard_expiry - s2.created_at == 8 * 3600


async def test_token_refresh_and_failure_ends_session(env):
    env.emr.expires_in = 10                       # always inside the 30 s refresh margin
    c = await env.login("alice")
    r = await c.get("/api/patients")
    assert r.status_code == 200
    n_tokens = len(env.emr.tokens)
    await c.get("/api/patients")
    assert len(env.emr.tokens) > n_tokens         # refreshed using the refresh token
    env.emr.refresh_ok = False
    r = await c.get("/api/patients")
    assert r.status_code == 401 and "LEAKY-BODY" not in r.text
    assert (await c.get("/api/me")).status_code == 401   # session ended, re-login required


async def test_logout_clears_session_and_audits(env):
    c = await env.login("alice")
    assert (await c.post("/auth/logout")).status_code == 200
    assert (await c.get("/api/me")).status_code == 401
    actions = {e["action"] for e in env.app.state.store.query_audit()}
    assert {"login", "logout"} <= actions


# ── SRS-MVP-SEC-003 ──
async def test_role_enforcement(env):
    bob = await env.login("bob")    # Support
    assert (await bob.get("/api/admin/audit")).status_code == 403
    assert (await bob.get("/api/admin/problem-reports")).status_code == 403
    assert (await bob.delete("/api/patients/p1/rag")).status_code == 403
    assert (await bob.delete("/api/conversations/x")).status_code == 403
    alice = await env.login("alice")
    assert (await alice.get("/api/admin/audit")).status_code == 200


# ── SRS-MVP-SEC-014 ──
async def test_rate_limit(tmp_path):
    e = Env(tmp_path, rate_limit_per_minute=5)
    c = await e.login("alice")
    codes = [(await c.get("/api/me")).status_code for _ in range(8)]
    assert 429 in codes


async def test_fail_closed_when_idp_unreachable(env):
    c = env.client()
    r = await c.get("/auth/login")
    code, state = env.emr.issue_code("alice", r.headers["location"])

    def broken(timeout=15.0):
        raise httpx.ConnectError("down")
    env.app.state.oidc.http_factory = broken
    r = await c.get("/auth/callback", params={"code": code, "state": state})
    assert r.status_code == 401
    assert (await c.get("/api/me")).status_code == 401


async def test_fail_closed_when_openemr_unreachable_for_authz(env):
    c = await env.login("alice")
    env.emr.fhir_down = True
    r = await c.post("/api/chat", json={"message": "hi", "patient_id": "p1"})
    assert r.status_code == 503


# ── SRS-MVP-SEC-008 ──
async def test_error_payloads_do_not_leak_upstream(env):
    c = await env.login("alice")
    env.emr.fhir_down = True
    r = await c.get("/api/patients")
    assert r.status_code == 502 and "UPSTREAM-SECRET-TRACE" not in r.text
    r = await c.get("/api/patients/p1/summary")
    assert r.status_code == 503 and "UPSTREAM-SECRET-TRACE" not in r.text
    r = await c.post("/api/chat", json={"message": ""})
    assert r.status_code == 422 and "input" not in r.text


def test_dotenv_file_is_read_and_environment_wins(tmp_path, monkeypatch):
    import config
    f = tmp_path / ".env"
    f.write_text(
        "# comment\nAPP_ENV=dev   # inline comment\nOIDC_CLIENT_ID='abc 123'\n"
        "export LLM_MODEL=\"m1\"\nOPENEMR_BASE_URL=https://emr.example#frag\nBAD LINE\n",
        encoding="utf-8")
    parsed = config.read_dotenv(f)
    assert parsed["APP_ENV"] == "dev"
    assert parsed["OIDC_CLIENT_ID"] == "abc 123"
    assert parsed["LLM_MODEL"] == "m1"
    assert parsed["OPENEMR_BASE_URL"] == "https://emr.example#frag"   # '#' without leading space is data
    assert "BAD LINE" not in parsed
    monkeypatch.setenv("DOTENV_PATH", str(f))
    monkeypatch.setenv("LLM_MODEL", "from-env")
    monkeypatch.delenv("APP_ENV", raising=False)
    s = config.load_settings()
    assert s.app_env == "dev" and s.llm_model == "from-env"
    assert config.read_dotenv(tmp_path / "missing") == {}
