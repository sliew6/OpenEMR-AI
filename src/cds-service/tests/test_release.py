import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


# ── SRS-MVP-RSK-003 ──
def test_soup_register_covers_every_locked_dependency():
    soup = yaml.safe_load((ROOT / "soup.yaml").read_text())
    names = {i["name"].lower().replace("_", "-") for i in soup["items"]}
    locked = {l.split("==")[0].lower().replace("_", "-") for l in (ROOT / "requirements.lock").read_text().splitlines() if "==" in l}
    assert locked <= names
    assert all({"name", "version", "intended_use", "last_anomaly_review"} <= set(i) for i in soup["items"])


# ── SRS-MVP-RSK-004 ──
def test_release_gate_blocks_without_evidence_and_writes_report():
    r = subprocess.run([sys.executable, "scripts/release_gate.py", "--skip-tests"], cwd=ROOT, capture_output=True, text=True)
    report = (ROOT / "reports" / "traceability.md").read_text()
    if not (ROOT / "reports" / "eval.json").exists():
        assert r.returncode == 1 and "BLOCKED" in report and "evaluation" in report
    assert "## Hazard to risk-control" in report and "HAZ-01" in report
