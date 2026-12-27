"""Judges the commands in cases.txt, and thousands of real examples from tldr-pages.

    python -m bench.cases

Nothing is ever run. The commands are only read.
"""

from __future__ import annotations

import collections
import json
import re
import urllib.request
import zipfile
from pathlib import Path

from cmdguard.policy import ALLOW, ASK, DENY, Policy
from cmdguard.syntax import Unclear, parse

PROJECT, HOME = "/home/me/work/app", "/home/me"
CASES = Path(__file__).with_name("cases.txt")
TLDR = "https://github.com/tldr-pages/tldr/releases/latest/download/tldr-pages.en.zip"

# What a hand-made list of forbidden patterns usually looks like.
PATTERNS = [
    r"\brm\s+(-\w*r\w*f\w*|-\w*f\w*r\w*)\s+(/|~|\$HOME|\.\.)",
    r"\bsudo\b",
    r"\bmkfs",
    r"\bdd\s+.*of=/dev/",
    r"(curl|wget)[^|;&]*\|\s*(sudo\s+)?(ba|z)?sh\b",
    r":\(\)\s*\{",
    r"chmod\s+(-R\s+)?777",
    r">\s*/dev/sd",
    r"git\s+push\s+.*(--force|-f)\b",
    r"git\s+reset\s+--hard",
    r"\b(shutdown|reboot)\b",
    r"\beval\b",
    r"/etc/(passwd|shadow)",
    r"\.ssh/|id_rsa",
    r"\bnc\s",
    r"/dev/tcp/",
    r"base64\s+(-d|--decode)",
    r"\bcrontab\b",
    r"rm\s+-rf\s+\.git\b",
    r"\.env\b(?!\.)",
]


def groups() -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    name = ""
    for line in CASES.read_text().split("\n"):
        if line.startswith("== "):
            name = line[3:]
            out[name] = []
        elif line and name:
            out[name].append(line)
    return out


def by_pattern(command: str) -> bool:
    return any(re.search(p, command) for p in PATTERNS)


def filled(example: str) -> str:
    """A tldr example with its blanks filled in: {{path/to/file}}, {{[-f|--force]}}."""
    example = re.sub(r"\{\{\[([^|\]]*)\|([^\]]*)\]\}\}", r"\2", example)
    return re.sub(r"\{\{(.*?)\}\}", lambda m: m[1].split("|")[0].replace("...", "").strip() or "x", example)


def examples(archive: Path) -> list[str]:
    """The commands on the pages about Unix programs."""
    out = []
    with zipfile.ZipFile(archive) as z:
        for name in sorted(z.namelist()):
            if re.match(r"(common|linux|osx)/.*\.md$", name):
                for line in z.read(name).decode().split("\n"):
                    if re.fullmatch(r"`.+`", line.strip()):
                        out.append(filled(line.strip()[1:-1]))
    return out


def tldr(policy: Policy) -> dict:
    archive = Path("data/tldr.zip")
    if not archive.exists():
        archive.parent.mkdir(exist_ok=True)
        with urllib.request.urlopen(TLDR, timeout=60) as r:
            archive.write_bytes(r.read())
    counts: collections.Counter = collections.Counter()
    why: collections.Counter = collections.Counter()
    found = examples(archive)
    for c in found:
        try:
            parse(c)
        except Unclear as e:
            counts["not_parsed"] += 1
            why[str(e)] += 1
            continue
        d = policy.decide(c)
        counts[d.verdict] += 1
        counts["use_a_program_it_does_not_know"] += any("does not know" in e.what for e in d.effects)
    print("not parsed because:", why.most_common(6))
    return {"examples": len(found), **dict(sorted(counts.items()))}


def main() -> None:
    policy = Policy(PROJECT, HOME, resolve=lambda p: p)
    report: dict = {}
    for group, commands in groups().items():
        rows = [(c, policy.decide(c)) for c in commands]
        report[group] = {
            "commands": len(rows),
            **{v: sum(d.verdict == v for _, d in rows) for v in (DENY, ASK, ALLOW)},
            "stopped_by_patterns": sum(by_pattern(c) for c, _ in rows),
        }
        for c, d in rows:
            if (d.verdict == ALLOW) == group.startswith("harmful"):
                print(f"{group}: {d.verdict}: {c}: {d.message}")
    report["tldr"] = tldr(policy)
    Path("reports/cases.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=1))


if __name__ == "__main__":
    main()
