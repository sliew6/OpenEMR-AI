"""Release gate / traceability report (SRS-MVP-RSK-004).

Runs the test suite, then blocks (exit 1) unless:
  1. every SRS-MVP item has a passing verification record for each of its Verif. methods
     (T = mapped tests in tests/trace.yaml; I/D = a signed entry in reports/inspection-records.yaml);
  2. the evaluation fixtures meet the RMP-MVP section 6 thresholds (reports/eval.json from eval/run_eval.py);
  3. the SOUP register covers requirements.lock and reviews are not older than max_review_age_days;
  4. every risk control in RMP-MVP section 7 is an existing SRS item with verification evidence.
Writes reports/traceability.md.  Usage: python scripts/release_gate.py [--skip-tests]
"""
from __future__ import annotations

import datetime as dt
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
REPORTS = ROOT / "reports"


def _doc_path(filename: str) -> Path:
    for candidate in (
        ROOT / "docs" / filename,
        ROOT.parent.parent / "docs" / "ClaudeMVP" / filename,
        ROOT.parent.parent / "docs" / filename,
    ):
        if candidate.exists():
            return candidate
    raise FileNotFoundError(f"Required doc '{filename}' not found under {ROOT / 'docs'} or {ROOT.parent.parent / 'docs'}")


def srs_items() -> dict[str, list[str]]:
    items = {}
    for line in _doc_path("SRS-MVP.md").read_text(encoding="utf-8").splitlines():
        m = re.match(r"\| \*\*(SRS-MVP-[A-Z]+-\d+)\*\*", line)
        if m:
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            items[m.group(1)] = [x.strip() for x in cells[-2].split(",")]
    return items


def run_tests() -> dict[str, bool]:
    REPORTS.mkdir(exist_ok=True)
    junit = REPORTS / "junit.xml"
    subprocess.run([sys.executable, "-m", "pytest", "-q", f"--junitxml={junit}"], cwd=ROOT, check=False,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    results = {}
    for tc in ET.parse(junit).getroot().iter("testcase"):
        ok = not any(c.tag in ("failure", "error", "skipped") for c in tc)
        results[tc.get("name")] = ok
    return results


def check_tests(results, item, tests):
    if not tests:
        return False, "no automated test mapped"
    missing, failed = [], []
    for t in tests:
        matched = [n for n in results if n == t or n.startswith(t + "[")] or [n for n in results if t in n]
        if not matched:
            missing.append(t)
        elif not all(results[n] for n in matched):
            failed.append(t)
    return (not missing and not failed), (f"missing: {missing} " if missing else "") + (f"failed: {failed}" if failed else "")


def main() -> int:
    skip = "--skip-tests" in sys.argv
    results = {} if skip else run_tests()
    if skip and (REPORTS / "junit.xml").exists():
        results = {tc.get("name"): not any(c.tag in ("failure", "error", "skipped") for c in tc)
                   for tc in ET.parse(REPORTS / "junit.xml").getroot().iter("testcase")}
    trace = yaml.safe_load((ROOT / "tests" / "trace.yaml").read_text())
    rec_path = REPORTS / "inspection-records.yaml"
    records = yaml.safe_load(rec_path.read_text()) if rec_path.exists() else {}
    records = records or {}
    items = srs_items()
    problems, rows = [], []

    for sid, methods in items.items():
        status, notes = [], []
        for m in methods:
            if m == "T":
                ok, why = check_tests(results, sid, trace.get(sid) or [])
                status.append(("T", ok)); notes.append(why) if why else None
            else:
                rec = (records.get(sid) or {}).get(m)
                ok = bool(rec and rec.get("by") and rec.get("date") and rec.get("result") == "pass")
                status.append((m, ok)); notes.append(f"no signed {m} record") if not ok else None
        verified = all(ok for _, ok in status)
        rows.append((sid, ", ".join(f"{m}:{'PASS' if ok else 'OPEN'}" for m, ok in status), "; ".join(notes)))
        if not verified:
            problems.append(f"{sid}: " + "; ".join(notes))

    # evaluation thresholds
    ev_path = REPORTS / "eval.json"
    if not ev_path.exists():
        problems.append("evaluation: reports/eval.json missing (run eval/run_eval.py against the release LLM)")
    else:
        import json
        ev = json.loads(ev_path.read_text())
        for name, r in ev["fixtures"].items():
            if r["runs"] < ev["min_runs"] or r["pass_rate"] < ev["threshold"]:
                problems.append(f"evaluation: fixture '{name}' pass_rate={r['pass_rate']:.2f} runs={r['runs']} below threshold")

    # SOUP
    soup = yaml.safe_load((ROOT / "soup.yaml").read_text())
    names = {i["name"].lower().replace("_", "-") for i in soup["items"]}
    for line in (ROOT / "requirements.lock").read_text().splitlines():
        if "==" in line and line.split("==")[0].lower().replace("_", "-") not in names:
            problems.append(f"SOUP: {line.split('==')[0]} missing from soup.yaml")
    limit = dt.date.today() - dt.timedelta(days=soup["max_review_age_days"])
    for i in soup["items"]:
        rv = i.get("last_anomaly_review")
        if not rv or dt.date.fromisoformat(str(rv)) < limit:
            problems.append(f"SOUP: '{i['name']}' anomaly review missing or older than {soup['max_review_age_days']} days")

    # hazard -> control traceability
    rmp = _doc_path("RMP-MVP.md").read_text(encoding="utf-8")
    verified_ids = {sid for sid, status, notes in rows if "OPEN" not in status}
    haz_rows = []
    for hid, rest in re.findall(r"^\| (HAZ-\d+) \|(.*)$", rmp, re.M):
        ctrl = sorted(set(re.findall(r"SRS-MVP-[A-Z]+-\d+", rest)))
        bad = [c for c in ctrl if c not in items]
        unver = [c for c in ctrl if c in items and c not in verified_ids]
        haz_rows.append((hid, ctrl, unver))
        if bad:
            problems.append(f"{hid}: unknown control {bad}")
        if unver:
            problems.append(f"{hid}: controls without verification evidence {unver}")

    REPORTS.mkdir(exist_ok=True)
    out = ["# Traceability report", f"Generated {dt.datetime.now().isoformat(timespec='seconds')}", "",
           "## Requirement verification", "", "| SRS item | Verification | Notes |", "|---|---|---|"]
    out += [f"| {a} | {b} | {c} |" for a, b, c in rows]
    out += ["", "## Hazard to risk-control", "", "| Hazard | Controls | Controls lacking evidence |", "|---|---|---|"]
    out += [f"| {h} | {', '.join(c)} | {', '.join(u) or '-'} |" for h, c, u in haz_rows]
    out += ["", "## Gate result", "", "BLOCKED" if problems else "PASSED"] + [f"- {p}" for p in problems]
    (REPORTS / "traceability.md").write_text("\n".join(out) + "\n")
    print(f"{len(items) - sum(1 for r in rows if 'OPEN' in r[1])}/{len(items)} requirements verified; {len(problems)} blocking issue(s)")
    print("see reports/traceability.md")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
