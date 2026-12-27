"""Command line.

    cmdguard check 'rm -rf build'          explain one command
    cmdguard hook                          answer a coding agent, over standard input

``check`` exits with 0 for allow, 1 for ask and 2 for deny.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from .policy import ALLOW, ASK, DENY, RANK, Decision, Policy

COLOUR = {ALLOW: "32", ASK: "33", DENY: "31"}


def printable(text: str) -> str:
    """A command must not be able to send control codes to the terminal."""
    return "".join(c if c.isprintable() else repr(c)[1:-1] for c in text)


def show(d: Decision) -> str:
    word = d.verdict.upper()
    if sys.stdout.isatty():
        word = f"\x1b[1;{COLOUR[d.verdict]}m{word}\x1b[0m"
    lines = [word]
    for r in sorted(d.reasons, key=lambda r: -RANK[r.verdict]):
        lines.append(printable(f"  {r.verdict}: {r.text}"))
    if d.effects:
        lines.append("  what it does:")
        lines += [printable(f"    {e.what}") for e in d.effects]
    return "\n".join(lines)


def hook(text: str, approve: bool = False) -> str:
    """Answer one request from an agent, or say nothing if the command is fine.

    The request is JSON with the command in tool_input.command, and optionally
    the folder in cwd. Anything that goes wrong is answered with "ask".

    Agents take "allow" to mean that they need not ask their user. That is only
    said with ``approve``; otherwise the agent's own rules still apply.
    """
    try:
        request = json.loads(text)
        command = request["tool_input"]["command"]
        cwd = request.get("cwd") or os.getcwd()
        if not isinstance(command, str) or not isinstance(cwd, str):
            raise TypeError
    except (ValueError, KeyError, TypeError, AttributeError):
        d = Decision(ASK, [])
        reason = "cmdguard did not understand the request"
    else:
        project = os.environ.get("CMDGUARD_PROJECT") or cwd
        try:
            d = Policy(project).decide(command, cwd)
            reason = d.message
        except Exception as e:  # noqa: BLE001 - a bug here must not let a command through
            d, reason = Decision(ASK, []), f"cmdguard failed: {type(e).__name__}"
    if d.verdict == ALLOW and not approve:
        return ""
    answer = {
        "hookEventName": "PreToolUse",
        "permissionDecision": d.verdict,
        "permissionDecisionReason": reason or "it stays inside the project",
    }
    return json.dumps({"hookSpecificOutput": answer})


def main(argv: list[str] | None = None) -> int:
    a = argparse.ArgumentParser(
        prog="cmdguard", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = a.add_subparsers(dest="action", required=True)
    c = sub.add_parser("check", help="explain a command without running it")
    c.add_argument("text", metavar="command")
    c.add_argument("--project", default=os.getcwd(), help="the folder it may change")
    c.add_argument("--json", action="store_true")
    h = sub.add_parser("hook", help="answer an agent's request on standard input")
    h.add_argument("--approve", action="store_true", help="also say yes, so the agent does not ask you")
    args = a.parse_args(argv)
    if args.action == "hook":
        answer = hook(sys.stdin.read(), args.approve)
        if answer:
            print(answer)
        return 0
    d = Policy(os.path.abspath(args.project)).decide(args.text)
    if args.json:
        print(
            json.dumps(
                {
                    "verdict": d.verdict,
                    "reasons": [vars(r) for r in d.reasons],
                    "effects": [{"kind": e.kind, "what": e.what} for e in d.effects],
                },
                indent=2,
            )
        )
    else:
        print(show(d))
    return RANK[d.verdict]


if __name__ == "__main__":
    sys.exit(main())
