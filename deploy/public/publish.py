#!/usr/bin/env python3
"""Publish a public copy of this repository, without anything personal in it.

The private repository stays the only place the work is done; this makes a one-way copy:

  1. Takes the last commit (git archive HEAD, so nothing uncommitted or untracked goes out:
     .env, data/, the devices' secrets.h).
  2. Leaves out the private files (EXCLUDE below, and `exclude:` in private.yaml) and puts
     README.public.md in as README.md.
  3. Makes the swaps in private.yaml's `replace:` (e.g. the Pi's address for an example one).
  4. Checks every file, pictures and fonts too, for anything personal: the words in
     private.yaml's `deny:`, the names, places, addresses and device ids in config.yaml, every
     value in .env, and patterns (email addresses, MAC addresses, local IP addresses, keys and
     tokens). Anything found stops it, with the file and line (never a secret's value).
  5. Copies the result over the public repository's working copy (--dest), and shows what
     changed. With --commit, commits it there as one commit ("Sync with the private repo at
     abc1234"); with --push, pushes it too.

    .venv/bin/python deploy/public/publish.py            # check, and show what would change
    .venv/bin/python deploy/public/publish.py --commit   # ...and commit in the public copy
    .venv/bin/python deploy/public/publish.py --push     # ...and push it

The public repository has its own history, one commit per publish: the private history is
never pushed there (its old commits have the personal details in them).
"""

from __future__ import annotations

import argparse
import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
PRIVATE = HERE / "private.yaml"
DEFAULT_DEST = ROOT.parent / "bootmyhouse"

# Never published, whatever private.yaml says.
EXCLUDE = ["config.yaml", "README.md", "README.public.md", "deploy/public/private.yaml", ".claude/", "data/", ".env"]

# Patterns that are personal or secret wherever they turn up. (name, pattern, allowed matches)
PATTERNS = [
    ("an email address", r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}",
     r"(?i).*@(example\.(com|org)|users\.noreply\.github\.com|anthropic\.com)$|^git@github\.com$|.*@[0-9]+\.[0-9]+.*"),
    ("a MAC address", r"\b[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}\b", r"(?i)^(00:00:00:00:00:00|ff:ff:ff:ff:ff:ff|aa:bb:cc:dd:ee:[0-9a-f]{2})$"),
    ("a local IP address", r"\b(?:192\.168|10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}\b", None),  # allowed: private.yaml's allow_ips
    ("a Tailscale address", r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b", None),
    ("a tailnet name", r"\btail[0-9a-f]{6}\.ts\.net\b", None),
    ("a Google API key", r"AIza[0-9A-Za-z_-]{35}", None),
    ("a GitHub token", r"\b(?:ghp|gho|ghs|ghu)_[0-9A-Za-z]{30,}|github_pat_[0-9A-Za-z_]{30,}", None),
    ("a Slack token", r"xox[abprs]-[0-9A-Za-z-]{10,}", None),
    ("an AWS key", r"\bAKIA[0-9A-Z]{16}\b", None),
    ("an API key", r"\bsk-(?:ant-)?[0-9A-Za-z_-]{20,}", None),
    ("a private key", r"-----BEGIN [A-Z ]*PRIVATE KEY-----", None),
    ("a Zigbee device address", r"\b0x[0-9a-f]{16}\b", None),
]


def run(*args: str, cwd: Path = ROOT, check: bool = True) -> str:
    return subprocess.run(args, cwd=cwd, check=check, capture_output=True, text=True).stdout


