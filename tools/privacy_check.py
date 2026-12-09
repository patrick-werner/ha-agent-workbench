#!/usr/bin/env python3
"""Refuse commits that contain secrets or data from a real home.

    python3 tools/privacy_check.py            check all tracked files
    python3 tools/privacy_check.py --staged   check staged files and the commit author (pre-commit hook)
    python3 tools/privacy_check.py --message FILE   check a commit message (commit-msg hook)

Generic patterns: private, CGNAT/Tailscale and IPv6 ULA addresses, MAC addresses, Zigbee IEEE ids,
e-mail addresses (except example.* and GitHub noreply), bearer/GitHub/OpenAI-style tokens, JWTs,
long hex secrets, ha-mcp private URLs, remote-access host names, 1Password references.
Personal terms (names, Wi-Fi names, places, entity ids of your own home) go into
.privacy-denylist, one per line; that file is git-ignored and never committed.
A line can opt out with the marker `privacy: allow`.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PATTERNS = {
    "private IP": re.compile(r"\b(?:10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])|192\.168)\.\d{1,3}\.\d{1,3}\b"),
    "CGNAT/Tailscale IP": re.compile(r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b"),
    "IPv6 ULA": re.compile(r"\bf[cd][0-9a-f]{2}:[0-9a-f:]+\b", re.I),
    "MAC address": re.compile(r"\b[0-9A-Fa-f]{2}(?:[:-][0-9A-Fa-f]{2}){5}\b"),
    "Zigbee IEEE id": re.compile(r"\b0x[0-9a-f]{16}\b", re.I),
    "e-mail": re.compile(r"\b(?!git@)[\w.+-]+@(?!example\.(?:com|org|net)\b)(?!users\.noreply\.github\.com\b)"
                         r"[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}\b", re.I),
    "remote access host": re.compile(r"\b[\w-]+\.(?:ts\.net|ui\.nabu\.casa|duckdns\.org)\b|hooks\.nabu\.casa/", re.I),
    "bearer token": re.compile(r"Bearer\s+[A-Za-z0-9._-]{20,}"),
    "API token": re.compile(r"\b(?:ghp|gho|ghs|github_pat|sk|sk-proj|xox[abp])[-_][A-Za-z0-9_-]{16,}"),
    "JWT": re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    "hex secret": re.compile(r"\b[0-9a-fA-F]{40,}\b"),
    "ha-mcp private URL": re.compile(r"/private_[A-Za-z0-9_-]{8,}"),
    # a reference made only of placeholders, like op://<vault>/<item>/<field>, is fine
    "1Password reference": re.compile(r"op://(?!(?:<[^<>/\s]+>/?)+(?:[\s\"'`,.;:)]|$))[^\s\"']+"),
}
SKIP = {"tools/privacy_check.py"}


def files(staged: bool) -> list[str]:
    cmd = ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR"] if staged else ["git", "ls-files"]
    return [f for f in subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, check=True).stdout.splitlines()
            if f not in SKIP]


def scan(label: str, text: str, terms: list[str]) -> list[str]:
    found = []
    for n, line in enumerate(text.splitlines(), 1):
        if "privacy: allow" in line:
            continue
        found += [f"{label}:{n}: {name}" for name, rx in PATTERNS.items() if rx.search(line)]
        low = line.lower()
        found += [f"{label}:{n}: denylisted term" for t in terms if t.lower() in low]
    return found


def main() -> int:
    staged = "--staged" in sys.argv
    deny_file = ROOT / ".privacy-denylist"
    terms = [t.strip() for t in deny_file.read_text().splitlines() if t.strip() and not t.startswith("#")] \
        if deny_file.exists() else []
    if "--message" in sys.argv:
        msg = Path(sys.argv[sys.argv.index("--message") + 1]).read_text()
        found = scan("commit message", "\n".join(l for l in msg.splitlines() if not l.startswith("#")), terms)
        if found:
            print("Privacy check failed:\n  " + "\n  ".join(found))
        return 1 if found else 0
    found = []
    if staged:
        ident = subprocess.run(["git", "var", "GIT_AUTHOR_IDENT"], cwd=ROOT, capture_output=True, text=True).stdout
        email = ident.split("<")[-1].split(">")[0] if "<" in ident else ""
        if email and not email.endswith("@users.noreply.github.com"):
            found.append(f"commit author e-mail {email!r}: use your GitHub noreply address")
    for f in files(staged) + ([] if staged else []):
        found += scan(f + " (file name)", f, terms)
        path = ROOT / f
        try:
            text = (subprocess.run(["git", "show", f":{f}"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
                    if staged else path.read_text())
        except (UnicodeDecodeError, subprocess.CalledProcessError, OSError):
            continue
        found += scan(f, text, terms)
    if found:
        print("Privacy check failed:\n  " + "\n  ".join(found))
        return 1
    print(f"Privacy check passed ({'staged' if staged else 'tracked'} files, {len(terms)} personal terms).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
