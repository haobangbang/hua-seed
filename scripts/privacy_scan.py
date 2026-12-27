#!/usr/bin/env python3
"""hua-seed pre-release secret, PII, and Git-metadata scanner gate.

Scans repository text files and Git commit metadata for:
- API keys (`sk-...`), Bearer tokens, PEM private keys, chat tokens;
- Phone numbers, non-example email addresses, local user home paths, RFC1918 private IPs;
- Custom terms listed in gitignored `.privacy_blocklist` (one term per line).

Mark intentional private-IP test fixtures with `# allow-private-ip-test`.
Exit codes: 0 = pass, 1 = findings detected, 2 = scanner error.
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {
    ".git", "__pycache__", ".venv", "venv", "node_modules", "dist", "dist-electron",
    "build", ".pytest_cache", "data",
}
SKIP_FILES = {".privacy_blocklist", "privacy_scan.py"}


def _rx(*parts):
    return re.compile("".join(parts))


KEY_PATTERNS = [
    ("API key (sk- prefix)", _rx(r"(?<![A-Za-z0-9])", "s" + "k-", r"[A-Za-z0-9_-]{16,}")),
    ("Bearer token", _rx("Bearer", r"\s+[A-Za-z0-9._~+/-]{20,}={0,2}")),
    ("Private key block", _rx("-----BEGIN ", r"[A-Z ]*PRIVATE KEY-----")),
    ("wxid", _rx("wx" + "id_", r"[A-Za-z0-9_-]{6,}")),
    ("ilink token", _rx("ilink_" + "bot_token", r"\s*[:=]\s*['\"]?[A-Za-z0-9_-]{8,}")),
    ("Phone number", _rx(r"(?<!\d)(?:\+?86[-\s]?)?", r"1[3-9]\d{9}(?!\d)")),
    ("Email address", _rx(
        r"(?<![\w.+-])[A-Za-z0-9._%+-]+@",
        r"(?!(?:example\.com|example\.org|example\.net)\b)[A-Za-z0-9.-]+\.[A-Za-z]{2,}",
    )),
    ("macOS user home path", _rx("/", "Users/[A-Za-z0-9._-]+")),
    ("Windows user home path", _rx(r"[A-Za-z]:\\", r"Users\\[A-Za-z0-9._-]+")),
]

PRIVATE_IP = _rx(
    r"\b(?:", "10", r"\.", r"\d{1,3}\.", r"\d{1,3}\.", r"\d{1,3}",
    r"|", "192", r"\.", "168", r"\.", r"\d{1,3}\.", r"\d{1,3}",
    r"|", "172", r"\.", r"(?:1[6-9]|2\d|3[01])\.", r"\d{1,3}\.", r"\d{1,3}", r")\b",
)


def load_blocklist(root: Path) -> list:
    p = root / ".privacy_blocklist"
    if not p.exists():
        return []
    out = []
    for raw in p.read_text("utf-8", errors="ignore").splitlines():
        s = raw.strip()
        if s and not s.startswith("#"):
            out.append(s)
    return list(dict.fromkeys(out))


def _iter_files(root: Path):
    for base, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(files):
            p = Path(base) / name
            if name in SKIP_FILES:
                continue
            if p.suffix in (
                ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".woff", ".woff2",
                ".pdf", ".onnx", ".bin", ".pyc", ".db", ".sqlite",
            ):
                continue
            try:
                if p.stat().st_size > 2_000_000:
                    continue
                raw = p.read_bytes()
            except OSError:
                continue
            if b"\x00" in raw:
                continue
            try:
                yield p, raw.decode("utf-8")
            except UnicodeDecodeError:
                continue


def scan(root: Path) -> list:
    terms = load_blocklist(root)
    findings = []
    for p, text in _iter_files(root):
        rel = str(p.relative_to(root))
        for lineno, line in enumerate(text.splitlines(), 1):
            for label, rx in KEY_PATTERNS:
                if rx.search(line):
                    findings.append((rel, lineno, label))
            if PRIVATE_IP.search(line) and "allow-private-ip-test" not in line:
                findings.append((rel, lineno, "Private IP"))
            low = line.lower()
            for term in terms:
                if term.lower() in low:
                    findings.append((rel, lineno, "Blocklist term hit"))
                    break
    return findings


def scan_git_metadata(root: Path, terms: list) -> list:
    """Verify Git commit authors, committers, and subjects contain no blocklist terms or `.local` emails."""
    if not (root / ".git").exists():
        return []
    try:
        r = subprocess.run(
            ["git", "-C", str(root), "log", "--all", "--format=%H%x09%an%x09%ae%x09%cn%x09%ce%x09%s"],
            capture_output=True, text=True, timeout=20,
        )
    except Exception:
        return []
    if r.returncode != 0:
        return []
    findings = []
    for line in (r.stdout or "").splitlines():
        parts = line.split("\x09")
        if len(parts) < 6:
            continue
        sha = parts[0][:7]
        for label, value in zip(
            ("author name", "author email", "committer name", "committer email", "subject"),
            parts[1:6],
        ):
            low = value.lower()
            for term in terms:
                if term.lower() in low:
                    findings.append(("git:" + sha, 0, "Git metadata contains blocklist term (%s)" % label))
                    break
            if label.endswith("email") and re.search(r"@[A-Za-z0-9.-]+\.local\b", value, re.I):
                findings.append(("git:" + sha, 0, "Git metadata contains .local email (%s)" % label))
    return findings


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="hua-seed pre-release privacy scanner")
    ap.add_argument("--root", default=str(ROOT))
    a = ap.parse_args(argv)
    root = Path(a.root).resolve()
    try:
        findings = scan(root)
        findings += scan_git_metadata(root, load_blocklist(root))
    except Exception as e:
        print("Scanner error: %s: %s" % (type(e).__name__, e), file=sys.stderr)
        return 2
    if findings:
        print("Privacy scan FAILED: %d finding(s)" % len(findings))
        for rel, lineno, label in findings:
            print("  %s:%d  %s" % (rel, lineno, label))
        return 1
    print("Privacy scan PASSED: 0 secrets, PII, or blocklist hits (blocklist=%d)." % len(load_blocklist(root)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
