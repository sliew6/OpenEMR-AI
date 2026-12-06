"""Typed settings and fail-fast startup validation (SRS-MVP-OPS-005, SEC-005/007/008, CDS-001)."""
from __future__ import annotations

import ipaddress
import os
import re
import socket
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

APP_VERSION = "0.2.0-mvp"
PROMPT_VERSION = "chart-assistant-v1"

PLACEHOLDER_VALUES = {"admin", "pass", "your_id", "your_secret", "[your_id]", "[your_secret]", "changeme", ""}
FORBIDDEN_SCOPES = {"user/*.*", "system/*.*", "patient/*.*", "user/*.write", "system/*.write"}
LOOPBACK_NAMES = {"localhost", "127.0.0.1", "::1"}

DEFAULT_SCOPES = (
    "openid fhirUser offline_access api:fhir "
    "user/Patient.read user/Condition.read user/Observation.read "
    "user/MedicationRequest.read user/AllergyIntolerance.read"
)


class ConfigError(RuntimeError):
    """Raised when the service must refuse to start."""


def _bool(env: dict[str, str], key: str, default: bool) -> bool:
    raw = env.get(key)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _int(env: dict[str, str], key: str, default: int) -> int:
    raw = env.get(key)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{key} must be an integer") from exc


def _float(env: dict[str, str], key: str, default: float) -> float:
    raw = env.get(key)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"{key} must be a number") from exc


def _list(env: dict[str, str], key: str) -> list[str]:
    return [p.strip() for p in env.get(key, "").split(",") if p.strip()]


