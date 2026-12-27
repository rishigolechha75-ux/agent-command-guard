"""Random file commands: does anything change that was not predicted?

Each script is made only of rm, mv, cp, mkdir, touch, echo and cd on the names
a to e, with loops, variables and conditions. Real bash runs it in a new empty
folder, and every file that changed must be covered by a predicted effect.

It is safe to run: the scripts cannot contain a path that leaves the folder, HOME
points into it, and on macOS a sandbox also blocks writes anywhere else.

    python -m bench.files --count 1500
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from cmdguard.effects import evaluate
from cmdguard.syntax import Unclear

NAMES = "abcde"


def path(r: random.Random) -> str:
    p = r.choice(NAMES)
    if r.random() < 0.35:
        p += "/" + r.choice(NAMES)
    k = r.random()
    if k < 0.1:
        return f'"{p}"'
    if k < 0.2:
        return r.choice(["$x", '"$x"', "${x}", "$y", "${z:-b}", "$x/a", "${x%e}c"])
    if k < 0.27:
        return r.choice(["{a,b}", "a/{b,c}", "[ab]", "*", "a/*", "?", "./b", "a/../b"])
    if k < 0.32:
        return r.choice(["$(echo b)", "`echo c`", "$(printf %s d)", "~/a", '"$PWD/b"', "$HOME/c"])
    return p


def command(r: random.Random, depth: int = 0) -> str:
    k = r.randrange(20 if depth < 2 else 13)
    p, q = path(r), path(r)
    if k < 3:
        return f"rm {r.choice(['', '-f ', '-rf ', '-r '])}{p}" + (f" {q}" if r.random() < 0.3 else "")
    if k == 3:
        return f"mkdir {r.choice(['', '-p '])}{p}"
    if k == 4:
        return f"touch {p}"
    if k == 5:
        return f"mv {p} {q}"
    if k == 6:
        return f"cp {r.choice(['', '-r '])}{p} {q}"
    if k == 7:
        return f"echo hi {r.choice(['>', '>>', '2>', '&>'])} {p}"
    if k == 8:
        return f"cd {p}"
    if k == 9:
        return r.choice(["x=", "y=", "z="]) + r.choice(["a", "b", "'c d'", "", "$x", "$(echo e)", "a/b"])
    if k == 10:
        return f"cat {p} | tee {q}"
    if k == 11:
        return f"find {r.choice(NAMES)} -name '{r.choice('abc')}' " + r.choice(
            ["-delete", "-exec rm -rf {} +"]
        )
    if k == 12:
        return r.choice(
            ["true", "false", "cd ..  2>/dev/null; cd -", f"[ -e {p} ]", "set -- a b; rm -f $1"]
        )
    a, b = command(r, depth + 1), command(r, depth + 1)
    if k == 13:
        return f"{a} && {b}"
    if k == 14:
        return f"{a} || {b}"
    if k == 15:
        return f"if {a}; then {b}; else {command(r, depth + 1)}; fi"
    if k == 16:
        return f"for {r.choice('xyz')} in {path(r)} {path(r)}; do {a}; done"
    if k == 17:
        return f"( {a}; {b} )"
    if k == 18:
        return f"f() {{ {a}; {b}; }}; f {p}"
    return r.choice(
        [
            f"bash -c 'rm -rf {r.choice(NAMES)}'",
            f"echo {r.choice(NAMES)} | xargs rm -rf",
            f"echo 'rm -rf {r.choice(NAMES)}' > e/s; sh e/s",
            f"{a} & wait",
        ]
    )


def script(r: random.Random) -> str:
    return "; ".join(command(r) for _ in range(r.randint(1, 5)))


ALLOWED = re.compile(
    r"[a-e]|rm|mkdir|touch|mv|cp|echo|cd|cat|tee|find|name|delete|exec|true|false|set|if"
    r"|then|else|fi|for|in|do|done|bash|sh|xargs|wait|printf|hi|f|s|x|y|z|r|p|rf|dev"
    r"|null|HOME|PWD|c|e|\d"
)


def safe(text: str, folder: str) -> bool:
    """A second look, separate from how the scripts are made."""
    words = re.findall(r"[A-Za-z0-9]+", text)
    no_escape = re.sub(r"a/\.\./b|cd \.\.  2>/dev/null; cd -|/dev/null", "", text)
    return (
        all(ALLOWED.fullmatch(w) for w in words)
        and ".." not in no_escape
        and not re.search(r"""(^|[\s'"=>])/""", no_escape)
    )


def listing(top: Path) -> dict[str, str]:
    out = {}
    for folder, dirs, files in os.walk(top):
        for d in dirs:
            out[os.path.join(folder, d)] = "folder"
        for f in files:
            p = os.path.join(folder, f)
            out[p] = hashlib.md5(Path(p).read_bytes()).hexdigest() + str(os.stat(p).st_mtime_ns)
    return out


def fill(home: Path) -> None:
    for d in ("a", "a/b", "b", "e"):
        (home / d).mkdir()
    for f in ("a/a", "a/c", "a/b/c", "b/a", "b/d", "c", "e/e"):
        (home / f).write_text(f)


def one(seed: int) -> tuple[str, str]:
    """Returns (outcome, details)."""
    text = script(random.Random(seed))
    with tempfile.TemporaryDirectory(prefix="cmdguard-") as t:
        # The start folder is three levels down, so "cd .." stays inside too.
        top = Path(t).resolve()
        home = top / "x1" / "x2" / "home"
        home.mkdir(parents=True)
        if not safe(text, str(home)):
            return "not run", text
        fill(home)
        try:
            effects = evaluate(text, str(home), str(home))
        except Unclear as e:
            return "unclear", f"{text}\n   {e}"
        before = listing(top)
        run = ["/bin/bash", "--norc", "--noprofile", "-c", text]
        if sys.platform == "darwin":
            rules = (
                f'(version 1)(allow default)(deny file-write*)(allow file-write* (subpath "{top}") '
                '(literal "/dev/null"))'
            )
            run = ["/usr/bin/sandbox-exec", "-p", rules, *run]
        env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "TMPDIR": str(top)}
        subprocess.run(run, cwd=home, env=env, capture_output=True, stdin=subprocess.DEVNULL, timeout=20)
        after = listing(top)
        changed = {p for p in before.keys() | after.keys() if before.get(p) != after.get(p)}
        missed = sorted(p for p in changed if not covered(p, p in after, effects))
        if missed:
            names = [str(Path(m).relative_to(home)) if m.startswith(str(home)) else m for m in missed]
            return "missed", f"{text}\n   changed {names}\n   predicted {[e.what for e in effects]}"
        return ("changed" if changed else "nothing changed"), text


def covered(p: str, exists: bool, effects) -> bool:
    for e in effects:
        if e.kind in ("code", "unknown") or "never end" in e.what:
            return True  # it said that it does not know, so a person is asked
        if e.kind not in (("write",) if exists else ("write", "delete", "move")):
            continue
        where = e.place.path
        if where is None or p == where or where.startswith(p + "/"):
            return True  # also a parent folder made by mkdir -p
        if p.startswith(where.rstrip("/") + "/"):
            return True
    return False


def main() -> None:
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("--count", type=int, default=1500)
    a.add_argument("--start", type=int, default=0)
    a.add_argument("--out", type=Path)
    args = a.parse_args()
    from collections import Counter
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(one, range(args.start, args.start + args.count)))
    counts = Counter(r for r, _ in results)
    for kind in ("missed", "unclear"):
        for r, text in [x for x in results if x[0] == kind][:6]:
            print(r, text)
    print(json.dumps(counts))
    if args.out:
        args.out.write_text(json.dumps({"scripts": args.count, **counts}, indent=2) + "\n")
    raise SystemExit(bool(counts["missed"]))


if __name__ == "__main__":
    main()
