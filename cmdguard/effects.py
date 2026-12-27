"""Follows a script from command to command and lists what it would do.

Nothing is run. The result is a list of ``Effect``s: files read, written and
deleted, data sent out, code started. If something cannot be known, the effect
says so and is not left out.
"""

from __future__ import annotations

import base64
import binascii
import os
import posixpath
import re
from dataclasses import dataclass, field

from .expand import Below, Expander, Field, Hole, Out, Piece, State, either, known
from .syntax import Compound, Pipeline, Redirect, Seq, Simple, Sub, Unclear, parse

NETWORK = "the internet"
SECRET = "a secret: "
MAX_WORK = 5000


@dataclass(frozen=True)
class Place:
    """Where a path leads. ``path`` is the part that is certain."""

    path: str | None  # None if it could be anywhere
    exact: bool = True  # False: something below ``path``
    shown: str = ""
    last: str | None = None  # the last part of the name, if that much is known


@dataclass(frozen=True)
class Effect:
    kind: str  # read, write, delete, move, send, fetch, code, power, discard, unknown
    what: str
    place: Place | None = None
    deep: bool = False  # a whole folder
    sources: frozenset = frozenset()
    command: str = ""


@dataclass
class Options:
    flags: set[str] = field(default_factory=set)
    values: dict[str, Field] = field(default_factory=dict)
    rest: list[Field] = field(default_factory=list)
    unclear: bool = False  # an option that is not known until it runs


def options(args: list[Field], valued: str = "", long_valued: tuple = ()) -> Options:
    """Split arguments into flags, options with a value, and the rest."""
    o, i, only_rest = Options(), 0, False
    while i < len(args):
        a, t = args[i], args[i].loose
        i += 1
        if only_rest or not t.startswith("-") or t == "-":
            first = a[0].text if a else ""
            if isinstance(first, Hole) and first.kind == "any" and not only_rest:
                o.unclear = True
            o.rest.append(a)
        elif t == "--":
            only_rest = True
        elif t.startswith("--"):
            name, eq, _ = t.partition("=")
            o.flags.add(name)
            if eq:
                o.values[name] = _after(a, len(name) + 1)
            elif name in long_valued and i < len(args):
                o.values[name] = args[i]
                i += 1
        else:
            for k, c in enumerate(t[1:], 1):
                o.flags.add("-" + c)
                if c in valued:
                    if k + 1 < len(t):
                        o.values["-" + c] = _after(a, k + 1)
                    elif i < len(args):
                        o.values["-" + c] = args[i]
                        i += 1
                    break
    return o


def _after(f: Field, n: int) -> Field:
    out = []
    for p in f:
        size = 1 if isinstance(p.text, Hole) else len(p.text)
        if n >= size:
            n -= size
            continue
        out.append(p if n == 0 else Piece(p.text[n:], p.quoted))
        n = 0
    return Field(out)