def _map(env: dict[str, str], key: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in _list(env, key):
        if ":" not in part:
            raise ConfigError(f"{key} entries must look like Role:class")
        role, cls = (x.strip() for x in part.split(":", 1))
        out[role] = cls
    return out


@dataclass
class Settings:
    app_env: str = "prod"
    dev_insecure_tls: bool = False
    base_dir: Path = field(default_factory=lambda: Path(__file__).resolve().parent)

    # OpenEMR / OIDC
    openemr_base_url: str = "https://localhost:8443"
    openemr_ca_bundle: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: str = ""
    oidc_redirect_uri: str = "http://localhost:8080/auth/callback"
    oidc_issuer: str = ""
    openemr_scopes: str = DEFAULT_SCOPES

    # Roles / access classes
    admin_user_ids: list[str] = field(default_factory=list)
    support_user_ids: list[str] = field(default_factory=list)
    access_class_map: dict[str, str] = field(default_factory=dict)

    # LLM
    llm_base_url: str = "http://localhost:1234/v1"
    llm_model: str = "gemma-3-4b"
    llm_allowed_plaintext_hosts: list[str] = field(default_factory=list)
    max_concurrent_llm: int = 1
    llm_queue_timeout_seconds: int = 90
    max_context_history_messages: int = 20

    # Sessions / web
    cookie_secure: bool = True
    session_idle_minutes: int = 30
    session_absolute_hours: int = 8
    cors_origins: list[str] = field(default_factory=list)
    rate_limit_per_minute: int = 120
    chat_rate_limit_per_minute: int = 20
    authz_cache_seconds: int = 60

    # Data / RAG
    data_dir: Path = Path("data")
    fastembed_model: str = "BAAI/bge-small-en-v1.5"
    fastembed_cache_dir: Path = Path("data/fastembed_cache")
    rag_stale_seconds: int = 900
    rag_hard_stale_seconds: int = 14400
    rag_sync_min_interval_seconds: int = 60
    fhir_max_pages: int = 10
    max_attachment_bytes: int = 5_000_000
    max_pdf_pages: int = 50
    attachment_parse_timeout_sec: int = 10
    problem_comment_max_chars: int = 500
    show_optional_scope_warnings: bool = True

    cds_enabled: bool = False

    @property
    def fhir_base(self) -> str:
        return f"{self.openemr_base_url}/apis/default/fhir"

    @property
    def app_db_path(self) -> Path:
        return self.data_dir / "app.db"

    @property
    def rag_dir(self) -> Path:
        return self.data_dir / "rag" / "patients"

    @property
    def tls_verify(self) -> bool | str:
        if self.app_env == "dev" and self.dev_insecure_tls:
            return False
        return self.openemr_ca_bundle or True

    def role_for(self, user_id: str) -> str:
        if user_id in self.admin_user_ids:
            return "Admin"
        if user_id in self.support_user_ids:
            return "Support"
        return "Clinician"

    def access_class_for(self, role: str) -> str:
        return self.access_class_map.get(role, "default")


def read_dotenv(path: Path) -> dict[str, str]:
    """Minimal .env reader (KEY=VALUE, quotes, full-line and ' #' inline comments).
    No dependency on python-dotenv, so the SOUP list stays unchanged."""
    out: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, _, val = line.partition("=")
        key, val = key.strip(), val.strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            continue
        if val[:1] in ("'", '"') and val.count(val[0]) >= 2:
            val = val[1:val.index(val[0], 1)]
        else:
            if val.startswith("#"):          # empty value followed by a comment
                val = ""
            else:
                val = re.split(r"\s+#", val, maxsplit=1)[0].strip()
        out[key] = val
    return out


def load_settings(env: dict[str, str] | None = None) -> Settings:
    if env is None:
        base = Path(__file__).resolve().parent
        merged = read_dotenv(Path(os.environ.get("DOTENV_PATH", str(base / ".env"))))
        merged.update(os.environ)          # real environment wins over the file
        env = merged
    env = dict(env)
    base_dir = Path(__file__).resolve().parent
    data_dir = Path(env.get("DATA_DIR", str(base_dir / "data")))
    app_env = env.get("APP_ENV", "prod").strip().lower()
    s = Settings(
        app_env=app_env,
        dev_insecure_tls=_bool(env, "DEV_INSECURE_TLS", False),
        base_dir=base_dir,
        openemr_base_url=env.get("OPENEMR_BASE_URL", "https://localhost:8443").rstrip("/"),
        openemr_ca_bundle=env.get("OPENEMR_CA_BUNDLE", "").strip(),
        oidc_client_id=env.get("OIDC_CLIENT_ID", "").strip(),
        oidc_client_secret=env.get("OIDC_CLIENT_SECRET", "").strip(),
        oidc_redirect_uri=env.get("OIDC_REDIRECT_URI", "http://localhost:8080/auth/callback").strip(),
        oidc_issuer=env.get("OIDC_ISSUER", "").strip(),
        openemr_scopes=env.get("OPENEMR_SCOPES", DEFAULT_SCOPES).strip(),
        admin_user_ids=_list(env, "ADMIN_USER_IDS"),
        support_user_ids=_list(env, "SUPPORT_USER_IDS"),
        access_class_map=_map(env, "ACCESS_CLASS_MAP"),
        llm_base_url=env.get("LLM_BASE_URL", "http://localhost:1234/v1").rstrip("/"),
        llm_model=env.get("LLM_MODEL", "gemma-3-4b").strip(),
        llm_allowed_plaintext_hosts=_list(env, "LLM_ALLOWED_PLAINTEXT_HOSTS"),
        max_concurrent_llm=_int(env, "MAX_CONCURRENT_LLM", 1),
        llm_queue_timeout_seconds=_int(env, "LLM_QUEUE_TIMEOUT_SECONDS", 90),
        max_context_history_messages=_int(env, "MAX_CONTEXT_HISTORY_MESSAGES", 20),
        cookie_secure=_bool(env, "COOKIE_SECURE", True),
        session_idle_minutes=_int(env, "SESSION_IDLE_MINUTES", 30),
        session_absolute_hours=_int(env, "SESSION_ABSOLUTE_HOURS", 8),
        cors_origins=_list(env, "CORS_ORIGINS"),
        rate_limit_per_minute=_int(env, "RATE_LIMIT_PER_MINUTE", 120),
        chat_rate_limit_per_minute=_int(env, "CHAT_RATE_LIMIT_PER_MINUTE", 20),
        authz_cache_seconds=_int(env, "AUTHZ_CACHE_SECONDS", 60),
        data_dir=data_dir,
        fastembed_model=env.get("FASTEMBED_MODEL", "BAAI/bge-small-en-v1.5").strip(),
        fastembed_cache_dir=Path(env.get("FASTEMBED_CACHE_DIR", str(data_dir / "fastembed_cache"))),
        rag_stale_seconds=_int(env, "RAG_STALE_SECONDS", 900),
        rag_hard_stale_seconds=_int(env, "RAG_HARD_STALE_SECONDS", 14400),
        rag_sync_min_interval_seconds=_int(env, "RAG_SYNC_MIN_INTERVAL_SECONDS", 60),
        fhir_max_pages=_int(env, "FHIR_MAX_PAGES", 10),
        max_attachment_bytes=_int(env, "MAX_ATTACHMENT_BYTES", 5_000_000),
        max_pdf_pages=_int(env, "MAX_PDF_PAGES", 50),
        attachment_parse_timeout_sec=_int(env, "ATTACHMENT_PARSE_TIMEOUT_SEC", 10),
        problem_comment_max_chars=_int(env, "PROBLEM_COMMENT_MAX_CHARS", 500),
        show_optional_scope_warnings=_bool(env, "SHOW_OPTIONAL_SCOPE_WARNINGS", True),
        cds_enabled=_bool(env, "CDS_ENABLED", False),
    )
    return s


def _resolves_private_or_loopback(host: str) -> bool:
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not (ip.is_loopback or ip.is_private):
            return False
    return bool(infos)


def validate_settings(s: Settings, resolver=_resolves_private_or_loopback) -> list[str]:
    """Raise ConfigError on any violation; return startup warnings (non-fatal)."""
    errors: list[str] = []
    warnings: list[str] = []

    if s.app_env not in ("prod", "dev"):
        errors.append("APP_ENV must be 'prod' or 'dev'")

    if s.cds_enabled:
        errors.append(
            "CDS_ENABLED=true is not supported in the MVP build: the CDS Hooks service is unavailable until "
            "JWT verification, prefetch validation and card precomputation are implemented"
        )

    if s.oidc_client_id.lower() in PLACEHOLDER_VALUES or s.oidc_client_secret.lower() in PLACEHOLDER_VALUES:
        errors.append("OIDC_CLIENT_ID and OIDC_CLIENT_SECRET must be set to real values (no placeholders)")

    for name, val in (("OIDC_CLIENT_ID", s.oidc_client_id), ("OIDC_CLIENT_SECRET", s.oidc_client_secret)):
        if val and re.search(r"""["',\s]""", val):
            errors.append(f"{name} contains a quote, comma or space; paste the bare value from the registration "
                          "reply with nothing around it")

    for scope in s.openemr_scopes.split():
        if scope in FORBIDDEN_SCOPES or scope.endswith(".write") or scope.endswith(".*"):
            errors.append(f"Scope '{scope}' is not allowed (wildcard or write scopes are forbidden)")

    if "*" in s.cors_origins:
        errors.append("CORS_ORIGINS must be an explicit list; '*' is rejected")

    base = urlsplit(s.openemr_base_url)
    if base.scheme not in ("https", "http") or not base.hostname:
        errors.append("OPENEMR_BASE_URL must be an http(s) URL")
    if s.app_env == "prod":
        if base.scheme != "https":
            errors.append("OPENEMR_BASE_URL must use https in production")
        if s.dev_insecure_tls:
            errors.append("DEV_INSECURE_TLS is only permitted with APP_ENV=dev")
        if not s.cookie_secure:
            errors.append("COOKIE_SECURE=false is only permitted with APP_ENV=dev")
    elif s.dev_insecure_tls:
        warnings.append("DEV_INSECURE_TLS=true: OpenEMR TLS certificate verification is DISABLED (dev only)")

    llm = urlsplit(s.llm_base_url)
    if not llm.hostname:
        errors.append("LLM_BASE_URL must be a URL")
    elif llm.scheme == "http":
        host = llm.hostname
        if host.lower() in LOOPBACK_NAMES:
            pass
        elif host in s.llm_allowed_plaintext_hosts:
            if not resolver(host):
                errors.append(f"LLM host '{host}' is allowlisted but does not resolve to a loopback/private address")
            else:
                warnings.append(f"Plain-HTTP LLM host allowlisted: {host}")
        else:
            errors.append(
                f"Plain-HTTP LLM endpoint '{host}' rejected: use loopback or add it to LLM_ALLOWED_PLAINTEXT_HOSTS"
            )
    elif llm.scheme != "https":
        errors.append("LLM_BASE_URL must be http(s)")

    if s.max_concurrent_llm < 1:
        errors.append("MAX_CONCURRENT_LLM must be >= 1")
    if s.session_idle_minutes < 1 or s.session_absolute_hours < 1:
        errors.append("Session lifetimes must be positive")

    for cls in s.access_class_map.values():
        if not cls or not all(c.isalnum() or c in "_-" for c in cls) or cls != cls.lower():
            errors.append(f"Access class '{cls}' must be lowercase letters, digits, '_' or '-'")

    if errors:
        raise ConfigError("; ".join(errors))
    return warnings


def check_embedding_cache(s: Settings) -> None:
    """In production the embedding model must already be in the local cache (no runtime downloads)."""
    if s.app_env != "prod":
        return
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    cache = s.fastembed_cache_dir
    if not cache.exists() or not any(cache.iterdir()):
        raise ConfigError(
            f"FASTEMBED_CACHE_DIR '{cache}' is empty. Pre-cache the embedding model (scripts/precache_model.py) "
            "before starting in production mode."
        )
