"""A parser for bash.

It covers what people and agents write: quoting, pipes, lists, redirections,
here-documents, substitutions, conditions, loops and functions. Anything else
raises ``Unclear``, and an unclear command is never allowed by itself.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


class Unclear(Exception):
    """This cannot be parsed, or not with confidence."""


# --- words: a list of parts -------------------------------------------------


@dataclass(frozen=True)
class Lit:
    text: str
    quoted: bool = False


@dataclass(frozen=True)
class Param:
    """``$name`` or ``${name<op>arg}``."""

    name: str
    op: str = ""
    arg: tuple = ()
    quoted: bool = False
    bare: bool = False  # written without braces


@dataclass(frozen=True)
class Sub:
    """``$(...)``, or ``<(...)`` and ``>(...)`` when kind is < or >."""

    body: object
    quoted: bool = False
    kind: str = "$"


@dataclass(frozen=True)
class Arith:
    text: str
    quoted: bool = False
    inside: tuple = ()  # substitutions inside it, which still run


Word = tuple  # of the parts above


# --- commands ---------------------------------------------------------------


@dataclass
class Redirect:
    op: str
    target: Word
    fd: str = ""
    body: Word | None = None  # for << and <<<


@dataclass
class Simple:
    assigns: list[tuple[str, Word | list, bool]]  # name, value (a list for arrays), +=
    words: list[Word]
    redirects: list[Redirect]
    text: str = ""


@dataclass
class Pipeline:
    commands: list
    negated: bool = False


@dataclass
class Seq:
    """Commands with the operator in front of each: "", "&&", "||", ";" or "&"."""

    items: list[tuple[str, Pipeline]]


@dataclass
class Compound:
    kind: str  # group, subshell, if, while, until, for, case, test, function
    redirects: list[Redirect] = field(default_factory=list)
    parts: list = field(default_factory=list)  # for if: (condition, body) pairs
    otherwise: Seq | None = None
    name: str = ""
    words: list[Word] | None = None
    text: str = ""


META = set(" \t\n;&|<>()")
RESERVED = {
    "if",
    "then",
    "elif",
    "else",
    "fi",
    "do",
    "done",
    "case",
    "esac",
    "while",
    "until",
    "for",
    "function",
    "select",
    "{",
    "}",
    "!",
    "[[",
    "time",
    "coproc",
}
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
MAX_DEPTH = 40


class Parser:
    def __init__(self, text: str, depth: int = 0):
        if depth > MAX_DEPTH:
            raise Unclear("nested too deeply")
        if "\0" in text:
            raise Unclear("there is a zero byte in it")
        self.s, self.i, self.depth = text, 0, depth
        self.waiting: list[Redirect] = []  # here-documents whose text has not come yet

    # -- characters --

    def peek(self, n: int = 1) -> str:
        return self.s[self.i : self.i + n]

    def blanks(self) -> None:
        while True:
            if self.peek() and self.peek() in " \t":
                self.i += 1
            elif self.peek(2) == "\\\n":
                self.i += 2
            elif self.peek() == "#":
                while self.peek() and self.peek() != "\n":
                    self.i += 1
            else:
                return

    def newline(self) -> None:
        self.i += 1
        for r in self.waiting:
            self._here_text(r)
        self.waiting = []

    def space(self) -> None:
        """Blanks, comments and line ends."""
        self.blanks()
        while self.peek() == "\n":
            self.newline()
            self.blanks()

    def _here_text(self, r: Redirect) -> None:
        quoted = any(p.quoted for p in r.target if isinstance(p, Lit))
        end = "".join(p.text for p in r.target if isinstance(p, Lit))
        lines = []
        while True:
            if self.i >= len(self.s):
                raise Unclear("a here-document has no end")
            stop = self.s.find("\n", self.i)
            stop = len(self.s) if stop < 0 else stop
            line = self.s[self.i : stop]
            self.i = min(stop + 1, len(self.s))
            if r.op == "<<-":
                line = line.lstrip("\t")
            if line == end:
                break
            lines.append(line)
        text = "".join(x + "\n" for x in lines)
        r.body = (Lit(text, True),) if quoted else self._inner(text)._quoted_until(None)

    def _inner(self, text: str) -> Parser:
        return Parser(text, self.depth + 1)

    # -- words --

    def word(self) -> Word:
        parts: list = []
        plain: list[str] = []

        def flush():
            if plain:
                parts.append(Lit("".join(plain)))
                plain.clear()

        while self.i < len(self.s):
            c = self.peek()
            if c in "<>" and self.peek(2)[1:] == "(" and not parts and not plain:
                self.i += 2
                parts.append(Sub(self._until_paren(), False, c))
                continue
            if c in META:
                break
            if c == "\\":
                if self.peek(2) == "\\\n":
                    self.i += 2
                    continue
                flush()
                if len(self.peek(2)) < 2:
                    raise Unclear("it ends with a backslash")
                parts.append(Lit(self.peek(2)[1], True))
                self.i += 2
            elif c == "'":
                flush()
                parts.append(Lit(self._single(), True))
            elif c == '"':
                flush()
                self.i += 1
                parts += self._quoted_until('"') or (Lit("", True),)
            elif c == "`" or c == "$":
                flush()
                got = self._backquote(False) if c == "`" else self._dollar(False)
                parts.append(got)
            else:
                plain.append(c)
                self.i += 1
        flush()
        return tuple(parts)

    def _single(self) -> str:
        end = self.s.find("'", self.i + 1)
        if end < 0:
            raise Unclear("a quote is not closed")
        text = self.s[self.i + 1 : end]
        self.i = end + 1
        return text

    def _quoted_until(self, end: str | None) -> Word:
        """The inside of double quotes (or of a here-document, when ``end`` is None)."""
        parts: list = []
        plain: list[str] = []

        def flush():
            if plain:
                parts.append(Lit("".join(plain), True))
                plain.clear()

        while True:
            c = self.peek()
            if not c:
                if end is None:
                    break
                raise Unclear("a quote is not closed")
            if c == end:
                self.i += 1
                break
            if c == "\\":
                n = self.peek(2)[1:]
                if n == "\n":
                    pass
                elif n and n in ('$`"\\' if end else "$`\\"):
                    plain.append(n)
                else:
                    plain.append("\\" + n)
                self.i += 2
            elif c == "`" or c == "$":
                flush()
                parts.append(self._backquote(True) if c == "`" else self._dollar(True))
            else:
                plain.append(c)
                self.i += 1
        flush()
        return tuple(parts)

    def _backquote(self, quoted: bool) -> Sub:
        self.i += 1
        out = []
        while True:
            c = self.peek()
            if not c:
                raise Unclear("a backquote is not closed")
            if c == "`":
                self.i += 1
                break
            if c == "\\" and self.peek(2)[1:] in ("`", "\\", "$", *('"' if quoted else "")):
                out.append(self.peek(2)[1])
                self.i += 2
                continue
            out.append(c)
            self.i += 1
        return Sub(self._inner("".join(out)).script(), quoted)

    def _until_paren(self) -> Seq:
        """Parse commands up to the matching ``)``, in place."""
        p = self._inner(self.s)
        p.i = self.i
        body = p.commands({")"})
        if p.peek() != ")":
            raise Unclear("a bracket is not closed")
        self.i = p.i + 1
        return body

    def _dollar(self, quoted: bool):
        rest = self.s[self.i + 1 : self.i + 3]
        if rest[:1] == "'" and not quoted:
            return self._ansi()
        if rest[:1] == '"' and not quoted:
            self.i += 2
            inner = self._quoted_until('"')
            if len(inner) > 1 or not all(isinstance(p, Lit) for p in inner):
                raise Unclear('$"..." with something in it')
            return Lit("".join(p.text for p in inner), True)
        if rest == "((":
            got = self._arith(self.i + 3, quoted)
            if got:
                return got
        if rest[:1] == "(":
            self.i += 2
            return Sub(self._until_paren(), quoted)
        if rest[:1] == "{":
            return self._braces(quoted)
        m = NAME.match(self.s, self.i + 1)
        if m:
            self.i = m.end()
            return Param(m[0], quoted=quoted, bare=True)
        if rest[:1] and rest[:1] in "@*#?-$!0123456789":
            self.i += 2
            return Param(rest[0], quoted=quoted)
        self.i += 1
        return Lit("$", quoted)

    def _arith(self, start: int, quoted: bool) -> Arith | None:
        depth, j = 2, start
        while j < len(self.s) and depth:
            depth += {"(": 1, ")": -1}.get(self.s[j], 0)
            j += 1
        if depth or self.s[j - 2 : j] != "))":
            return None
        text = self.s[start : j - 2]
        self.i = j
        inside = (
            tuple(p for p in self._inner(text)._quoted_until(None) if not isinstance(p, Lit))
            if "$" in text or "`" in text
            else ()
        )
        return Arith(text, quoted, inside)

    def _ansi(self) -> Lit:
        """$'...' with C escapes: a favourite for hiding what is written."""
        self.i += 2
        out = []
        simple = {
            "n": "\n",
            "t": "\t",
            "r": "\r",
            "a": "\a",
            "b": "\b",
            "e": "\x1b",
            "E": "\x1b",
            "f": "\f",
            "v": "\v",
            "\\": "\\",
            "'": "'",
            '"': '"',
            "?": "?",
        }
        while True:
            c = self.peek()
            if not c:
                raise Unclear("a quote is not closed")
            self.i += 1
            if c == "'":
                break
            if c != "\\":
                out.append(c)
                continue
            m = re.compile(
                r"x([0-9a-fA-F]{1,2})|u([0-9a-fA-F]{1,4})|U([0-9a-fA-F]{1,8})"
                r"|([0-7]{1,3})"
            ).match(self.s, self.i)
            if m:
                self.i = m.end()
                n = int(m[4], 8) & 255 if m[4] else int(m[1] or m[2] or m[3], 16)
                if n == 0 or n > 0x10FFFF or (n > 127 and not (m[2] or m[3])):
                    raise Unclear("an unusual character code")
                out.append(chr(n))
            elif self.peek() in simple and self.peek():
                out.append(simple[self.peek()])
                self.i += 1
            else:
                raise Unclear("an unknown escape")
        return Lit("".join(out), True)

    def _braces(self, quoted: bool) -> Param:
        self.i += 2
        lead = ""
        if self.peek() in ("#", "!") and self.peek(2)[1:] != "}":
            lead = self.peek()
            self.i += 1
        m = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|[0-9]+|[@*#?$!-]").match(self.s, self.i)
        if not m:
            raise Unclear("an unusual ${...}")
        name = m[0]
        self.i = m.end()
        if self.peek() == "[":
            end = self.s.find("]", self.i)
            if end < 0:
                raise Unclear("an unusual ${...}")
            name += self.s[self.i : end + 1]
            self.i = end + 1
        m = re.compile(r":[-=?+]|[-=?+]|##?|%%?|//?|\^\^?|,,?|:|@").match(self.s, self.i)
        op = m[0] if m else ""
        self.i += len(op)
        arg = self._quoted_or_plain_until_brace(quoted)
        if lead:
            op = lead + op
        return Param(name, op, arg, quoted)

    def _quoted_or_plain_until_brace(self, quoted: bool) -> Word:
        parts: list = []
        plain: list[str] = []

        def flush():
            if plain:
                parts.append(Lit("".join(plain), quoted))
                plain.clear()

        while True:
            c = self.peek()
            if not c:
                raise Unclear("a ${ is not closed")
            if c == "}":
                self.i += 1
                break
            if c == "\\":
                flush()
                parts.append(Lit(self.peek(2)[1:], True))
                self.i += 2
            elif c == "'" and not quoted:
                flush()
                parts.append(Lit(self._single(), True))
            elif c == '"':
                flush()
                self.i += 1
                parts += self._quoted_until('"')
            elif c in "$`":
                flush()
                parts.append(self._backquote(quoted) if c == "`" else self._dollar(quoted))
            else:
                plain.append(c)
                self.i += 1
        flush()
        return tuple(parts)

    # -- commands --

    def script(self) -> Seq:
        body = self.commands(set())
        if self.i < len(self.s):
            raise Unclear(f"an unexpected {self.peek()!r}")
        if self.waiting:
            raise Unclear("a here-document has no text")
        return body

    def keyword(self) -> str | None:
        """The reserved word at this point, if there is one."""
        for w in ("{", "}", "!", "[["):
            if self.s.startswith(w, self.i):
                after = self.s[self.i + len(w) : self.i + len(w) + 1]
                if not after or after in META:
                    return w
        m = NAME.match(self.s, self.i)
        if m and m[0] in RESERVED:
            after = self.s[m.end() : m.end() + 1]
            if not after or after in META:
                return m[0]
        return None

    def expect(self, word: str) -> None:
        self.space()
        if self.keyword() != word:
            raise Unclear(f"{word!r} is missing")
        self.i += len(word)

    def commands(self, stop: set[str]) -> Seq:
        """A list of commands, up to a closing bracket, a reserved word or the end."""
        items: list[tuple[str, Pipeline]] = []
        op = ""
        while True:
            self.space() if op in ("", ";", "&", "&&", "||") else self.blanks()
            c = self.peek()
            if not c or c == ")" or self.peek(2) == ";;" or self.keyword() in stop:
                if op in ("&&", "||"):
                    raise Unclear("a command is missing")
                return Seq(items)
            items.append((op, self.pipeline()))
            self.blanks()
            two, c = self.peek(2), self.peek()
            if two in ("&&", "||"):
                op = two
                self.i += 2
            elif two == ";;":
                return Seq(items)
            elif c and c in ";&":
                op = c
                self.i += 1
            elif c == "\n":
                op = ";"
            elif not c or c == ")":
                return Seq(items)
            else:
                raise Unclear(f"an unexpected {c!r}")

    def pipeline(self) -> Pipeline:
        negated = False
        while self.keyword() in ("!", "time"):
            negated ^= self.keyword() == "!"
            self.i += len(self.keyword())
            self.blanks()
            if self.peek(2) == "-p":
                self.i += 2
                self.blanks()
        commands = [self.command()]
        while True:
            self.blanks()
            if self.peek() != "|" or self.peek(2) == "||":
                return Pipeline(commands, negated)
            self.i += 2 if self.peek(2) == "|&" else 1
            self.space()
            commands.append(self.command())

    def command(self):
        start = self.i
        k = self.keyword()
        if k is None and self.peek() != "(":
            return self.simple()
        if self.peek(2) == "((":
            got = self._arith(self.i + 2, False)
            if got:
                c = Compound("test", words=[(got,)])
                return self._finish(c, start)
        if self.peek() == "(":
            self.i += 1
            c = Compound("subshell", parts=[self._until_paren()])
        elif k == "{":
            self.i += 1
            c = Compound("group", parts=[self.commands({"}"})])
            self.expect("}")
        elif k == "if":
            c = self._if()
        elif k in ("while", "until"):
            self.i += len(k)
            test = self.commands({"do"})
            c = Compound(k, parts=[test, self._do()])
        elif k == "for":
            c = self._for()
        elif k == "case":
            c = self._case()
        elif k == "[[":
            c = self._test()
        elif k == "function":
            self.i += len(k)
            self.blanks()
            m = re.compile(r"[^\s()<>;&|]+").match(self.s, self.i)
            if not m:
                raise Unclear("a function has no name")
            self.i = m.end()
            self.blanks()
            if self.peek() == "(":
                self._empty_brackets()
            return self._function(m[0])
        else:
            raise Unclear(f"an unexpected {k!r}")
        return self._finish(c, start)

    def _finish(self, c: Compound, start: int) -> Compound:
        while True:
            self.blanks()
            r = self.redirect()
            if not r:
                break
            c.redirects.append(r)
        c.text = self.s[start : self.i].strip()
        return c

    def _empty_brackets(self) -> None:
        self.i += 1
        self.blanks()
        if self.peek() != ")":
            raise Unclear("an unexpected bracket")
        self.i += 1

    def _function(self, name: str) -> Compound:
        self.space()
        return Compound("function", name=name, parts=[self.command()])

    def _do(self) -> Seq:
        self.expect("do")
        body = self.commands({"done"})
        self.expect("done")
        return body

    def _if(self) -> Compound:
        c = Compound("if")
        self.i += 2
        while True:
            test = self.commands({"then"})
            self.expect("then")
            c.parts.append((test, self.commands({"elif", "else", "fi"})))
            self.space()
            k = self.keyword()
            if k not in ("elif", "else", "fi"):
                raise Unclear("'fi' is missing")
            self.i += len(k)
            if k == "elif":
                continue
            if k == "else":
                c.otherwise = self.commands({"fi"})
                self.expect("fi")
            return c

    def _for(self) -> Compound:
        self.i += 3
        self.blanks()
        if self.peek(2) == "((":
            got = self._arith(self.i + 2, False)
            if not got:
                raise Unclear("an unusual loop")
            self.blanks()
            if self.peek() == ";":
                self.i += 1
            return Compound("while", parts=[Seq([]), self._do()], words=[(got,)])
        m = NAME.match(self.s, self.i)
        if not m:
            raise Unclear("a loop has no variable")
        self.i = m.end()
        self.space()
        words = None
        if self.s.startswith("in", self.i) and (self.peek(3)[2:] or " ") in META:
            self.i += 2
            words = []
            while True:
                self.blanks()
                if self.peek() == "" or self.peek() in ";\n":
                    break
                w = self.word()
                if not w:
                    raise Unclear("an unusual loop")
                words.append(w)
        self.blanks()
        if self.peek() == ";":
            self.i += 1
        return Compound("for", name=m[0], words=words, parts=[self._do()])

    def _case(self) -> Compound:
        self.i += 4
        self.blanks()
        c = Compound("case", words=[self.word()])
        self.space()
        if not re.compile(r"in(?=\s)").match(self.s, self.i):
            raise Unclear("'in' is missing")
        self.i += 2
        while True:
            self.space()
            if self.keyword() == "esac":
                self.i += 4
                return c
            if self.peek() == "(":
                self.i += 1
            while True:
                self.blanks()
                w = self.word()
                if not w:
                    raise Unclear("an unusual case")
                c.words.append(w)
                self.blanks()
                if self.peek() != "|":
                    break
                self.i += 1
            if self.peek() != ")":
                raise Unclear("an unusual case")
            self.i += 1
            c.parts.append(self.commands({"esac"}))
            if self.peek(2) == ";;":
                self.i += 3 if self.peek(3) == ";;&" else 2
            elif self.keyword() != "esac":
                raise Unclear("'esac' is missing")

    def _test(self) -> Compound:
        """[[ ... ]]: nothing in it changes anything, except substitutions."""
        self.i += 2
        words = []
        while True:
            self.space()
            if self.peek(2) == "]]":
                self.i += 2
                return Compound("test", words=words)
            if not self.peek():
                raise Unclear("']]' is missing")
            if self.peek() in "()&|<>":
                self.i += 1
                continue
            w = self.word()
            if not w:
                raise Unclear("an unusual [[ ]]")
            words.append(w)

    def redirect(self) -> Redirect | None:
        m = re.compile(r"(\d*|\{[A-Za-z_]\w*\})(<<<|<<-|<<|<&|<>|<|&>>|&>|>>|>&|>\||>)").match(
            self.s, self.i
        )
        if not m or (m[2] in "<>" and self.s[m.end() : m.end() + 1] == "(" and not m[1]):
            return None
        self.i = m.end()
        self.blanks()
        target = self.word()
        if not target:
            raise Unclear("a redirection has no target")
        r = Redirect(m[2], target, m[1])
        if m[2] in ("<<", "<<-"):
            self.waiting.append(r)
        elif m[2] == "<<<":
            r.body = target
        return r

    def simple(self) -> Simple | Compound:
        start = self.i
        c = Simple([], [], [])
        while True:
            self.blanks()
            r = self.redirect()
            if r:
                c.redirects.append(r)
                continue
            ch = self.peek()
            if not ch or ch in "\n;&|)":
                break
            if ch == "(":
                if len(c.words) == 1 and not c.assigns and self._is_name(c.words[0]):
                    self._empty_brackets()
                    return self._function(c.words[0][0].text)
                raise Unclear("an unexpected bracket")
            m = re.compile(r"([A-Za-z_]\w*)(\[[^\]]*\])?(\+?)=").match(self.s, self.i)
            if m and not c.words:
                self.i = m.end()
                if m[2]:
                    raise Unclear("an assignment to part of an array")
                if self.peek() == "(":
                    c.assigns.append((m[1], self._array(), bool(m[3])))
                else:
                    c.assigns.append((m[1], self.word(), bool(m[3])))
                continue
            w = self.word()
            if not w:
                raise Unclear(f"an unexpected {ch!r}")
            c.words.append(w)
        if not (c.words or c.assigns or c.redirects):
            raise Unclear("a command is missing")
        c.text = self.s[start : self.i].strip()
        return c

    @staticmethod
    def _is_name(w: Word) -> bool:
        return len(w) == 1 and isinstance(w[0], Lit) and not w[0].quoted

    def _array(self) -> list[Word]:
        self.i += 1
        out = []
        while True:
            self.space()
            if self.peek() == ")":
                self.i += 1
                return out
            w = self.word()
            if not w:
                raise Unclear("an unusual array")
            out.append(w)


def parse(text: str) -> Seq:
    try:
        return Parser(text).script()
    except RecursionError:
        raise Unclear("nested too deeply") from None