class Shell:
    """Evaluates a parsed script against a ``State``."""

    def __init__(self, state: State):
        self.state = state
        self.effects: list[Effect] = []
        self.calls: list[str] = []
        self.now = ""
        self.work = 0

    # -- helpers used by the command models --

    def add(
        self, kind: str, what: str, place: Place | None = None, deep=False, sources=frozenset()
    ) -> None:
        e = Effect(kind, what, place, deep, frozenset(sources), self.now)
        if e not in self.effects:
            self.effects.append(e)

    def places(self, f: Field) -> list[Place]:
        """Every place a path argument may lead to."""
        shown = f.loose
        sure, exact = "", True
        for p in f:
            if isinstance(p.text, Hole):
                if p.text.kind == "any":
                    # It could be empty, or hold "../..", so nothing is certain.
                    return [Place(None, False, shown)]
                exact = False
                break
            wild = None if p.quoted else re.search(r"[*?\[]", p.text)
            if wild:
                sure += p.text[: wild.start()]
                exact = False
                rest = p.text[wild.start() :]
                if ".." in rest:
                    return [Place(None, False, shown)]
                break
            sure += p.text
        last = re.search(r"…/([^/…]+)/?$", shown)
        last = last[1] if last and not exact else None
        if not exact and not sure.endswith("/"):
            sure = sure.rpartition("/")[0] + "/" if "/" in sure else ""
        if sure.startswith("/"):
            return [Place(posixpath.normpath("/" + sure.lstrip("/")), exact, shown, last)]
        if self.state.cwds is None:
            return [Place(None, False, shown)]
        return [
            Place(posixpath.normpath(posixpath.join(c, sure or ".")), exact, shown, last)
            for c in self.state.cwds
        ]

    def touch(self, kind: str, f: Field, deep=False, sources=frozenset()) -> None:
        for p in self.places(f):
            self.add(kind, f"{kind} {p.shown}", p, deep, sources)

    def saved(self, f: Field) -> Out | None:
        """The contents of a file that this same script wrote earlier."""
        for p in self.places(f):
            if p.path in self.state.files:
                return self.state.files[p.path]
        return None

    def contents(self, f: Field) -> Out:
        """What reading this file gives, as far as is known."""
        self.touch("read", f)
        out = self.saved(f) or Out(None)
        return Out(out.text, out.sources | secret_sources(self.places(f)) | f.sources)

    def nested(self, text: str, why: str) -> Out:
        """Text that is run as a script."""
        self.now = why
        return self.seq(parse(text), Out(""))

    # -- walking the tree --

    def seq(self, s: Seq, stdin: Out) -> Out:
        texts: list[str | None] = []
        sources: frozenset = frozenset()
        last = ""
        skipped: State | None = None  # as it would be if the last && or || had not run
        for op, pipe in s.items:
            if op in (";", "&", "") and skipped is not None:
                self.state.merge(skipped)
                skipped = None
            if op in ("&&", "||"):
                if skipped is not None and op != last:
                    self.state.merge(skipped)  # a || b && c: c also follows a alone
                before = self.state.copy()
                if self._moved_back is not None:
                    # a && b leaves b out if a failed; a || b runs b only then.
                    failed = before if op == "&&" else self.state
                    failed.cwds = self._moved_back
                if skipped is None:
                    skipped = before
                else:
                    skipped.merge(before)
            elif self._moved_back is not None and self.state.cwds is not None:
                # "cd x; rm -rf *": if cd fails, rm still runs, in the old folder.
                self.state.cwds = either(self.state.cwds, self._moved_back)
            self._moved_back = None
            last = op
            out = self.pipeline(pipe, stdin)
            texts.append(out.text)
            sources |= out.sources
        if skipped is not None:
            self.state.merge(skipped)
        text = None if any(t is None for t in texts) else "".join(texts)
        return Out(text, sources)

    _moved_back: tuple[str, ...] | None = None

    def pipeline(self, p: Pipeline, stdin: Out) -> Out:
        if len(p.commands) == 1:
            return self.command(p.commands[0], stdin)
        out = stdin
        for c in p.commands:
            keep = self.state  # each part runs in its own shell
            self.state = keep.copy()
            out = self.command(c, out)
            keep.files.update(self.state.files)
            self.state = keep
        self._moved_back = None
        return out

    def command(self, c, stdin: Out) -> Out:
        self.work += 1
        if self.work > MAX_WORK:
            raise Unclear("it does too many things to follow")
        if isinstance(c, Simple):
            return self.simple(c, stdin)
        if c.kind == "function":
            self.state.funcs[c.name] = (c.parts[0],)
            return Out("")
        self.now = c.text
        stdin, goes_to = self.redirects(c.redirects, stdin)
        out = self.compound(c, stdin)
        return self.deliver(out, goes_to)

    def compound(self, c: Compound, stdin: Out) -> Out:
        if c.kind == "group":
            return self.seq(c.parts[0], stdin)
        if c.kind == "subshell":
            keep, self.state = self.state, self.state.copy()
            out = self.seq(c.parts[0], stdin)
            keep.files.update(self.state.files)
            self.state = keep
            self._moved_back = None
            return out
        if c.kind == "test":
            Expander(self.state, self.sub).fields(c.words)
            return Out("")
        sources: frozenset = frozenset()
        if c.kind == "if":
            ends = []
            for test, body in c.parts:
                self.seq(test, stdin)
                after = self.state.copy()
                if self._moved_back is not None and after.cwds is not None:
                    after.cwds = either(self._moved_back, after.cwds)
                sources |= self.seq(body, stdin).sources
                self._moved_back = None
                ends.append(self.state)
                self.state = after
            if c.otherwise:
                sources |= self.seq(c.otherwise, stdin).sources
            for e in ends:
                self.state.merge(e)
            return Out(None, sources)
        if c.kind == "case":
            Expander(self.state, self.sub).fields(c.words)
            start = self.state.copy()
            for body in c.parts:
                after, self.state = self.state, start.copy()
                sources |= self.seq(body, stdin).sources
                self.state.merge(after)
            return Out(None, sources)
        return self.loop(c, stdin)

    def loop(self, c: Compound, stdin: Out) -> Out:
        sources: frozenset = frozenset()
        if c.kind == "for" and c.words is not None:
            over = Expander(self.state, self.sub).fields(c.words)
            if len(over) <= 60 and all(not f.wild for f in over):
                for f in over:
                    self.state.vars[c.name] = Out(f.text, f.sources)
                    if f.text is None:
                        self.state.vars[c.name] = Below(f)
                    sources |= self.seq(c.parts[0], stdin).sources
                return Out(None, sources)
            turns = over if len(over) <= 60 else [Field((Piece(Hole()),))]
        else:
            turns = [Field((Piece(Hole()),))]
            if c.words:
                Expander(self.state, self.sub).fields(c.words)
        # Going round changes variables and folders, so what the second time
        # round starts with is anything the first one may have left behind.
        for _ in range(2):
            before = self.state.copy()
            for f in turns:
                if c.kind == "for":
                    self.state.vars[c.name] = Below(f)
                for part in c.parts:
                    sources |= self.seq(part, stdin).sources
            self.state.merge(before)
        return Out(None, sources)

    def sub(self, s: Sub) -> Out:
        """$(...), <(...) and >(...)."""
        keep, self.state = self.state, self.state.copy()
        was, moved = self.now, self._moved_back
        self._moved_back = None
        out = self.seq(s.body, Out(None))
        keep.files.update(self.state.files)
        self.state, self.now, self._moved_back = keep, was, moved
        return out

    # -- redirections --

    def redirects(self, rs: list[Redirect], stdin: Out) -> tuple[Out, list[tuple[str, Field]]]:
        goes_to = []
        for r in rs:
            e = Expander(self.state, self.sub)
            if r.body is not None:
                value = e.one(r.body)
                stdin = Out(value.text if not value.wild else value.loose, value.sources)
                if not any(isinstance(p.text, Hole) for p in value):
                    stdin = Out("".join(p.text for p in value), frozenset())
                continue
            f = e.one(r.target)
            if r.op in (">&", "<&") and f.text is not None and re.fullmatch(r"\d*-?", f.text):
                continue
            if f.loose.startswith(("/dev/tcp/", "/dev/udp/")):
                self.add("send", f"open a connection to {f.loose[9:]}", None, False, f.sources)
                stdin = Out(None, frozenset({NETWORK}))
                goes_to.append(("network", f))
                continue
            if r.op in ("<", "<&"):
                stdin = self.contents(f)
                continue
            if r.op == "<>":
                stdin = self.contents(f)
            if f.text not in ("/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty"):
                self.touch("write", f)
                if r.fd in ("", "1") or r.op in ("&>", "&>>"):
                    goes_to.append(("append" if r.op in (">>", "&>>") else "file", f))
            elif r.fd in ("", "1") and f.text == "/dev/null":
                goes_to.append(("nowhere", f))
        return stdin, goes_to

    def deliver(self, out: Out, goes_to: list[tuple[str, Field]]) -> Out:
        """Send a command's output where its redirections say."""
        for how, f in goes_to:
            if how == "network":
                self.add("send", f"send output to {f.loose}", None, False, out.sources)
            elif how != "nowhere":
                self.save(f, out, how == "append")
        return Out("") if goes_to else out

    def save(self, f: Field, out: Out, append: bool = False) -> None:
        for p in self.places(f):
            if p.path is None or not p.exact:
                continue
            old = self.state.files.get(p.path) if append else Out("")
            text = None
            if old is not None and old.text is not None and out.text is not None:
                text = old.text + out.text
            before = old.sources if old else frozenset()
            self.state.files[p.path] = Out(text, out.sources | before)

    # -- one command --

    def simple(self, c: Simple, stdin: Out) -> Out:
        self.now = c.text
        e = Expander(self.state, self.sub)
        fields = e.fields(c.words)
        self.now = c.text
        keep = dict(self.state.vars)
        for name, value, plus in c.assigns:
            if isinstance(value, list):
                new: Out | list = [Out(f.text, f.sources) for f in e.fields(value)]
            else:
                new = e.value(value)
                old = self.state.vars.get(name)
                if plus:
                    both = isinstance(old, Out) and None not in (old.text, new.text)
                    new = Out(old.text + new.text if both else None, new.sources)
            self.state.vars[name] = new
            if fields and name in RISKY_VARIABLES:
                self.add("code", f"set {name}, which can change what a program runs")
        self.now = c.text
        stdin, goes_to = self.redirects(c.redirects, stdin)
        self.now = c.text
        out = self.start(fields, stdin) if fields else Out("")
        if fields:
            self.state.vars = {**self.state.vars, **{n: keep[n] for n, _, _ in c.assigns if n in keep}}
            for n, _, _ in c.assigns:
                if n not in keep:
                    self.state.vars.pop(n, None)
        return self.deliver(out, goes_to)

    def start(self, fields: list[Field], stdin: Out) -> Out:
        """Run one command, given its arguments."""
        name = fields[0].text
        if name is None:
            self.add(
                "unknown",
                f"run {fields[0].loose}, whose name is not known until it runs",
                None,
                False,
                fields[0].sources,
            )
            return Out(None)
        if name in self.state.funcs:
            return self.function(name, fields[1:], stdin)
        return self.program(name, fields[1:], stdin)

    def program(self, name: str, args: list[Field], stdin: Out) -> Out:
        from .programs import PROGRAMS

        base = name
        if "/" in name:
            folder, _, base = name.rpartition("/")
            if folder not in (
                "/bin",
                "/usr/bin",
                "/usr/local/bin",
                "/sbin",
                "/usr/sbin",
                "/opt/homebrew/bin",
            ):
                return self.script_file(known(name), args)
        model = PROGRAMS.get(base)
        if model is None:
            self.add(
                "unknown",
                f"run {base}, a program this tool does not know",
                None,
                False,
                stdin.sources | frozenset().union(*(f.sources for f in args)),
            )
            return Out(None)
        return model(self, base, args, stdin) or Out(None)

    def script_file(self, f: Field, args: list[Field]) -> Out:
        """Run a file. If this script wrote it, its contents may be known."""
        saved = self.saved(f)
        if saved is None:
            for p in self.places(f):
                self.add("code", f"run the file {p.shown}", p)
            return Out(None)
        if NETWORK in saved.sources:
            self.add("code", f"run {f.loose}, which came from the internet", None, False, saved.sources)
        elif saved.text is None:
            self.add("code", f"run {f.loose}, with contents that are not known")
        else:
            keep, self.state = self.state, self.state.copy()
            self.state.args = args
            out = self.nested(saved.text, self.now)
            self.state = keep
            return out
        return Out(None)

    def run_text(self, code: Out, what: str) -> Out:
        """Shell code from a string or from standard input."""
        if NETWORK in code.sources:
            self.add("code", f"run code from the internet with {what}", None, False, code.sources)
        elif code.text is None:
            self.add(
                "code", f"run code with {what} that is not known until it runs", None, False, code.sources
            )
        else:
            return self.nested(code.text, self.now)
        return Out(None)

    def function(self, name: str, args: list[Field], stdin: Out) -> Out:
        if name in self.calls:
            self.add("power", f"call {name} from inside itself, which may never end")
            return Out(None)
        if len(self.calls) > 20:
            raise Unclear("nested too deeply")
        self.calls.append(name)
        keep, self.state.args = self.state.args, args
        start, bodies, out = self.state.copy(), self.state.funcs[name], Out(None)
        for i, body in enumerate(bodies):
            done, self.state = self.state, start.copy()
            out = self.program(name, args, stdin) if body is None else self.command(body, stdin)
            if i:
                self.state.merge(done)
        self.state.args = keep
        self.calls.pop()
        return out if len(bodies) == 1 else Out(None, out.sources)


