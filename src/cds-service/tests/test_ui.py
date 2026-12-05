import re
import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from conftest import Env

STATIC = Path(__file__).resolve().parent.parent / "static"


# ── SRS-MVP-SEC-013 (inspection) ──
def test_no_inline_script_style_or_handlers():
    html = (STATIC / "index.html").read_text()
    js = (STATIC / "app.js").read_text()
    css = (STATIC / "styles.css").read_text()
    assert not re.search(r"<style\b", html, re.I) and not re.search(r"\sstyle\s*=", html, re.I)
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html, re.I)
    assert not re.search(r"\son[a-z]+\s*=", html, re.I)
    assert not re.search(r"style\s*=\s*[\"'\\]", js) and "setAttribute(\"style\"" not in js and "cssText" not in js
    assert not re.search(r"\son[a-z]+\s*=", js)
    assert "http://" not in html and "https://" not in html and "@import" not in css and "url(http" not in css


# ── SRS-MVP-SEC-012 (inspection): model output is escaped, no links/images produced ──
def test_markdown_renderer_never_emits_links_or_images():
    js = (STATIC / "app.js").read_text()
    assert "escapeHtml(raw)" in js
    assert "<a " not in js and "<img" not in js
    assigns = re.findall(r"\.innerHTML\s*=\s*([^;]+);", js)
    assert len(assigns) == 1 and "renderMarkdown(" in assigns[0]      # the only HTML sink is the escaping renderer


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def live_server(tmp_path):
    env = Env(tmp_path)
    env.llm.reply = "Glucose is 8.9 mmol/L on 2024-03-03; potassium 4.1 mmol/L."
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(env.app, host="127.0.0.1", port=port, log_level="warning"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    sess = env.app.state.sessions.create(user_id="alice", display_name="Alice", access_token="x" * 10, refresh_token="r",
                                          expires_in=3600)
    # the fake EMR only knows tokens it issued: swap in one it recognises
    sess.access_token = env.emr.new_token("alice")
    yield env, port, sess
    server.should_exit = True
    t.join(timeout=5)


@pytest.mark.browser
def test_ui_flow_has_zero_csp_violations(live_server):
    api = pytest.importorskip("playwright.sync_api")
    sync_playwright, expect = api.sync_playwright, api.expect
    env, port, sess = live_server
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context()
        ctx.add_cookies([{"name": "cds_sid", "value": sess.sid, "domain": "localhost", "path": "/"}])
        page = ctx.new_page()
        console, violations = [], []
        page.on("console", lambda m: console.append(f"{m.type}: {m.text}"))
        page.on("pageerror", lambda e: console.append(f"pageerror: {e}"))
        page.add_init_script("window.__csp=[];document.addEventListener('securitypolicyviolation',e=>window.__csp.push(e.violatedDirective+' '+e.blockedURI));")
        page.goto(f"http://localhost:{port}/")
        page.wait_for_selector(".patient-item")
        assert "Alice (Admin)" in page.inner_text("#userBox")

        page.click(".patient-item >> text=Jane Doe")
        expect(page.locator("#chartSummaryBox")).to_contain_text("Glucose", timeout=15000)
        header = page.inner_text("#activePatientBanner")
        assert "Jane Doe" in header and "1980-02-03" in header and "MRN-001" in header     # SRS-MVP-PAT-005
        assert "Data as of" in page.inner_text("#ragStatusBox")
        assert page.is_visible("#scopeNotice")

        page.click(".chip >> text=Chart summary")
        page.wait_for_selector(".msg-row.assistant .msg-meta")
        assert "AI-generated — clinician review required" in page.text_content(".msg-row.assistant .ai-badge")   # CHT-006
        assert page.inner_text("mark.unverified") == "8.9 mmol/L"                                           # REL-003 highlight
        assert "Not found in chart context" in page.inner_text(".verify-box")
        assert page.locator(".source-pill").count() > 0
        assert page.locator(".msg-time").count() >= 1
        assert page.locator(".msg-row a, .msg-row img").count() == 0

        # saved conversation appears and can be resumed after reload
        page.wait_for_selector(".conv-item")
        page.reload()
        page.wait_for_selector(".patient-item")
        page.click(".patient-item >> text=Jane Doe")
        page.wait_for_selector(".conv-item")
        page.click(".conv-item")
        page.wait_for_selector(".msg-row.assistant")
        assert page.locator(".msg-row").count() == 2

        # switching patients clears the thread immediately
        page.click(".patient-item >> text=John Roe")
        assert page.locator(".msg-row").count() == 0
        expect(page.locator("#activePatientBanner")).to_contain_text("John Roe", timeout=15000)

        # problem report control exists on assistant messages
        page.click(".patient-item >> text=Jane Doe")
        page.wait_for_selector(".conv-item")
        page.click(".conv-item")
        page.wait_for_selector(".msg-meta button >> text=Report problem")

        # sign-out clears DOM and returns to login
        page.click("#logoutBtn")
        page.wait_for_url(lambda u: "/auth/login" in u or "emr.test" in u or u.endswith("/"), timeout=5000)
        csp = page.evaluate("window.__csp || []")
        browser.close()
    assert csp == [], csp
    bad = [c for c in console if "Content Security Policy" in c or "Refused to" in c or c.startswith("pageerror")]
    assert bad == [], bad
