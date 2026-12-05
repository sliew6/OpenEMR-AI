import asyncio
import sys
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import rag_store  # noqa: E402
from config import Settings  # noqa: E402
from fakes import BASE, CLIENT_ID, CLIENT_SECRET, FakeEMR, FakeLLM, fake_embed  # noqa: E402
from main import create_app  # noqa: E402


def make_settings(tmp_path, **over) -> Settings:
    s = Settings(
        app_env="dev", openemr_base_url=BASE, oidc_client_id=CLIENT_ID, oidc_client_secret=CLIENT_SECRET,
        oidc_redirect_uri="https://app.test/auth/callback", data_dir=tmp_path / "data",
        fastembed_cache_dir=tmp_path / "data" / "fastembed_cache", admin_user_ids=["alice"],
        access_class_map={"Support": "support"}, support_user_ids=["bob"], cookie_secure=True,
        rate_limit_per_minute=10_000, chat_rate_limit_per_minute=10_000,
        openemr_scopes="openid fhirUser offline_access api:fhir user/Patient.read user/Condition.read "
                       "user/Observation.read user/MedicationRequest.read user/AllergyIntolerance.read "
                       "user/DocumentReference.read",
    )
    for k, v in over.items():
        setattr(s, k, v)
    return s


class Env:
    def __init__(self, tmp_path, **over):
        self.emr, self.llm = FakeEMR(), FakeLLM()
        self.settings = make_settings(tmp_path, **over)
        self.clock_offset = 0.0
        import time
        self.app = create_app(self.settings, llm=self.llm, http_factory=self.emr.factory(),
                              clock=lambda: time.time() + self.clock_offset)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="https://app.test",
                                 follow_redirects=False)

    async def login(self, user: str = "alice") -> httpx.AsyncClient:
        c = self.client()
        r = await c.get("/auth/login")
        assert r.status_code == 302, r.text
        code, state = self.emr.issue_code(user, r.headers["location"])
        r = await c.get("/auth/callback", params={"code": code, "state": state})
        assert r.status_code == 302, r.text
        me = (await c.get("/api/me")).json()
        c.headers["X-CSRF-Token"] = me["csrf_token"]
        return c


@pytest.fixture(autouse=True)
def _embeddings():
    rag_store.set_embedding_override(fake_embed)
    yield
    rag_store.set_embedding_override(None)


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def parse_sse(text: str) -> list[dict]:
    return [__import__("json").loads(line[6:]) for block in text.split("\n\n") for line in block.split("\n")
            if line.startswith("data: ")]
