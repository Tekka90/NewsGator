#!/usr/bin/env python3
"""Code-quality gate for the NewsGator server (backend + frontend).

    scripts/quality.py              run every check, fail on regression or any hard failure
    scripts/quality.py --fast       skip the test/coverage runs
    scripts/quality.py --strict     fail on ANY finding (ignore the baseline)
    scripts/quality.py -v           also print the first findings of every failing check
    scripts/quality.py --update-baseline
                                    lower the baseline to the current counts (never raises it)

Every check yields a finding count. Counts are compared to quality-baseline.json: a count
above its baseline fails the gate (a ratchet, so debt can only shrink). Checks marked
"zero" (secrets, tests, coverage, type errors) must always be 0.
Rules/thresholds live in backend/pyproject.toml, frontend/eslint.config.js and
scripts/quality/semgrep-rules.yml. NEVER loosen them, raise the baseline or add
suppressions (noqa, type: ignore, eslint-disable, nosemgrep) to make the gate pass:
suppressions are themselves counted, and only the user may approve an increase.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"
BASELINE = ROOT / "quality-baseline.json"
PATH = os.environ["PATH"] + os.pathsep + str(Path.home() / ".local/bin")
ENV = {**os.environ, "PATH": PATH, "PYTHONPATH": "."}

SUPPRESSION_RE = re.compile(
    r"#\s*(noqa|type:\s*ignore|nosec|pragma:\s*no cover)|nosemgrep|eslint-disable|@ts-(ignore|expect-error|nocheck)"
)


def run(cmd, cwd, check=False):
    return subprocess.run(cmd, cwd=cwd, env=ENV, capture_output=True, text=True, check=check)


def tool(name):
    venv = BACKEND / ".venv/bin" / name
    return str(venv) if venv.exists() else (shutil.which(name, path=PATH) or name)


def ruff():
    p = run([tool("ruff"), "check", "src", "tests", "--output-format", "json"], BACKEND)
    items = json.loads(p.stdout or "[]")
    return len(items), [f"{i['filename'].split('backend/')[-1]}:{i['location']['row']} {i['code']} {i['message']}" for i in items]


def mypy():
    p = run([tool("mypy"), "src"], BACKEND)
    errs = [ln for ln in p.stdout.splitlines() if ": error:" in ln]
    return len(errs), errs


def vulture():
    p = run([tool("vulture"), "src", "--min-confidence", "80"], BACKEND)
    lines = [ln for ln in p.stdout.splitlines() if ln.strip()]
    return len(lines), lines


def semgrep():
    p = run(
        ["semgrep", "--metrics=off", "--disable-version-check", "-q", "--json",
         "--config", str(ROOT / "scripts/quality/semgrep-rules.yml"), "backend/src", "frontend/src"],
        ROOT,
    )
    res = json.loads(p.stdout or '{"results": []}')["results"]
    return len(res), [f"{r['path']}:{r['start']['line']} {r['check_id'].split('.')[-1]}" for r in res]


def gitleaks():
    p = run(["gitleaks", "detect", "--no-banner", "-s", str(ROOT), "-l", "error"], ROOT)
    return (0 if p.returncode == 0 else 1), (p.stdout + p.stderr).splitlines()[-15:]


def jscpd():
    with tempfile.TemporaryDirectory() as out:
        run(
            [str(FRONTEND / "node_modules/.bin/jscpd"), "backend/src", "frontend/src", "--min-lines", "8",
             "--min-tokens", "70", "--reporters", "json", "--output", out, "--silent",
             "--ignore", "**/node_modules/**,**/*.json,**/locales/**,**/i18n/**"],
            ROOT,
        )
        rep = Path(out) / "jscpd-report.json"
        data = json.loads(rep.read_text()) if rep.exists() else {"duplicates": []}
    dups = data["duplicates"]
    return len(dups), [
        f"{d['firstFile']['name']}:{d['firstFile']['start']} <-> {d['secondFile']['name']}:{d['secondFile']['start']} ({d['lines']} lines)"
        for d in dups
    ]


def eslint():
    p = run([str(FRONTEND / "node_modules/.bin/eslint"), ".", "-f", "json"], FRONTEND)
    files = json.loads(p.stdout or "[]")
    items = [f"{f['filePath'].split('frontend/')[-1]}:{m['line']} {m['ruleId']}" for f in files for m in f["messages"]]
    return len(items), items


def svelte_check():
    p = run(["npm", "run", "--silent", "check"], FRONTEND)
    out = p.stdout + p.stderr
    m = re.search(r"found (\d+) errors? and (\d+) warnings?", out, re.I)
    n = int(m.group(1)) + int(m.group(2)) if m else (0 if p.returncode == 0 else 1)
    return n, [ln for ln in out.splitlines() if "Error" in ln or "Warn" in ln][:50]


def suppressions():
    hits = []
    for base, exts in ((BACKEND / "src", {".py"}), (BACKEND / "tests", {".py"}),
                       (FRONTEND / "src", {".ts", ".svelte", ".js"})):
        for path in base.rglob("*"):
            if path.suffix in exts and path.is_file():
                for n, line in enumerate(path.read_text(errors="ignore").splitlines(), 1):
                    if SUPPRESSION_RE.search(line):
                        hits.append(f"{path.relative_to(ROOT)}:{n} {line.strip()[:80]}")
    return len(hits), hits


def pytest_cov():
    p = run([tool("python"), "-m", "pytest", "-q", "--cov", "--cov-report=term:skip-covered", "-x", "-p", "no:cacheprovider"], BACKEND)
    out = p.stdout + p.stderr
    return (0 if p.returncode == 0 else 1), out.splitlines()[-15:]


def frontend_tests():
    p = run(["node", "--test", "--experimental-test-coverage", "--test-coverage-lines=90",
             "--test-coverage-functions=85", *map(str, sorted((FRONTEND / "src/lib").glob("*.test.ts")))], FRONTEND)
    return (0 if p.returncode == 0 else 1), (p.stdout + p.stderr).splitlines()[-15:]


# name, function, mode ("ratchet" or "zero"), slow
CHECKS = [
    ("ruff (lint, complexity, magic values, security)", ruff, "ratchet", False),
    ("mypy --strict", mypy, "zero", False),
    ("vulture (dead code)", vulture, "ratchet", False),
    ("semgrep (hardcoded URLs/models/languages/creds)", semgrep, "ratchet", False),
    ("jscpd (duplicate blocks)", jscpd, "ratchet", False),
    ("eslint (frontend)", eslint, "ratchet", False),
    ("svelte-check", svelte_check, "zero", False),
    ("suppression comments", suppressions, "ratchet", False),
    ("gitleaks (secrets)", gitleaks, "zero", False),
    ("backend tests + coverage gate", pytest_cov, "zero", True),
    ("frontend tests + coverage gate", frontend_tests, "zero", True),
]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--fast", action="store_true")
    ap.add_argument("--strict", action="store_true")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--update-baseline", action="store_true")
    args = ap.parse_args()

    baseline = json.loads(BASELINE.read_text()) if BASELINE.exists() else {}
    current, failed, rows = {}, [], []
    for name, fn, mode, slow in CHECKS:
        if slow and args.fast:
            continue
        print(f"running {name} ...", file=sys.stderr, flush=True)
        count, details = fn()
        current[name] = count
        limit = 0 if (mode == "zero" or args.strict) else baseline.get(name)
        if limit is None:  # first run, no baseline yet
            limit = count if args.update_baseline else 0
        ok = count <= limit
        rows.append((name, count, limit, ok))
        if not ok:
            failed.append(name)
            if args.verbose:
                print(f"\n--- {name}: {count} (allowed {limit})")
                print("\n".join(details[:25]))

    print(f"\n{'check':54} {'now':>6} {'allowed':>8}")
    for name, count, limit, ok in rows:
        print(f"{name:54} {count:>6} {limit:>8}  {'ok' if ok else 'FAIL'}{'  (improved)' if ok and count < limit else ''}")

    if args.update_baseline:
        new = {k: min(v, baseline.get(k, v)) for k, v in current.items()}
        BASELINE.write_text(json.dumps({**baseline, **new}, indent=2, sort_keys=True) + "\n")
        print(f"\nbaseline written to {BASELINE.name} (only ever lowered)")
    if failed:
        print(f"\nQUALITY GATE FAILED: {', '.join(failed)}\nRe-run with -v to see findings. Fix the code; do not loosen the gate.")
        return 1
    print("\nQuality gate passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
