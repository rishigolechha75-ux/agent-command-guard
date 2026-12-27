"""Works out what words turn into: variables, braces, ~ and quotes.

What cannot be known becomes a ``Hole``. A word like ``$DIR/x`` with an unknown
``DIR`` is a hole followed by "/x", and whoever uses it has to assume the worst.
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass, field, replace

from .syntax import Arith, Lit, Param, Sub, Unclear, Word


@dataclass(frozen=True)
class Hole:
    """Text that is only known when the command runs.

    ``any`` could be anything, even nothing or "../..". ``below`` is the rest of
    a path inside the folder before it. ``number`` is digits.
    """

    kind: str = "any"
    sources: frozenset = frozenset()


@dataclass
class Out:
    """What a command prints: the text if it is known, and where it came from."""

    text: str | None = None
    sources: frozenset = frozenset()


@dataclass(frozen=True)
class Piece:
    text: str | Hole
    quoted: bool = False


class Field(tuple):
    """One argument, as pieces."""

    @property
    def text(self) -> str | None:
        """The argument, if it is completely known. Wildcards are not."""
        if any(isinstance(p.text, Hole) for p in self) or self.wild:
            return None
        return "".join(p.text for p in self)

    @property
    def loose(self) -> str:
        """Readable text, with … for what is not known."""
        return "".join("…" if isinstance(p.text, Hole) else p.text for p in self)

    @property
    def wild(self) -> bool:
        bracket = False
        for p in self:
            if isinstance(p.text, Hole):
                continue
            if not p.quoted and re.search(r"[*?]", p.text):
                return True
            for c in p.text:
                if c == "[" and not p.quoted:
                    bracket = True
                elif c == "]" and bracket:
                    return True
        return False

    @property
    def sources(self) -> frozenset:
        return frozenset().union(*(p.text.sources for p in self if isinstance(p.text, Hole)))


def known(text: str) -> Field:
    return Field((Piece(text, True),))


def either(*folders: tuple[str, ...]) -> tuple[str, ...] | None:
    """All of these are possible. Too many to follow means unknown, never a shorter list."""
    every = tuple(dict.fromkeys(f for group in folders for f in group))
    return every if len(every) <= 8 else None


@dataclass
class State:
    """What the shell remembers from one command to the next."""

    cwds: tuple[str, ...] | None  # where it may be; None if unknown
    home: str
    vars: dict[str, Out | list] = field(default_factory=dict)
    funcs: dict[str, tuple] = field(default_factory=dict)  # what it may be; None: not a function
    files: dict[str, Out] = field(default_factory=dict)  # written by this same command
    args: list[Field] | None = None  # $1, $2 ... inside a function

    def copy(self) -> State:
        return State(self.cwds, self.home, dict(self.vars), dict(self.funcs), dict(self.files), self.args)

    def merge(self, other: State) -> None:
        """Either of two things happened; keep only what is true in both."""
        if self.cwds is None or other.cwds is None:
            self.cwds = None
        else:
            self.cwds = either(self.cwds, other.cwds)
        for name in self.vars.keys() | other.vars.keys():
            a, b = self.vars.get(name), other.vars.get(name)
            if a != b:
                self.vars[name] = Out(None, _sources(a) | _sources(b))
        for name in self.funcs.keys() | other.funcs.keys():
            a, b = self.funcs.get(name, (None,)), other.funcs.get(name, (None,))
            self.funcs[name] = a + tuple(x for x in b if not any(x is y for y in a))
        for name in self.files.keys() | other.files.keys():
            a, b = self.files.get(name), other.files.get(name)
            if a != b:
                self.files[name] = Out(None, _sources(a) | _sources(b))


def _sources(v) -> frozenset:
    if isinstance(v, list):
        return frozenset().union(*(o.sources for o in v))
    return v.sources if v else frozenset()


# --- braces -----------------------------------------------------------------

MANY = 500
WILD = re.compile(r"[*?\[]")


def braces(word: Word) -> list[Word]:
    """``a{b,c}`` to ``ab`` and ``ac``; ``{1..3}`` to 1, 2 and 3."""
    items: list = []
    for part in word:
        if isinstance(part, Lit) and not part.quoted:
            items += part.text
        else:
            items.append(part)
    return [_join(x) for x in _braces(items)] if "{" in items else [word]


def _join(items: list) -> Word:
    """Back to a word. Braces are expanded as text, before variables are looked at,

    so ``$a{b,c}`` means ``$ab`` and ``$ac``.
    """
    out: list = []
    for x in items:
        if isinstance(x, str) and out and re.fullmatch(r"\w|[({'\"]", x, re.ASCII):
            last = out[-1]
            if isinstance(last, Lit) and not last.quoted and last.text.endswith("$"):
                raise Unclear("a variable name put together from pieces")
            if isinstance(last, Param) and last.bare and not last.quoted and re.match(r"\w", x):
                out[-1] = replace(last, name=last.name + x)
                continue
        if isinstance(x, str) and out and isinstance(out[-1], Lit) and not out[-1].quoted:
            out[-1] = Lit(out[-1].text + x)
        else:
            out.append(Lit(x) if isinstance(x, str) else x)
    return tuple(out)


def _braces(items: list) -> list[list]:
    for i, c in enumerate(items):
        if c != "{" or (i == 0 and items[1:2] == ["}"]):  # a word may start with a plain {}
            continue
        depth, commas, end = 0, [], None
        for j in range(i, len(items)):
            if items[j] == "{":
                depth += 1
            elif items[j] == "}":
                depth -= 1
                if depth == 0:
                    if commas or _is_sequence(items[i + 1 : j]):
                        end = j
                        break
                    depth = 1  # with no comma before it, this one closes nothing
            elif items[j] == "," and depth == 1:
                commas.append(j)
        if end is None:
            continue
        inside = items[i + 1 : end]
        if commas:
            cuts = [i, *commas, end]
            middle = [m for a, b in zip(cuts, cuts[1:], strict=False) for m in _braces(items[a + 1 : b])]
        else:
            middle = [list(x) for x in _sequence("".join(inside))]
        rest = _braces(items[end + 1 :])
        if len(middle) * len(rest) > MANY:
            raise Unclear("braces that make too many words")
        return [items[:i] + m + r for m in middle for r in rest]
    return [items]


def _is_sequence(items: list) -> bool:
    return all(isinstance(x, str) for x in items) and _sequence("".join(items)) is not None


def _sequence(text: str) -> list[str] | None:
    m = re.fullmatch(r"(-?\d+)\.\.(-?\d+)(?:\.\.(-?\d+))?", text)
    if m:
        a, b, step = int(m[1]), int(m[2]), abs(int(m[3] or 1)) or 1
        if abs(a - b) // step > MANY:
            raise Unclear("braces that make too many words")
        zero = max((len(x) for x in m.groups()[:2] if re.match(r"-?0\d", x)), default=0)
        r = range(a, b + 1, step) if a <= b else range(a, b - 1, -step)
        return [f"{n:0{zero}d}" if zero else str(n) for n in r]
    m = re.fullmatch(r"([A-Za-z])\.\.([A-Za-z])", text)
    if m:
        a, b = ord(m[1]), ord(m[2])
        return [chr(n) for n in (range(a, b + 1) if a <= b else range(a, b - 1, -1))]
    return None


class Below(Out):
    """A loop variable that takes the names a wildcard finds, such as *.txt.

    It is not known, but it is known to be inside a certain folder.
    """

    def __init__(self, f: Field):
        super().__init__(None, f.sources)
        self.field = f

    def pieces(self) -> list[Piece]:
        out = []
        for p in self.field:
            wild = None if p.quoted or isinstance(p.text, Hole) else WILD.search(p.text)
            if wild:
                out += [Piece(p.text[: wild.start()], True), Piece(Hole("below"), True)]
                rest = re.sub(r"^\[[^\]]*\]|^[*?]+", "", p.text[wild.start() :])
                if WILD.search(rest):
                    return out
                out.append(Piece(rest, True))
            else:
                out.append(Piece(p.text, True))
        return out


# --- everything else ----------------------------------------------------------


class Expander:
    """``run`` evaluates the commands inside ``$(...)`` and returns their ``Out``."""

    def __init__(self, state: State, run):
        self.state, self.run = state, run

    def fields(self, words: list[Word]) -> list[Field]:
        out = []
        for w in words:
            made = braces(w)
            for b in made:
                out += self._word(b, made == [w])
        return out

    def one(self, word: Word) -> Field:
        """A word where no splitting happens, such as a value or a file name."""
        pieces = [p for part in self._tilde(word, False) for p in self._part(part, True)]
        return Field(pieces)

    def value(self, word: Word) -> Out:
        """The value of an assignment. A ~ also counts after a colon."""
        f = self.one(word)
        if any(isinstance(p.text, Hole) for p in f):
            return Out(None, f.sources)
        return Out("".join(p.text for p in f), self._sources_of(word))

    def _sources_of(self, word: Word) -> frozenset:
        found = [_sources(self.state.vars.get(p.name)) for p in word if isinstance(p, Param)]
        return frozenset().union(*found)

    def _tilde(self, word: Word, named: bool) -> list:
        """``named``: also after an = as in of=~/file, which bash only does for words as written."""
        if not word or not isinstance(word[0], Lit) or word[0].quoted:
            return list(word)
        text = word[0].text
        name = re.match(r"([A-Za-z_]\w*=)~", text) if named else None
        if name:
            return [Lit(name[1], True), *self._tilde((Lit(text[name.end() - 1 :]), *word[1:]), False)]
        if text.startswith("~:"):
            # bash then leaves variables further on in the word alone, which is
            # surely a mistake, so do not rely on it.
            return [Hole()] if len(word) > 1 else [Lit(self.state.home + text[1:], True)]
        m = re.match(r"~([^/]*)", text)
        if not m or ("/" not in text and len(word) > 1):
            return list(word)
        if m[1] == "":
            first = Lit(self.state.home, True)
        elif m[1] == "+" and self.state.cwds and len(self.state.cwds) == 1:
            first = Lit(self.state.cwds[0], True)
        else:
            first = Hole()
        return [first, Lit(text[m.end() :]), *word[1:]]

    def _word(self, word: Word, as_written: bool = True) -> list[Field]:
        """Expand, then split unquoted results at spaces, as the shell does."""
        out: list[Field] = []
        now: list[Piece] | None = None
        for part in self._tilde(word, as_written):
            if isinstance(part, Param) and part.name in ("@", "*") and not part.op:
                pieces = self._all_args(part)
            else:
                pieces = self._part(part, False)
            for p in pieces:
                if p is None:  # between two arguments of "$@"
                    if now is not None:
                        out.append(Field(now))
                    now = None
                elif isinstance(part, Lit) or p.quoted or isinstance(p.text, Hole):
                    now = [*(now or []), p]
                else:
                    if "IFS" in self.state.vars and p.text:
                        now = [*(now or []), Piece(Hole())]
                        continue
                    bits = re.split(r"([ \t\n]+)", p.text)
                    for k, bit in enumerate(bits):
                        if k % 2:
                            if now is not None:
                                out.append(Field(now))
                            now = None
                        elif bit:
                            now = [*(now or []), Piece(bit)]
        if now is not None:
            out.append(Field(now))
        return out

    def _all_args(self, part: Param) -> list[Piece | None]:
        if self.state.args is None:
            return [Piece(Hole(), part.quoted)]
        out: list[Piece | None] = []
        for i, f in enumerate(self.state.args):
            if i:
                out.append(None if part.name == "@" or not part.quoted else Piece(" ", True))
            out += [Piece(p.text, part.quoted) for p in f] or [Piece("", part.quoted)]
        return out

    def _part(self, part, single: bool) -> list[Piece]:
        if isinstance(part, Hole):
            return [Piece(part)]
        if isinstance(part, Lit):
            return [Piece(part.text, part.quoted)]
        quoted = part.quoted or single
        if isinstance(part, Arith):
            for p in part.inside:
                self._part(p, True)
            m = re.fullmatch(r"\s*(\d{1,9})\s*([+*-])\s*(\d{1,9})\s*", part.text)
            if m and not re.match(r"0\d", m[1]) and not re.match(r"0\d", m[3]):
                a, b = int(m[1]), int(m[3])
                n = a + b if m[2] == "+" else a - b if m[2] == "-" else a * b
                return [Piece(str(n), quoted)]
            return [Piece(Hole("number"), quoted)]
        if isinstance(part, Sub):
            out = self.run(part)
            if part.kind != "$":
                return [Piece(Hole("any", out.sources), True)]
            if out.text is None:
                return [Piece(Hole("any", out.sources), quoted)]
            return [Piece(out.text.rstrip("\n"), quoted)]
        if part.op in (":-", "-", ":+", "+") and self._uses_arg(part):
            # Quotes inside ${x:-...} still count.
            pieces = [q for a in part.arg for q in self._part(a, single)]
            return [Piece(q.text, q.quoted or quoted) for q in pieces]
        value = self.state.vars.get(part.name)
        if isinstance(value, Below) and not part.op:
            return value.pieces()
        out = self._param(part)
        if out.text is None:
            digits = part.name in "?$!#" or part.name in ("RANDOM", "SECONDS", "UID")
            kind = "number" if digits and not part.op or part.op == "#" and not part.arg else "any"
            return [Piece(Hole(kind, out.sources), quoted)]
        return [Piece(out.text, quoted)]

    def _lookup(self, name: str) -> Out | None:
        """The value of a variable, or None if this command never set it."""
        s = self.state
        m = re.fullmatch(r"(\w+)\[(.+)\]", name)
        if m:
            v = s.vars.get(m[1])
            if isinstance(v, list) and m[2] in ("@", "*"):
                if all(o.text is not None for o in v):
                    return Out(" ".join(o.text for o in v))
                return Out(None, _sources(v))
            if isinstance(v, list) and m[2].isdigit() and int(m[2]) < len(v):
                return v[int(m[2])]
            return Out(None, _sources(v))
        if name in s.vars:
            v = s.vars[name]
            return (v[0] if v else Out("")) if isinstance(v, list) else v
        if name == "HOME":
            return Out(s.home)
        if name == "PWD":
            return Out(s.cwds[0]) if s.cwds and len(s.cwds) == 1 else Out(None)
        if name.isdigit() and s.args is not None and name != "0":
            if int(name) > len(s.args):
                return Out("")
            f = s.args[int(name) - 1]
            return Out(f.text, f.sources) if f.text is not None else Out(None, f.sources)
        return None

    def _uses_arg(self, p: Param) -> bool:
        now = self._lookup(p.name)
        if now is None or now.text is None:
            return False  # not known, so neither is the result
        return (now.text == "") == (p.op == ":-") if p.op[0] == ":" else p.op == "+"

    def _param(self, p: Param) -> Out:
        now = self._lookup(p.name)
        op = p.op
        if not op:
            return now or Out(None)
        if op.startswith("!"):
            if op == "!" and now and now.text and re.fullmatch(r"[A-Za-z_]\w*", now.text):
                return self._lookup(now.text) or Out(None)
            return Out(None, _sources(now))
        if op == "#" and not p.arg:  # ${#name}
            return Out(str(len(now.text))) if now and now.text is not None else Out(None)
        arg = self.value(p.arg) if op != ":" else Out(None)
        if op in (":-", "-", ":=", "="):
            if now is None or now.text is None:
                return Out(None, arg.sources | _sources(now))
            use = arg if op[0] == ":" and now.text == "" else now
            if op.endswith("=") and use is arg:
                self.state.vars[p.name] = arg
                if arg.text and re.search(r"\s", arg.text):
                    return Out(None, arg.sources)  # bash versions differ in how they split it
            return use
        if op in (":+", "+"):
            if now is None or now.text is None:
                return Out(None, arg.sources)
            return arg if now.text or op == "+" else Out("")
        if op in (":?", "?"):
            return now or Out(None)
        if now is None or now.text is None or arg.text is None and op != ":":
            return Out(None, _sources(now))
        return Out(self._edit(now.text, op, p), now.sources)

    def _edit(self, text: str, op: str, p: Param) -> str | None:
        """``${x#...}`` and friends, for plain cases."""
        if op == ":":
            spec = "".join(x.text for x in p.arg if isinstance(x, Lit))
            m = re.fullmatch(r"\s*(\d+)(?::(\d+))?", spec)
            if not m or any(not isinstance(x, Lit) for x in p.arg):
                return None
            start = int(m[1])
            return text[start : start + int(m[2])] if m[2] else text[start:]
        pattern = "".join(x.text for x in p.arg if isinstance(x, Lit))
        if any(not isinstance(x, Lit) or (x.quoted and re.search(r"[*?\[\\]", x.text)) for x in p.arg):
            return None
        if op in ("^^", ",,") and not pattern:
            return text.upper() if op == "^^" else text.lower()
        if op in ("^", ",") and not pattern:
            return (text[:1].upper() if op == "^" else text[:1].lower()) + text[1:]
        if op in ("#", "##", "%", "%%"):
            n = len(text)
            ends = range(n + 1) if op in ("#", "%%") else range(n, -1, -1)
            for i in ends:
                piece = text[:i] if op[0] == "#" else text[i:]
                if fnmatch.fnmatchcase(piece, pattern):
                    return text[i:] if op[0] == "#" else text[:i]
            return text
        if op in ("/", "//") and "/" in pattern and not re.search(r"[*?\[#%]", pattern):
            old, _, new = pattern.partition("/")
            return text.replace(old, new, 1 if op == "/" else -1) if old else text
        return None
