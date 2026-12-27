"""Random words: do they turn into the same arguments as in real bash?

Only a function that prints its arguments is ever run, with an empty PATH, so
no program can start.

    python -m bench.words --count 20000
"""

from __future__ import annotations

import argparse
import json
import random
import subprocess
from pathlib import Path

from cmdguard.expand import Expander, State
from cmdguard.syntax import Unclear, parse

BASH = subprocess.run(
    ["/bin/bash", "-c", "echo $BASH_VERSION"], capture_output=True, text=True
).stdout.strip()
# macOS still has bash 3.2, which drops an empty '' next to a split variable.
OLD_BASH = BASH.startswith("3.")
SETUP = r"""PATH=; HOME=/home/me; cd /; set -f
show() { for a in "$@"; do printf '%s\1' "$a"; done; printf '\2'; }
"""


def word(r: random.Random, depth: int = 0) -> str:
    bits = []
    for _ in range(r.randint(1, 4)):
        k = r.randrange(19)
        name = r.choice("abce")
        if k < 4:
            bits.append(r.choice(["x", "yz", "1", "-f", "a/b", "=", ":", "~", ",", "."]))
        elif k == 4:
            bits.append("'" + r.choice(["p q", "$a", "", '"', "{x,y}"]) + "'")
        elif k == 5:
            inner = r.choice(["p q", "$a", "${b}", "", "\\$a", "'", "{x,y}", "$a $b", "\\n", "$c"])
            bits.append(f'"{inner}"')
        elif k == 6:
            bits.append("\\" + r.choice(list(" $\"'\\ab{,")))
        elif k == 7:
            bits.append(f"${name}")
        elif k == 8:
            bits.append(f"${{{name}}}")
        elif k == 9 and depth < 2:
            op = r.choice([":-", "-", ":+", "+", ":="])
            arg = r.choice(["d", "'e f'", "$b", "", "g h"])
            bits.append(f"${{{name}{op}{arg}}}")
        elif k == 10:
            op = r.choice(["#", "##", "%", "%%"])
            bits.append(f"${{{name}{op}{r.choice(['v*', '*', 'v', '*w', '?'])}}}")
        elif k == 11 and depth < 2:
            bits.append("{" + ",".join(word(r, depth + 1) for _ in range(r.randint(1, 3))) + "}")
        elif k == 12:
            bits.append(r.choice(["{1..3}", "{a..c}", "{3..1}", "{}", "{x", "y}"]))
        elif k == 13:
            bits.append(r.choice(["$'a\\tb'", "$'\\x41\\102'", "$'it\\'s'", '$"q r"']))
        elif k == 14:
            bits.append(f"${{#{name}}}")
        elif k == 15:
            bits.append(f"${{{name}:{r.randint(0, 2)}:{r.randint(0, 3)}}}")
        elif k == 16:
            bits.append(f"$(({r.randint(0, 9)}{r.choice('+*-')}{r.randint(0, 9)}))")
        elif k == 17:
            bits.append(r.choice(["$(show2 'm n')", "`show2 o`", '"$(show2 "p  q")"']))
        else:
            bits.append(f"${{{name}{r.choice(['/', '//'])}v/{r.choice(['Z', '', 'y y'])}}}")
    return "".join(bits)


def script(r: random.Random) -> str:
    values = ["v", "'v w'", "' v  w '", "''", "vvw", "'a:b'"]
    sets = "; ".join(f"{n}={r.choice(values)}" for n in "abc") + "; e="
    return f"{sets}; show " + " ".join(word(r) for _ in range(r.randint(1, 3)))


def ours(text: str) -> list[str | None] | None:
    """Our arguments, with None for one that is not completely known."""
    seq = parse(text)
    state = State(("/",), "/home/me")

    def run(sub):
        inner = sub.body.items[0][1].commands[0]
        from cmdguard.expand import Out

        fields = Expander(state, run).fields(inner.words)
        return Out(" ".join(f.text or "" for f in fields[1:]))

    for _, pipe in seq.items:
        c = pipe.commands[0]
        e = Expander(state, run)
        for name, value, _ in c.assigns:
            state.vars[name] = e.value(value)
        if c.words:
            # "set -f" is on in bash, so a wildcard stands for itself.
            return [
                "".join(p.text for p in f) if all(isinstance(p.text, str) for p in f) else None
                for f in e.fields(c.words)
            ][1:]
    return None


def main() -> None:
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("--count", type=int, default=20_000)
    a.add_argument("--start", type=int, default=0)
    a.add_argument("--out", type=Path)
    args = a.parse_args()
    same = unknown = refused = invalid = 0
    wrong = []
    scripts = [script(random.Random(s)) for s in range(args.start, args.start + args.count)]
    for i in range(0, len(scripts), 500):
        part = scripts[i : i + 500]
        body = SETUP + "show2() { printf '%s' \"$*\"; }\n"
        for s in part:
            quoted = s.replace("'", "'\\''")
            body += f"(eval '{quoted}') 2>/dev/null; printf '\\3'\n"
        out = subprocess.run(
            ["/bin/bash", "--norc", "--noprofile"],
            input=body.encode(),
            capture_output=True,
            env={},
            timeout=60,
        ).stdout.decode()
        for s, got in zip(part, out.split("\3"), strict=False):
            real = got.split("\1")[:-1] if got.endswith("\2") else None
            try:
                mine = ours(s)
            except Unclear:
                refused += 1
                continue
            if real is None or OLD_BASH and "~" in s and ":" in s:  # and it mixes up ~: too
                invalid += 1
            elif any(m is None for m in mine):
                unknown += 1
            elif mine == real or OLD_BASH and [m for m in mine if m] == [m for m in real if m]:
                same += 1
            else:
                wrong.append((s, real, mine))
    for w in wrong[:12]:
        print(*w, sep="\n   ")
    report = {
        "scripts": args.count,
        "same_arguments": same,
        "different": len(wrong),
        "marked_as_not_known": unknown,
        "refused": refused,
        "error_in_bash": invalid,
        "bash": BASH,
    }
    print(json.dumps(report))
    if args.out:
        args.out.write_text(json.dumps(report, indent=2) + "\n")
    raise SystemExit(bool(wrong))


if __name__ == "__main__":
    main()