def words_from_config(cfg: dict) -> set[str]:
    """What in config.yaml is personal: the demo names and places (what demo mode hides), the
    location, and the ids and addresses of the house's own devices and stops."""
    out: set[str] = set()
    demo = cfg.get("demo") or {}
    out |= {str(k) for k in (demo.get("names") or {})}
    out |= {str(k) for k in (demo.get("places") or {})}
    out |= {str(k) for k in (demo.get("postcodes") or [])}
    loc = cfg.get("location") or {}
    for k in ("name", "house"):
        if loc.get(k):
            out.add(str(loc[k]))
    for k in ("lat", "lon"):
        if loc.get(k) is not None:
            out.add(f"{abs(float(loc[k])):.3f}".rstrip("0"))
    p = cfg.get("providers") or {}
    out |= {str(s) for s in ((p.get("travel") or {}).get("bus_stops") or [])}
    out |= {str(s) for s in ((p.get("police") or {}).get("neighbourhoods") or [])}
    out |= {str(s) for s in ((p.get("incidents") or {}).get("places") or [])}
    if (p.get("ble") or {}).get("uuid"):
        out.add(str(p["ble"]["uuid"]))
    for sect in p.values():  # Voice Monkey device ids, wherever they are
        if isinstance(sect, dict):
            ids = sect.get("announce_on") or []
            out |= {str(i) for i in (ids if isinstance(ids, list) else [ids])}
            if isinstance(sect.get("device"), str) and re.search(r"-[a-z0-9]{5}$", sect["device"]):
                out.add(sect["device"])
    for who, devs in ((p.get("spotify") or {}).get("listeners") or {}).items():
        out.add(str(who))
        out |= {str(d) for d in devs or [] if re.fullmatch(r"[0-9a-f]{6,}", str(d))}
    for url in ((p.get("prayer") or {}).get("month_page"), (p.get("prayer") or {}).get("friday_page")):
        if url:
            out.add(re.sub(r"^https?://(www\.)?", "", url).split("/")[0])
    raw = (ROOT / "config.yaml").read_text()
    out |= set(re.findall(r"\b[0-9a-f]{2}(?::[0-9a-f]{2}){5}\b", raw, re.I)) - {"00:00:00:00:00:00"}
    out |= {str(k) for k in ((p.get("ble") or {}).get("receivers") or {}) if str(k).startswith("listener-")}
    return {w for w in out if len(w) >= 2}


def env_values() -> dict[str, str]:
    """The .env's values worth looking for (long enough not to be a word like 'true')."""
    out = {}
    path = ROOT / ".env"
    if not path.exists():
        return out
    for line in path.read_text().splitlines():
        m = re.match(r"\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)", line)
        if not m:
            continue
        v = m[2].strip().strip("'\"")
        if len(v) >= 8 and not re.fullmatch(r"(true|false|\d+)", v, re.I):
            out[m[1]] = v
    return out


def export(dest: Path, private: dict) -> None:
    """HEAD's files into dest, less the private ones, with README.public.md as README.md."""
    data = subprocess.run(["git", "archive", "--format=tar", "HEAD"], cwd=ROOT, check=True, capture_output=True).stdout
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        tar.extractall(dest, filter="data")
    readme = dest / "README.public.md"
    if not readme.exists():
        sys.exit("README.public.md isn't in the last commit")
    for rel in EXCLUDE + list(private.get("exclude") or []):
        target = dest / rel.rstrip("/")
        if target.is_dir():
            shutil.rmtree(target)
        elif target.exists() and target != readme:
            target.unlink()
    readme.rename(dest / "README.md")


def text_files(dest: Path):
    for f in sorted(dest.rglob("*")):
        if f.is_file():
            yield f


def apply_replacements(dest: Path, pairs: list[list[str]]) -> int:
    n = 0
    for f in text_files(dest):
        try:
            s = f.read_text()
        except UnicodeDecodeError:
            continue
        new = s
        for a, b in pairs:
            new = new.replace(a, b)
        if new != s:
            f.write_text(new)
            n += 1
    return n


def scan(dest: Path, words: set[str], secrets: dict[str, str], private: dict) -> list[str]:
    allow_words = {w.lower() for w in private.get("allow_words") or []}
    allow_ips = set(private.get("allow_ips") or [])
    word_re = re.compile(
        r"(?<![A-Za-z0-9])(" + "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True)) + r")(?![A-Za-z0-9])", re.I
    )
    pats = [(name, re.compile(p), re.compile(a) if a else None) for name, p, a in PATTERNS]
    found = []
    for f in text_files(dest):
        rel = f.relative_to(dest).as_posix()
        raw = f.read_bytes()
        try:
            text, binary = raw.decode("utf-8"), False
        except UnicodeDecodeError:
            text, binary = raw.decode("latin-1"), True
        for k, v in secrets.items():
            if v in text:
                found.append(f"{rel}: the value of {k} from .env")
        for i, line in enumerate(text.splitlines(), 1):
            where = rel if binary else f"{rel}:{i}"
            for m in word_re.finditer(line):
                # In a picture or a font, short words (two-letter codes) turn up by chance in the bytes.
                if m[1].lower() not in allow_words and not (binary and len(m[1]) < 5):
                    found.append(f"{where}: {m[1]!r}")
            for name, p, allow in pats:
                for m in p.finditer(line):
                    hit = m[0]
                    if allow and allow.match(hit):
                        continue
                    if name == "a local IP address" and hit in allow_ips:
                        continue
                    found.append(f"{where}: {name} ({hit if name not in ('a Google API key', 'a GitHub token', 'a Slack token', 'an AWS key', 'an API key') else 'not shown'})")
    return found


