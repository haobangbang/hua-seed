#!/usr/bin/env python3
"""hua-seed 发布前隐私/密钥硬门禁。

扫描当前仓库文本文件：
- API Key（sk- 形式）、Bearer 长令牌、私钥块、wxid、ilink token；
- 手机号、非 example.com 邮箱、个人电脑路径、RFC1918 私网 IP；
- 从本地 .privacy_blocklist（已被 .gitignore 忽略）读取私有专名/业务词，不在脚本里硬编码。

测试文件里的私网 IP 行请加 `# allow-private-ip-test` 标记。
退出码：0 通过；1 有命中；2 扫描器自身失败。
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".git", "__pycache__", ".venv", "venv", "node_modules", "dist", "dist-electron",
             "build", ".pytest_cache", "data"}
SKIP_FILES = {".privacy_blocklist", "privacy_scan.py"}


def _rx(*parts):
    return re.compile("".join(parts))


KEY_PATTERNS = [
    ("API key（sk- 形式）", _rx(r"(?<![A-Za-z0-9])", "s" + "k-", r"[A-Za-z0-9_-]{16,}")),
    ("Bearer 令牌", _rx("Bearer", r"\s+[A-Za-z0-9._~+/-]{20,}={0,2}")),
    ("私钥块", _rx("-----BEGIN ", r"[A-Z ]*PRIVATE KEY-----")),
    ("wxid", _rx("wx" + "id_", r"[A-Za-z0-9_-]{6,}")),
    ("ilink token", _rx("ilink_" + "bot_token", r"\s*[:=]\s*['\"]?[A-Za-z0-9_-]{8,}")),
    ("手机号", _rx(r"(?<!\d)(?:\+?86[-\s]?)?", r"1[3-9]\d{9}(?!\d)")),
    ("邮箱", _rx(r"(?<![\w.+-])[A-Za-z0-9._%+-]+@",
                 r"(?!(?:example\.com|example\.org|example\.net)\b)[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("本机用户路径", _rx("/", "Users/[A-Za-z0-9._-]+")),
    ("Windows 用户路径", _rx(r"[A-Za-z]:\\", r"Users\\[A-Za-z0-9._-]+")),
]

PRIVATE_IP = _rx(r"\b(?:", "10", r"\.", r"\d{1,3}\.", r"\d{1,3}\.", r"\d{1,3}",
                 r"|", "192", r"\.", "168", r"\.", r"\d{1,3}\.", r"\d{1,3}",
                 r"|", "172", r"\.", r"(?:1[6-9]|2\d|3[01])\.", r"\d{1,3}\.", r"\d{1,3}", r")\b")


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
            if p.suffix in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".woff", ".woff2",
                            ".pdf", ".onnx", ".bin", ".pyc", ".db", ".sqlite"):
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
                findings.append((rel, lineno, "私网 IP"))
            low = line.lower()
            for term in terms:
                if term.lower() in low:
                    findings.append((rel, lineno, "隐私词表命中"))
                    break
    return findings


def scan_git_metadata(root: Path, terms: list) -> list:
    """检查提交作者/提交者/标题里是否带走私有词或本机 .local 邮箱。"""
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
        for label, value in zip(("author name", "author email", "committer name", "committer email", "subject"), parts[1:6]):
            low = value.lower()
            for term in terms:
                if term.lower() in low:
                    findings.append(("git:" + sha, 0, "Git 元数据含隐私词（%s）" % label))
                    break
            if label.endswith("email") and re.search(r"@[A-Za-z0-9.-]+\.local\b", value, re.I):
                findings.append(("git:" + sha, 0, "Git 元数据含本机邮箱（%s）" % label))
    return findings


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="hua-seed 发布前隐私扫描")
    ap.add_argument("--root", default=str(ROOT))
    a = ap.parse_args(argv)
    root = Path(a.root).resolve()
    try:
        findings = scan(root)
        findings += scan_git_metadata(root, load_blocklist(root))
    except Exception as e:
        print("扫描器失败：%s: %s" % (type(e).__name__, e), file=sys.stderr)
        return 2
    if findings:
        print("隐私扫描未通过：%d 处命中" % len(findings))
        for rel, lineno, label in findings:
            print("  %s:%d  %s" % (rel, lineno, label))
        return 1
    print("隐私扫描通过：未发现密钥、隐私词或敏感路径（blocklist %d 条）。" % len(load_blocklist(root)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
