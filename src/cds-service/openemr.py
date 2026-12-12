"""OpenEMR FHIR client that always uses the requesting user's delegated token (SRS-MVP-SEC-004/007)."""
from __future__ import annotations

from typing import Any, Awaitable, Callable

import httpx

from config import Settings
from fhir_ingest import fhir_url


class UpstreamError(Exception):
    """OpenEMR unreachable or returned an unexpected status. Never carries the upstream body."""

    def __init__(self, status: int | None = None) -> None:
        super().__init__(f"OpenEMR error (status={status})")
        self.status = status


HttpFactory = Callable[[float], httpx.AsyncClient]


def default_http_factory(settings: Settings) -> HttpFactory:
    def make(timeout: float = 15.0) -> httpx.AsyncClient:
        return httpx.AsyncClient(verify=settings.tls_verify, timeout=timeout, follow_redirects=False)
    return make


class OpenEMRClient:
    def __init__(self, settings: Settings, http_factory: HttpFactory, token_getter: Callable[[Any, bool], Awaitable[str]]):
        """token_getter(session, force_refresh) -> access token for that session's user."""
        self.s = settings
        self.http_factory = http_factory
        self.token_getter = token_getter

    async def get(self, session: Any, url: str, client: httpx.AsyncClient | None = None) -> tuple[int, dict[str, Any]]:
        own = client is None
        client = client or self.http_factory(20.0)
        try:
            token = await self.token_getter(session, False)
            headers = {"Authorization": f"Bearer {token}", "Accept": "application/fhir+json"}
            try:
                resp = await client.get(url, headers=headers)
                if resp.status_code == 401:
                    token = await self.token_getter(session, True)
                    headers["Authorization"] = f"Bearer {token}"
                    resp = await client.get(url, headers=headers)
            except httpx.HTTPError as exc:
                raise UpstreamError(None) from exc
            if resp.status_code == 200:
                try:
                    data = resp.json()
                except ValueError:
                    return 200, {}
                return 200, data if isinstance(data, dict) else {}
            return resp.status_code, {}
        finally:
            if own:
                await client.aclose()

    async def get_raw(self, session: Any, url: str, client: httpx.AsyncClient, max_bytes: int) -> tuple[int, bytes, str]:
        """GET a document body (Binary). Returns (status, body, content-type); body is capped at max_bytes + 1."""
        async def _once(force: bool):
            token = await self.token_getter(session, force)
            headers = {"Authorization": f"Bearer {token}", "Accept": "application/fhir+json, */*;q=0.8"}
            async with client.stream("GET", url, headers=headers) as resp:
                if resp.status_code != 200:
                    return resp.status_code, b"", ""
                body = bytearray()
                async for chunk in resp.aiter_bytes():
                    body += chunk
                    if len(body) > max_bytes:
                        break
                return 200, bytes(body[: max_bytes + 1]), resp.headers.get("content-type", "")
        try:
            status, body, ctype = await _once(False)
            if status == 401:
                status, body, ctype = await _once(True)
            return status, body, ctype
        except httpx.HTTPError as exc:
            raise UpstreamError(None) from exc

    def raw_getter_for(self, session: Any, client: httpx.AsyncClient, max_bytes: int):
        # Allow base64 JSON envelope overhead (~1.37x); decoded byte limit is enforced in fhir_ingest.
        wire_limit = int(max_bytes * 1.4) + 2048

        async def _raw(url: str) -> tuple[int, bytes, str]:
            return await self.get_raw(session, url, client, wire_limit)
        return _raw

    def getter_for(self, session: Any, client: httpx.AsyncClient):
        async def _get(url: str) -> tuple[int, dict[str, Any]]:
            return await self.get(session, url, client)
        return _get

    async def read_patient(self, session: Any, patient_id: str) -> tuple[int, dict[str, Any]]:
        return await self.get(session, fhir_url(self.s.fhir_base, f"Patient/{patient_id}"))

    async def search_patients(self, session: Any, query: str, count: int) -> list[dict[str, Any]]:
        status, bundle = await self.get(session, fhir_url(self.s.fhir_base, "Patient",
                                                          **{"_count": count, "name": query.strip() or None}))
        if status != 200:
            raise UpstreamError(status)
        return [i["resource"] for i in bundle.get("entry", []) if isinstance(i, dict)
                and isinstance(i.get("resource"), dict) and i["resource"].get("resourceType") == "Patient"]

    async def probe(self, session: Any) -> bool:
        try:
            status, _ = await self.get(session, f"{self.s.fhir_base}/metadata")
            return status == 200
        except Exception:
            return False