def config_drift(private: dict) -> list[str]:
    """Settings in config.yaml that config.example.yaml doesn't show (so the example keeps up)."""
    def keys(d, pre=""):
        for k, v in (d or {}).items():
            yield pre + str(k)
            if isinstance(v, dict) and pre.count(".") < 1:
                yield from keys(v, f"{pre}{k}.")

    real = yaml.safe_load((ROOT / "config.yaml").read_text())
    example = yaml.safe_load((ROOT / "config.example.yaml").read_text())
    ignore = set(private.get("not_in_example") or [])
    return sorted(set(keys(real)) - set(keys(example)) - ignore)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dest", type=Path, default=DEFAULT_DEST, help=f"the public repo's working copy (default {DEFAULT_DEST})")
    ap.add_argument("--commit", action="store_true", help="commit the change in the public copy")
    ap.add_argument("--push", action="store_true", help="commit and push it")
    args = ap.parse_args()

    private = yaml.safe_load(PRIVATE.read_text()) or {}
    if run("git", "status", "--porcelain"):
        print("Note: there are uncommitted changes; only the last commit is published.\n")
    head = run("git", "rev-parse", "--short", "HEAD").strip()

    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp) / "public"
        stage.mkdir()
        export(stage, private)
        changed = apply_replacements(stage, private.get("replace") or [])
        cfg = yaml.safe_load((ROOT / "config.yaml").read_text())
        words = words_from_config(cfg) | {str(w) for w in private.get("deny") or []}
        found = scan(stage, words, env_values(), private)
        files = sum(1 for _ in text_files(stage))
        print(f"{files} files from {head}; swaps made in {changed}; checked against {len(words)} private words and phrases.")
        drift = config_drift(private)
        if drift:
            print("\nIn config.yaml but not config.example.yaml (add them, or list them under not_in_example):")
            for k in drift:
                print("   ", k)
        if found:
            print(f"\nNOT PUBLISHED: {len(found)} personal or secret things found:")
            for x in found[:200]:
                print("   ", x)
            sys.exit(1)
        print("Leak check: nothing personal found.")

        dest = args.dest
        if not (dest / ".git").exists():
            print(f"\n{dest} isn't a git repository yet: clone the public repo there first.")
            sys.exit(0 if not (args.commit or args.push) else 1)
        for item in dest.iterdir():
            if item.name != ".git":
                shutil.rmtree(item) if item.is_dir() else item.unlink()
        for item in stage.iterdir():
            shutil.move(str(item), dest / item.name)

    run("git", "add", "-A", cwd=dest)
    stat = run("git", "diff", "--cached", "--stat", cwd=dest)
    if not stat.strip():
        print("\nThe public copy is already up to date.")
        return
    print("\nChanges in the public copy:\n" + stat)
    if not (args.commit or args.push):
        print("Nothing committed (--commit to commit, --push to push as well).")
        return
    name = private.get("author_name") or "smLondon"
    email = private.get("author_email")
    if not email or "noreply" not in email:
        sys.exit("private.yaml needs author_email: a GitHub noreply address, so no real email goes in a commit")
    env = dict(os.environ, GIT_AUTHOR_NAME=name, GIT_AUTHOR_EMAIL=email, GIT_COMMITTER_NAME=name, GIT_COMMITTER_EMAIL=email)
    subprocess.run(["git", "commit", "-q", "-m", f"Sync with the private repo at {head}"], cwd=dest, check=True, env=env)
    print(run("git", "log", "--oneline", "-1", cwd=dest).strip())
    if args.push:
        subprocess.run(["git", "push", "-q", "-u", "origin", "HEAD:main"], cwd=dest, check=True)
        print("Pushed.")


if __name__ == "__main__":
    main()