RISKY_VARIABLES = {
    "LD_PRELOAD",
    "LD_LIBRARY_PATH",
    "DYLD_INSERT_LIBRARIES",
    "PATH",
    "BASH_ENV",
    "ENV",
    "PYTHONSTARTUP",
    "NODE_OPTIONS",
    "GIT_SSH_COMMAND",
    "GIT_EXTERNAL_DIFF",
    "PAGER",
    "GIT_PAGER",
    "EDITOR",
    "PROMPT_COMMAND",
    "PERL5OPT",
    "RUBYOPT",
}

SECRETS = re.compile(
    r"(^|/)(\.ssh|\.aws|\.gnupg|\.azure|\.kube|\.docker|\.password-store|Keychains"
    r"|\.config/(gh|gcloud|op))(/|$)"
    r"|(^|/)(\.env(\.(?!example|sample|template)[\w.-]+)?|\.netrc|\.pgpass|\.npmrc|\.pypirc"
    r"|\.git-credentials|\.[a-z]*_history|id_(rsa|dsa|ecdsa|ed25519)|credentials(\.json)?"
    r"|[^/]*\.(pem|p12|pfx|key|keystore|kdbx)|shadow|master\.passwd|Cookies|Login Data)$"
)


def is_secret(path: str | None) -> bool:
    return path is not None and SECRETS.search(path) is not None and not path.endswith(".pub")


def secret_sources(places: list[Place]) -> frozenset:
    return frozenset(
        SECRET + p.shown for p in places if is_secret(p.path) or (p.path and is_secret(p.shown))
    )


def decode(data: str, how: str) -> str | None:
    """Undo base64 or hex, which are the usual ways to hide a command."""
    try:
        clean = re.sub(r"\s", "", data)
        raw = base64.b64decode(clean, validate=True) if how == "base64" else bytes.fromhex(clean)
        return raw.decode()
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return None


def real(path: str) -> str:
    """Follow links, so that a link out of the project is seen as outside."""
    return os.path.realpath(path)


def evaluate(text: str, cwd: str, home: str) -> list[Effect]:
    """Everything the command line ``text`` would do. Raises ``Unclear``."""
    shell = Shell(State((posixpath.normpath(cwd),), home))
    try:
        shell.seq(parse(text), Out(None))
    except RecursionError:
        raise Unclear("nested too deeply") from None
    return shell.effects
