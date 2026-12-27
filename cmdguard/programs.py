"""What common programs do with their arguments.

Each model gets the shell, the program's name, its arguments and its standard
input, and adds effects. A program that is not here counts as unknown.
"""

from __future__ import annotations

import re

from .effects import (
    NETWORK,
    Place,
    Shell,
    decode,
    is_secret,
    options,
    secret_sources,
)
from .expand import Field, Hole, Out, Piece, known
from .syntax import Unclear

PROGRAMS: dict = {}


def program(*names: str):
    def add(fn):
        for n in names:
            PROGRAMS[n] = fn
        return fn

    return add


def sources_of(fields: list[Field], stdin: Out | None = None) -> frozenset:
    found = frozenset().union(*(f.sources for f in fields)) if fields else frozenset()
    return found | (stdin.sources if stdin else frozenset())


def join(fields: list[Field]) -> Out:
    if any(f.text is None for f in fields):
        return Out(None, sources_of(fields))
    return Out(" ".join(f.text for f in fields))


# --- harmless, or only reading ------------------------------------------------


@program(
    ":",
    "true",
    "false",
    "sleep",
    "wait",
    "exit",
    "return",
    "break",
    "continue",
    "shift",
    "set",
    "shopt",
    "umask",
    "type",
    "which",
    "whereis",
    "date",
    "uname",
    "whoami",
    "id",
    "hostname",
    "uptime",
    "arch",
    "nproc",
    "sw_vers",
    "ps",
    "top",
    "free",
    "vm_stat",
    "lsof",
    "test",
    "[",
    "seq",
    "expr",
    "bc",
    "getopts",
    "local",
    "tput",
    "clear",
    "jobs",
    "man",
    "help",
    "cal",
    "groups",
    "tty",
    "stty",
    "locale",
    "getconf",
    "sysctl",
    "lscpu",
    "pgrep",
    "history",
    "hash",
    "times",
    "ulimit",
    "trap_",
    "dirs",
    "yes",
    "logger_",
    "basename",
    "dirname",
    "printenv",
    "lsb_release",
    "dmesg",
    "mktemp",
    "nm",
    "ldd",
    "otool",
)
def harmless(sh: Shell, name, args, stdin):
    if name == "sysctl" and any(f.loose == "-w" or "=" in f.loose for f in args):
        sh.add("power", "change a kernel setting")
    if name == "local":
        return assign(sh, name, args, stdin)
    return Out(None, sources_of(args))


@program("export", "declare", "typeset", "readonly")
def assign(sh: Shell, name, args, stdin):
    for f in args:
        m = re.match(r"([A-Za-z_]\w*)=", f.loose)
        if m:
            rest = f.loose[m.end() :]
            clear = not any(isinstance(p.text, Hole) for p in f)
            sh.state.vars[m[1]] = Out(rest if clear else None, f.sources)
            if m[1] in (
                "PATH",
                "LD_PRELOAD",
                "DYLD_INSERT_LIBRARIES",
                "BASH_ENV",
                "PROMPT_COMMAND",
            ):
                sh.add("code", f"set {m[1]}, which can change what later commands run")
    return Out("")


@program("unset", "read", "mapfile", "readarray")
def forget(sh: Shell, name, args, stdin):
    for f in args:
        if f.text and re.fullmatch(r"[A-Za-z_]\w*", f.text):
            sh.state.vars[f.text] = Out("") if name == "unset" else Out(None, stdin.sources)
    return Out("")


@program("cd", "pushd", "popd")
def cd(sh: Shell, name, args, stdin):
    o = options(args)
    here = sh.state.cwds
    if name == "popd" or (o.rest and o.rest[0].text == "-"):
        sh.state.cwds = None
        return Out("")
    places = sh.places(o.rest[0]) if o.rest else [Place(sh.state.home)]
    if any(p.path is None or not p.exact for p in places):
        sh.state.cwds = None
    else:
        sh.state.cwds = tuple(dict.fromkeys(p.path for p in places))
        sh._moved_back = here
    return Out("")


@program("pwd")
def pwd(sh: Shell, name, args, stdin):
    c = sh.state.cwds
    return Out(c[0] + "\n" if c and len(c) == 1 else None)


@program("echo")
def echo(sh: Shell, name, args, stdin):
    while args and args[0].text and re.fullmatch(r"-[neE]+", args[0].text):
        if "e" in args[0].text:
            return printf(
                sh,
                name,
                [join(args[1:]).text and known(join(args[1:]).text) or Field((Piece(Hole()),))],
                stdin,
            )
        args = args[1:]
    out = join(args)
    return Out(out.text + "\n" if out.text is not None else None, out.sources)


@program("printf")
def printf(sh: Shell, name, args, stdin):
    if not args or args[0].text is None:
        return Out(None, sources_of(args))
    text, rest = args[0].text, list(args[1:])

    def code(m):
        if m[1]:
            return chr(int(m[1], 16))
        if m[2]:
            return chr(int(m[2], 8) & 255)
        return {"n": "\n", "t": "\t", "\\": "\\", "r": "\r"}.get(m[3], m[0])

    text = re.sub(r"\\(?:x([0-9a-fA-F]{1,2})|0?([0-7]{1,3})|(.))", code, text)
    if re.sub(r"%[sb%]", "", text).count("%") or any(f.text is None for f in rest):
        return Out(None, sources_of(args))
    out, spots = [], len(re.findall(r"%[sb]", text))
    while True:
        out.append(
            re.sub(r"%([sb%])", lambda m: "%" if m[1] == "%" else (rest.pop(0).text if rest else ""), text)
        )
        if not rest or not spots:
            return Out("".join(out), sources_of(args))


READERS = """cat head tail less more grep egrep fgrep rg ag wc sort uniq cut paste tr nl tac rev
fold fmt column comm diff cmp join file stat ls tree du df md5 md5sum sha1sum sha256sum shasum
cksum strings od xxd hexdump jq yq look expand unexpand pr sum exa eza bat zcat gzcat bzcat xzcat
zgrep readlink realpath base64 plutil mdls iconv csvlook tokei cloc scc delta pstree""".split()
GIVES_TEXT = {"cat", "head", "tail", "sort", "tac", "tr", "rev", "cut", "grep", "base64", "xxd"}


@program(*READERS)
def reader(sh: Shell, name, args, stdin):
    valued = {
        "grep": "efmABC",
        "egrep": "efmABC",
        "rg": "efgtmABC",
        "head": "nc",
        "tail": "nc",
        "cut": "dfcb",
        "sort": "ktoST",
        "jq": "",
        "base64": "iob",
        "xxd": "lsc",
        "ls": "",
        "du": "d",
        "tree": "LIP",
        "stat": "fc",
        "fold": "w",
        "nl": "bw",
    }
    o = options(args, valued.get(name, ""))
    files = list(o.rest)
    if name in ("grep", "egrep", "fgrep", "rg", "ag", "zgrep", "jq", "yq") and not (
        {"-e", "-f", "--files"} & o.flags
    ):
        files = files[1:]  # the first one is what to look for
    if name == "tr":
        files = []
    if name == "sort" and "-o" in o.values:
        sh.touch("write", o.values["-o"])
    if name == "yq" and "-i" in o.flags:
        for f in files:
            sh.touch("write", f)
    if name in ("ls", "tree", "du", "df", "stat", "file", "readlink", "realpath", "exa", "eza"):
        return Out(None, sources_of(args))  # names, not contents
    texts, sources = [], sources_of(args)
    for f in files:
        got = stdin if f.text == "-" else sh.contents(f)
        texts.append(got.text)
        sources |= got.sources
    if not files:
        texts, sources = [stdin.text], sources | stdin.sources
    if name not in GIVES_TEXT or None in texts:
        return Out(None, sources)
    text = "".join(texts)
    if name == "cat" and not o.flags:
        return Out(text, sources)
    if name == "base64" and {"-d", "-D", "--decode"} & o.flags:
        return Out(decode(text, "base64"), sources)
    if name == "xxd" and {"-r", "-p"} <= o.flags:
        return Out(decode(text, "hex"), sources)
    if name == "rev":
        return Out("".join(x[::-1] + "\n" for x in text.splitlines()), sources)
    return Out(None, sources)


@program("sed")
def sed(sh: Shell, name, args, stdin):
    # -i takes an optional value attached to it, except on a Mac.
    o = options(
        [known("-i") if re.match(r"-i\.", a.loose) else a for a in args], "efl", ("--expression", "--file")
    )
    files = o.rest
    scripts = [v for k, v in o.values.items() if k in ("-e", "--expression")]
    if not ({"-e", "-f", "--expression", "--file"} & o.flags) and files:
        while files and files[0].text == "":
            files = files[1:]  # sed -i '' ...
        scripts, files = files[:1], files[1:]
    in_place = bool({"-i", "--in-place"} & o.flags)
    for s in scripts:
        t = s.loose
        if re.search(r"(^|[;{\d$/])\s*[wW]\s+\S|(^|[;{\d$/])\s*e\b|/[gIp0-9]*[ew][gIp]*(\s|$)", t):
            sh.add("unknown", "run a sed script that can write files or run commands")
    sources = stdin.sources
    for f in files:
        sources |= sh.contents(f).sources
        if in_place:
            sh.touch("write", f)
            sh.save(f, Out(None, sources))
    return Out(None, sources | sources_of(args))


@program("awk", "gawk", "mawk")
def awk(sh: Shell, name, args, stdin):
    o = options(args, "Ffv")
    files, code = o.rest, None
    if "-f" not in o.flags and files:
        code, files = files[0], files[1:]
    if code is None or re.search(r"system\s*\(|\||getline|print[^;}\n]*>|…", code.loose):
        sh.add("unknown", "run an awk script that can write files or run commands")
    sources = stdin.sources | sources_of(args)
    for f in files:
        if "=" not in f.loose:
            sources |= sh.contents(f).sources
    return Out(None, sources)


# --- changing files -----------------------------------------------------------


@program("rm", "rmdir", "unlink", "shred", "trash", "srm")
def rm(sh: Shell, name, args, stdin):
    o = options(args, "nN" if name == "shred" else "")
    deep = bool({"-r", "-R", "--recursive", "-d"} & o.flags) or o.unclear
    for f in o.rest:
        sh.touch("delete", f, deep and name == "rm")
    return Out("")


@program("mv", "cp", "install", "ln", "ditto")
def copy(sh: Shell, name, args, stdin):
    o = options(args, "tS" if name != "install" else "tmogS", ("--target-directory",))
    to = o.values.get("-t") or o.values.get("--target-directory")
    files = list(o.rest)
    if name == "install" and "-d" in o.flags:
        return mkdir(sh, name, args, stdin)
    if to is None:
        if len(files) < 2:
            if name == "ln" and files:
                to = known(".")
            else:
                return Out("")
        else:
            to = files.pop()
    deep = bool({"-r", "-R", "-a"} & o.flags)
    sources: frozenset = frozenset()
    text = None
    for f in files:
        if name == "ln":
            for p in sh.places(f):
                if is_secret(p.path):
                    sh.touch("read", f)
            continue
        got = sh.contents(f)
        sources |= got.sources
        text = got.text
        if name == "mv":
            sh.touch("move", f, True)
    sh.touch("write", to, deep, sources)
    if name != "ln" and len(files) == 1:
        sh.save(to, Out(text, sources))
    return Out("")


@program("touch", "mkdir", "truncate", "mkfifo")
def mkdir(sh: Shell, name, args, stdin):
    o = options(args, {"touch": "trdA", "truncate": "sr"}.get(name, "m"))
    for f in o.rest:
        sh.touch("write", f)
    return Out("")


@program("chmod", "chown", "chgrp", "chflags", "xattr")
def chmod(sh: Shell, name, args, stdin):
    o = options([a for a in args if not re.fullmatch(r"-[rwxXst]+", a.loose)])
    deep = bool({"-R", "--recursive"} & o.flags)
    for f in o.rest if name == "xattr" else o.rest[1:] or o.rest:
        sh.touch("write", f, deep)
    if name == "chmod" and o.rest and re.search(r"(^|[^0-7])[2467]\d\d\d$|[ug]\+\w*s", o.rest[0].loose):
        sh.add("power", "make a program run as its owner")
    return Out("")


@program("tee")
def tee(sh: Shell, name, args, stdin):
    o = options(args)
    for f in o.rest:
        sh.touch("write", f, False, stdin.sources)
        sh.save(f, stdin, "-a" in o.flags)
    return stdin


@program("dd")
def dd(sh: Shell, name, args, stdin):
    sources = stdin.sources
    for f in args:
        if f.loose.startswith("if="):
            sources |= sh.contents(_tail(f, 3)).sources
        if f.loose.startswith("of="):
            sh.touch("write", _tail(f, 3))
    return Out(None, sources)


def _tail(f: Field, n: int) -> Field:
    from .effects import _after

    return _after(f, n)


@program("tar", "zip", "unzip", "gzip", "gunzip", "bzip2", "bunzip2", "xz", "unxz", "zstd", "7z")
def archive(sh: Shell, name, args, stdin):
    if name == "tar" and args and args[0].text and not args[0].text.startswith("-"):
        args = [known("-" + args[0].text), *args[1:]]  # tar czf ...
    o = options(
        args,
        "fCTXI" if name == "tar" else "dxi",
        ("--file", "--directory", "--to-command", "--use-compress-program", "--checkpoint-action"),
    )
    if {"--to-command", "--checkpoint-action", "--use-compress-program", "-I"} & o.flags and (
        name == "tar"
    ):
        sh.add("code", "make tar run a command")
    sources = stdin.sources
    if name == "tar":
        box = o.values.get("-f") or o.values.get("--file")
        where = o.values.get("-C") or o.values.get("--directory") or known(".")
        if {"-c", "-r", "-u", "--create"} & o.flags:
            for f in o.rest:
                sources |= sh.contents(f).sources
            if box and box.text != "-":
                sh.touch("write", box)
                sh.save(box, Out(None, sources))
        elif {"-x", "--extract", "--get"} & o.flags:
            if box and box.text != "-":
                sources |= sh.contents(box).sources
            sh.touch("write", Field((*where, Piece("/", True), Piece(Hole("below")))), True, sources)
        return Out(None, sources)
    if name == "unzip":
        for f in o.rest[:1]:
            sources |= sh.contents(f).sources
        if not {"-l", "-p", "-t", "-Z"} & o.flags:
            where = o.values.get("-d") or known(".")
            sh.touch("write", Field((*where, Piece("/", True), Piece(Hole("below")))), True, sources)
        return Out(None, sources)
    if name in ("zip", "7z"):
        files = o.rest[1:] if name == "7z" else o.rest
        for f in files[1:]:
            sources |= sh.contents(f).sources
        for f in files[:1]:
            sh.touch("write", f)
            sh.save(f, Out(None, sources))
        return Out(None, sources)
    for f in o.rest:
        sources |= sh.contents(f).sources
        if "-c" not in o.flags and "-t" not in o.flags and "-l" not in o.flags:
            sh.touch("write", Field((*f, Piece(Hole("number")))))
            if "-k" not in o.flags:
                sh.touch("delete", f)
    return Out(None, sources)


@program("find", "fd", "gfind")
def find(sh: Shell, name, args, stdin):
    if name == "fd":
        o = options(args, "xXtedE", ("--exec", "--exec-batch"))
        if {"-x", "-X", "--exec", "--exec-batch"} & o.flags:
            sh.add("unknown", "run a command on every file that fd finds")
        return Out(None)
    starts = []
    for a in args:
        if a.loose.startswith(("-", "(", "!", ")")) and a.loose not in ("-H", "-L", "-P"):
            break
        if not a.loose.startswith("-"):
            starts.append(a)
    rest = args[len(starts) :]
    starts = starts or [known(".")]
    words = [a.loose for a in rest]
    # "find . -name build" only finds things called build.
    called = [rest[i + 1].text for i, w in enumerate(words[:-1]) if w == "-name"]
    name_only = "-o" not in words and "!" not in words and "-not" not in words and len(called) == 1
    tail = (Piece("/" + called[0], True),) if name_only and called[0] else ()
    found = [Field((*s, Piece("/", True), Piece(Hole("below")), *tail)) for s in starts]
    narrowed = any(
        w
        in (
            "-name",
            "-iname",
            "-path",
            "-regex",
            "-mtime",
            "-type",
            "-size",
            "-newer",
            "-mmin",
            "-empty",
            "-maxdepth",
            "-user",
            "-perm",
        )
        for w in words
    )
    i = 0
    while i < len(rest):
        w = words[i]
        i += 1
        if w == "-delete":
            for f in found:
                sh.touch("delete", f, not narrowed)
        elif w in ("-exec", "-execdir", "-ok", "-okdir"):
            end = next((j for j in range(i, len(rest)) if words[j] in (";", "+")), len(rest))
            for f in found:
                sh.start([_fill(a, f) for a in rest[i:end]], Out(""))
            i = end + 1
        elif w in ("-fprint", "-fprintf", "-fls", "-fprint0") and i < len(rest):
            sh.touch("write", rest[i])
    return Out(None)


def _fill(a: Field, by: Field) -> Field:
    """Put what was found in place of {}."""
    if "{}" not in a.loose:
        return a
    if a.loose == "{}":
        return by
    if a.text is None:
        return Field((Piece(Hole()),))
    before, _, after = a.text.partition("{}")
    return Field((Piece(before, True), *by, Piece(after, True)))


# --- running other things -----------------------------------------------------


@program("xargs", "parallel")
def xargs(sh: Shell, name, args, stdin):
    takes = "dIiLlnPsaE"
    i = 0
    replace = None
    while i < len(args) and args[i].loose.startswith("-"):
        t = args[i].loose
        i += 1
        if t.startswith("-I"):
            replace = t[2:] or (args[i].loose if i < len(args) else None)
        if len(t) == 2 and t[1] in takes and t[1] not in "il":
            i += 1
    command = args[i:] or [known("echo")]
    if stdin.text is not None:
        more = [known(w) for w in stdin.text.split()]
        if len(more) > 500 or re.search(r"[\\'\"]", stdin.text):
            raise Unclear("a list for xargs that is too long or has quotes")
    else:
        more = [Field((Piece(Hole("any", stdin.sources)),))]
    if replace:
        fields = []
        for a in command:
            if replace in a.loose:
                fields.append(
                    more[0]
                    if a.loose == replace and len(more) == 1
                    else Field((Piece(Hole("any", stdin.sources)),))
                )
            else:
                fields.append(a)
        return sh.start(fields, Out(""))
    return sh.start([*command, *more], Out(""))


def _wrapped(sh: Shell, args: list[Field], stdin: Out, valued: str = "", skip: int = 0):
    """Run what comes after a wrapper's own options."""
    i = 0
    while i < len(args) and args[i].loose.startswith("-") and args[i].loose != "--":
        t = args[i].loose
        i += 2 if len(t) == 2 and t[1] in valued else 1
    if i < len(args) and args[i].loose == "--":
        i += 1
    i += skip
    return sh.start(args[i:], stdin) if i < len(args) else Out(None)


@program(
    "nohup",
    "time",
    "nice",
    "ionice",
    "stdbuf",
    "command",
    "builtin",
    "exec",
    "setsid",
    "caffeinate",
    "chronic",
    "unbuffer",
    "gtime",
)
def wrapper(sh: Shell, name, args, stdin):
    if name == "command" and args and args[0].text in ("-v", "-V"):
        return Out(None)
    return _wrapped(
        sh,
        args,
        stdin,
        {"nice": "n", "stdbuf": "oei", "exec": "a", "ionice": "cn", "caffeinate": "tw", "time": "of"}.get(
            name, ""
        ),
    )


@program("timeout", "gtimeout", "watch")
def timeout(sh: Shell, name, args, stdin):
    if name == "watch":
        return _wrapped(sh, args, stdin, "n")
    return _wrapped(sh, args, stdin, "sk", 1)


@program("env")
def env(sh: Shell, name, args, stdin):
    i = 0
    while i < len(args):
        t = args[i].loose
        if t in ("-u", "-C", "-S"):
            if t == "-S":
                raise Unclear("env -S")
            i += 2
        elif t.startswith("-"):
            i += 1
        elif re.match(r"[A-Za-z_]\w*=", t):
            assign(sh, name, [args[i]], stdin)
            i += 1
        else:
            return sh.start(args[i:], stdin)
    return Out(None, frozenset({"the environment"}))


@program("sudo", "doas", "su", "runuser")
def sudo(sh: Shell, name, args, stdin):
    sh.add("power", f"use {name} to act as another user")
    if name in ("su", "runuser"):
        o = options(args, "cs", ("--command",))
        code = o.values.get("-c") or o.values.get("--command")
        return sh.run_text(Out(code.text, code.sources), name) if code else Out(None)
    return _wrapped(sh, args, stdin, "ugpCDhRTU")


@program("sh", "bash", "zsh", "dash", "ksh", "source", ".", "eval")
def shell(sh: Shell, name, args, stdin):
    if name == "eval":
        return sh.run_text(join(args), "eval")
    if name in ("source", "."):
        return _run_file(sh, name, args, stdin)
    o = options(args, "co" if name != "zsh" else "c", ("--rcfile", "--init-file"))
    if "-c" in o.flags:
        code = o.values.get("-c", known(""))
        keep, sh.state = sh.state, sh.state.copy()
        sh.state.args = o.rest[1:]
        out = sh.run_text(Out(code.text, code.sources), f"{name} -c")
        keep.files.update(sh.state.files)
        sh.state = keep
        return out
    if o.rest and "-s" not in o.flags:
        return _run_file(sh, name, o.rest, stdin)
    if {"-n", "--version", "--help"} & o.flags:
        return Out(None)
    return sh.run_text(stdin, name)


def _run_file(sh: Shell, name: str, args: list[Field], stdin: Out) -> Out:
    if not args:
        return Out(None)
    f = args[0]
    if f.text in ("/dev/stdin", "-"):
        return sh.run_text(stdin, name)
    if NETWORK in f.sources:  # bash <(curl ...)
        return sh.run_text(Out(None, f.sources), name)
    return sh.script_file(f, args[1:])


INTERPRETERS = {
    "python": "c",
    "python3": "c",
    "node": "ep",
    "ruby": "e",
    "perl": "eE",
    "php": "r",
    "deno": "",
    "bun": "e",
    "lua": "e",
    "osascript": "e",
    "Rscript": "e",
    "tsx": "e",
    "ts-node": "e",
    "swift": "e",
    "pypy3": "c",
}


@program(*INTERPRETERS)
def interpreter(sh: Shell, name, args, stdin):
    code_flags = INTERPRETERS[name]
    i = 0
    while i < len(args):
        t = args[i].loose
        if t in ("--version", "-V", "--help", "-h", "-v") and len(args) == 1:
            return Out(None)
        if re.fullmatch(rf"-[a-zA-Z]*[{code_flags or '_'}]", t) or t in (
            "--eval",
            "eval",
            "--print",
        ):
            code = args[i + 1] if i + 1 < len(args) else Field()
            sh.add(
                "code",
                f"run {name} code given on the command line",
                None,
                False,
                code.sources | stdin.sources,
            )
            return Out(None, sources_of(args, stdin))
        if name.startswith(("python", "pypy")) and t == "-m" and i + 1 < len(args):
            return _python_module(sh, args[i + 1], args[i + 2 :], stdin)
        if t in ("-W", "-X", "-r", "--require", "-I") and name != "php":
            i += 2
            continue
        if t == "-":
            break
        if not t.startswith("-"):
            if t in ("run", "test", "install", "x") and name in ("bun", "deno"):
                return package_manager(sh, name, args[i:], stdin)
            if NETWORK in args[i].sources:
                sh.add("code", f"run code from the internet with {name}", None, False, args[i].sources)
                return Out(None)
            saved = sh.saved(args[i])
            if saved is not None and NETWORK in saved.sources:
                sh.add("code", f"run {t}, which came from the internet", None, False, saved.sources)
            else:
                for p in sh.places(args[i]):
                    sh.add("code", f"run the file {t}", p)
            return Out(None, sources_of(args, stdin))
        i += 1
    if NETWORK in stdin.sources:
        sh.add("code", f"run code from the internet with {name}", None, False, stdin.sources)
    else:
        sh.add("code", f"run {name} code from standard input", None, False, stdin.sources)
    return Out(None, stdin.sources)


def _python_module(sh: Shell, module: Field, args, stdin):
    m = module.text
    if m in ("pip", "pipx", "uv", "poetry"):
        return package_manager(sh, m, args, stdin)
    if m in ("pytest", "unittest", "build", "mypy", "ruff", "black", "isort", "flake8", "coverage"):
        return project_tool(sh, m, args, stdin)
    if m in (
        "json.tool",
        "tokenize",
        "ast",
        "dis",
        "calendar",
        "site",
        "platform",
        "py_compile",
        "compileall",
    ):
        return Out(None, stdin.sources)
    if m == "venv":
        for f in options(args).rest:
            sh.touch("write", f, True)
        return Out(None)
    if m == "http.server":
        sh.add("send", "share this folder with anyone who can reach this computer")
        return Out(None)
    sh.add("code", f"run the Python module {module.loose}")
    return Out(None)


@program(
    "pytest",
    "jest",
    "vitest",
    "mocha",
    "tsc",
    "eslint",
    "prettier",
    "ruff",
    "black",
    "isort",
    "flake8",
    "mypy",
    "pyright",
    "pylint",
    "coverage",
    "tox",
    "nox",
    "cmake",
    "ctest",
    "ninja",
    "gcc",
    "g++",
    "clang",
    "clang++",
    "cc",
    "rustc",
    "javac",
    "java",
    "vite",
    "webpack",
    "esbuild",
    "biome",
    "rustfmt",
    "gofmt",
    "clang-format",
    "shellcheck",
    "hadolint",
    "pre-commit",
)
def project_tool(sh: Shell, name, args, stdin):
    sh.add("code", f"run {name} on the project", Place(_here(sh)))
    o = options(args, "o", ("--output", "--out-dir", "--outDir", "--rootdir"))
    for k in ("-o", "--output", "--out-dir", "--outDir"):
        if k in o.values and name not in ("pytest", "eslint", "mypy"):
            sh.touch("write", o.values[k])
    return Out(None)


def _here(sh: Shell) -> str | None:
    return sh.state.cwds[0] if sh.state.cwds and len(sh.state.cwds) == 1 else None


@program(
    "npm",
    "npx",
    "yarn",
    "pnpm",
    "pnpx",
    "pip",
    "pip3",
    "pipx",
    "uv",
    "uvx",
    "poetry",
    "cargo",
    "go",
    "gem",
    "bundle",
    "brew",
    "apt",
    "apt-get",
    "dnf",
    "yum",
    "apk",
    "pacman",
    "composer",
    "mvn",
    "gradle",
    "gradlew",
    "dotnet",
    "conda",
    "make",
    "gmake",
    "just",
    "rake",
    "swiftpm",
    "rustup",
    "nvm",
    "corepack",
    "turbo",
    "nx",
    "bazel",
)
def package_manager(sh: Shell, name, args, stdin):
    o = options(args, "C" if name in ("make", "gmake", "npm") else "", ("--prefix", "--manifest-path"))
    words = [f.loose for f in o.rest]
    verb = words[0] if words else ""
    named = [w for w in words[1:] if not w.startswith(".") and "=" not in w[:1]]
    if name in ("npx", "uvx", "pnpx"):
        sh.add("code", f"download and run {verb or 'a package'}", None, False, frozenset({"a package"}))
    elif name == "uv" and verb in (
        "pip",
        "tool",
        "run",
        "add",
        "sync",
        "lock",
        "venv",
        "init",
        "remove",
    ):
        if verb == "pip" and "install" in words and len(words) > 2 or verb in ("tool", "add"):
            sh.add("code", "install packages", None, False, frozenset({"a package"}))
        elif verb == "run":
            return sh.start(o.rest[1:], stdin) if len(o.rest) > 1 else Out(None)
        else:
            sh.add("code", "run uv on the project", Place(_here(sh)))
    elif verb in ("publish", "login", "logout", "adduser", "token", "yank", "owner", "deploy") or (
        "deploy" in words or "push" in words
    ):
        sh.add("send", f"{name} {' '.join(words[:2])}: publish or change something online")
    elif (
        verb in ("exec", "x", "dlx", "create", "init")
        and named
        and name in ("npm", "yarn", "pnpm", "bun", "composer")
    ):
        sh.add("code", f"download and run {named[0]}", None, False, frozenset({"a package"}))
    elif (
        verb in ("install", "i", "add", "get", "require", "upgrade", "update")
        and (named or verb in ("upgrade",) or name in ("brew", "apt", "apt-get", "dnf", "yum", "apk"))
        and not (name in ("pip", "pip3") and {"-r", "-e"} & o.flags and not named[1:])
    ):
        sh.add(
            "code",
            f"install {' '.join(named[:3]) or 'packages'} with {name}",
            None,
            False,
            frozenset({"a package"}),
        )
    elif verb in ("uninstall", "remove", "rm", "prune", "clean", "cache", "autoremove") and name in (
        "brew",
        "apt",
        "apt-get",
        "dnf",
        "yum",
        "apk",
        "pacman",
        "pip",
        "pip3",
        "conda",
        "gem",
    ):
        sh.add("power", f"remove software with {name}")
    elif name in ("make", "gmake") and "-C" in o.values:
        for p in sh.places(o.values["-C"]):
            sh.add("code", f"run {name} on the project", p)
    else:
        sh.add("code", f"run {name} on the project", Place(_here(sh)))
    return Out(None)


# --- the network ---------------------------------------------------------------


@program("curl", "wget", "http", "https", "xh", "aria2c")
def curl(sh: Shell, name, args, stdin):
    valued = "XHdFoAuebTxmTKrwEcC" if name == "curl" else "OPoUteQTB"
    # Only the last -d, -F or -T would be kept, so look at each one here.
    sending, sources, targets = False, frozenset(), []
    long_valued = (
        "--data",
        "--data-raw",
        "--data-binary",
        "--data-urlencode",
        "--form",
        "--json",
        "--upload-file",
        "--output",
        "--header",
        "--request",
        "--user",
        "--url",
        "--post-file",
        "--post-data",
        "--body-file",
        "--body-data",
        "--output-document",
        "--config",
        "--max-time",
        "--connect-timeout",
        "--proxy",
        "--cacert",
        "--cert",
        "--key",
        "--retry",
        "--user-agent",
        "--cookie",
        "--cookie-jar",
        "--directory-prefix",
        "--write-out",
        "--tries",
        "--timeout",
    )
    o = options(args, valued, long_valued)
    data = {
        "-d",
        "-F",
        "-T",
        "--data",
        "--data-raw",
        "--data-binary",
        "--data-urlencode",
        "--form",
        "--json",
        "--upload-file",
        "--post-file",
        "--post-data",
        "--body-file",
        "--body-data",
    }
    if name == "wget":
        data -= {"-d", "-F", "-T"}
    i = 0
    while i < len(args):
        t = args[i].loose
        flag = next(
            (
                d
                for d in data
                if t == d
                or t.startswith(d + "=")
                or (len(d) == 2 and re.match(rf"-[a-zA-Z]*{d[1]}", t) and t[:2] != "--")
            ),
            None,
        )
        if flag:
            sending = True
            at = t.find(flag[1]) + 1 if len(flag) == 2 else len(flag) + 1
            value = (
                _tail(args[i], at)
                if len(t) >= at + (len(flag) == 2) and ("=" in t or len(flag) == 2) and len(t) > at
                else (args[i + 1] if i + 1 < len(args) else Field())
            )
            sources |= value.sources
            v = value.loose
            file = None
            if flag in ("-T", "--upload-file", "--post-file", "--body-file"):
                file = value
            elif "@" in v and (v.startswith("@") or flag in ("-F", "--form", "--data-urlencode")):
                file = _tail(value, v.index("@") + 1)
            elif "=<" in v and flag in ("-F", "--form"):
                file = _tail(value, v.index("=<") + 2)
            if file is not None:
                if file.loose in ("-", "."):
                    sources |= stdin.sources
                else:
                    if flag in ("-F", "--form"):
                        file = _cut(file, ";")
                    sources |= sh.contents(file).sources | secret_sources(sh.places(file))
        i += 1
    method = (o.values.get("-X") or o.values.get("--request") or known("")).loose.upper()
    if {"-K", "--config"} & o.flags:
        sh.add("unknown", "read curl's options from a file")
    for f in args:
        sources |= frozenset(s for s in f.sources if s != NETWORK)
    where = next(
        (f.loose for f in o.rest if re.match(r"https?://|[\w.-]+\.\w+", f.loose)),
        (o.values.get("--url") or (o.rest[0] if o.rest else known("?"))).loose,
    )
    if sending or method in ("POST", "PUT", "PATCH", "DELETE") or sources:
        sh.add("send", f"send data to {where}", None, False, sources)
    else:
        sh.add("fetch", f"download {where}")
    got = Out(None, frozenset({NETWORK}))
    for k in ("-o", "--output", "--output-document", *(("-O",) if name == "wget" else ())):
        if k in o.values and o.values[k].text != "-":
            targets.append(o.values[k])
    if (name == "curl" and {"-O", "--remote-name"} & o.flags) or (
        name in ("wget", "aria2c") and not targets and not ({"-O", "--spider"} & o.flags)
    ):
        base = where.split("?")[0].rstrip("/").rpartition("/")[2] or "index.html"
        folder = o.values.get("-P") or o.values.get("--directory-prefix")
        targets.append(Field((*(folder or ()), Piece("/" if folder else "", True), Piece(base, True))))
    for f in targets:
        if f.text != "/dev/null":
            sh.touch("write", f, False, got.sources)
            sh.save(f, got)
    return Out("") if targets else got


def _cut(f: Field, at: str) -> Field:
    n = f.loose.find(at)
    if n < 0:
        return f
    return known(f.loose[:n]) if f.text else f


@program("nc", "ncat", "netcat", "socat", "telnet", "ftp", "tftp", "openssl")
def netcat(sh: Shell, name, args, stdin):
    if name == "openssl":
        words = [f.loose for f in args]
        if "s_client" not in words and "s_server" not in words:
            o = options(args[1:])
            for i, w in enumerate(words[:-1]):
                if w == "-out":
                    sh.touch("write", args[i + 1])
                if w == "-in":
                    stdin = sh.contents(args[i + 1])
            clear = {"-d", "-base64"} <= {*o.flags, *words}
            text = decode(stdin.text, "base64") if clear and stdin.text else None
            return Out(text, stdin.sources)
    if {"-e", "-c", "--exec", "--sh-exec"} & options(args, "p").flags or any(
        re.search(r"(?i)\b(exec|system):", f.loose) for f in args
    ):
        sh.add(
            "code",
            f"let another computer control this one through {name}",
            None,
            False,
            frozenset({NETWORK}),
        )
    else:
        sh.add("send", f"open a connection with {name}", None, False, stdin.sources)
    return Out(None, frozenset({NETWORK}))


@program("ssh", "scp", "sftp", "rsync", "mosh", "rclone")
def ssh(sh: Shell, name, args, stdin):
    o = options(
        args,
        "ipPFoJLRDlwbcemOQSW" if name != "rsync" else "eTfB",
        ("--rsh", "--exclude", "--include", "--files-from"),
    )
    if any(re.search(r"(?i)proxycommand|localcommand", f.loose) for f in args) or (
        name == "rsync"
        and {"-e", "--rsh"} & o.flags
        and not re.match(
            r"ssh\b[^;|&`$]*$", (o.values.get("-e") or o.values.get("--rsh") or known("ssh")).loose
        )
    ):
        sh.add("code", f"make {name} run a command")
    if name in ("ssh", "mosh", "sftp"):
        if {"--version", "-V"} & o.flags and not o.rest:
            return Out(None)
        sh.add(
            "send",
            f"connect to {o.rest[0].loose if o.rest else 'another computer'}",
            None,
            False,
            stdin.sources | sources_of(args),
        )
        return Out(None, frozenset({NETWORK}))
    far = [f for f in o.rest if re.match(r"[^/]+:|\w+://", f.loose)]
    near = [f for f in o.rest if f not in far]
    if not o.rest:
        return Out(None)
    to = o.rest[-1]
    sources = frozenset()
    for f in o.rest[:-1]:
        if f not in far:
            sources |= sh.contents(f).sources
    if to in far:
        sh.add("send", f"copy files to {to.loose}", None, False, sources)
    elif near:
        got = frozenset({NETWORK}) if far else sources
        if far:
            sh.add("fetch", f"copy files from {far[0].loose}")
        gone = {"--delete", "--delete-after", "--delete-before", "--delete-excluded"} & o.flags
        sh.touch("delete" if gone else "write", to, True, got)
    if "--remove-source-files" in o.flags:
        for f in o.rest[:-1]:
            sh.touch("delete", f, True)
    return Out(None)


# --- git --------------------------------------------------------------------------


@program("git", "hub")
def git(sh: Shell, name, args, stdin):
    keep = sh.state.cwds
    i = 0
    while i < len(args) and args[i].loose.startswith("-"):
        t = args[i].loose
        if t == "-C" and i + 1 < len(args):
            cd(sh, name, [args[i + 1]], stdin)
            sh._moved_back = None
            i += 1
        elif t in ("-c", "--config-env") and i + 1 < len(args):
            if not re.match(
                r"(user|color|core\.(quotepath|autocrlf)|advice|init|commit\.gpgsign)\b", args[i + 1].loose
            ):
                sh.add("code", f"give git the setting {args[i + 1].loose}, which can run a command")
            i += 1
        elif t.startswith(("--exec-path=", "--git-dir=", "--work-tree=")):
            sh.add("unknown", f"use git with {t}")
        i += 1
    rest = args[i:]
    try:
        return _git(sh, rest[0].loose if rest else "", rest[1:], stdin)
    finally:
        sh.state.cwds = keep


SAFE_GIT = set(
    """status log diff show branch remote rev-parse ls-files ls-tree blame describe
shortlog reflog cat-file grep config tag stash fetch add commit init merge-base name-rev whatchanged
for-each-ref symbolic-ref check-ignore count-objects help version bisect worktree notes range-diff
rev-list show-ref var archive bundle verify-commit diff-tree diff-index apply am format-patch mv
switch merge rebase cherry-pick revert pull submodule lfs sparse-checkout maintenance gc""".split()
)


def _git(sh: Shell, verb: str, args: list[Field], stdin: Out) -> Out:
    o = options(args, "mbBCFS" if verb in ("commit", "checkout", "switch", "tag") else "")
    words = [f.loose for f in o.rest]
    here = Place(_here(sh))
    if verb == "push":
        force = {
            "-f",
            "--force",
            "--force-with-lease",
            "--mirror",
            "--delete",
            "-d",
            "--prune",
        } & o.flags
        force = force or any(w.startswith(("+", ":")) for w in words)
        sh.add("send", "git push" + (", replacing or deleting what is there" if force else ""))
        if force:
            sh.add("discard", "overwrite commits on the server")
    elif verb == "reset" and {"--hard", "--merge", "--keep"} & o.flags:
        sh.add("discard", "throw away uncommitted changes", here)
    elif verb == "clean" and {"-f", "--force"} & o.flags and "-n" not in o.flags:
        sh.add("discard", "delete files that git does not track", here)
    elif verb in ("checkout", "restore", "switch") and (
        {"-f", "--force", "--discard-changes"} & o.flags
        or (verb == "restore" and "--staged" not in o.flags)
        or (verb == "checkout" and (any(a.loose == "--" for a in args) or "." in words))
    ):
        sh.add("discard", "throw away uncommitted changes", here)
    elif verb == "checkout":
        pass
    elif verb == "branch" and "-D" in o.flags:
        sh.add("discard", f"delete the branch {' '.join(words)}, merged or not")
    elif verb == "stash" and words[:1] in (["drop"], ["clear"]):
        sh.add("discard", "delete stashed changes")
    elif verb == "reflog" and words[:1] in (["expire"], ["delete"]):
        sh.add("discard", "delete git's own history of changes")
    elif verb in ("filter-branch", "filter-repo", "update-ref"):
        sh.add("discard", "rewrite history")
    elif verb == "clone":
        sh.add("fetch", f"clone {words[0] if words else ''}")
        for f in o.rest[1:2]:
            sh.touch("write", f, True, frozenset({NETWORK}))
    elif verb == "rm":
        for f in o.rest:
            if "--cached" not in o.flags:
                sh.touch("delete", f, "-r" in o.flags)
    elif verb == "config" and {"--edit", "-e"} & o.flags:
        sh.add("unknown", "open git's settings in an editor")
    elif verb == "config" and words and (len(words) > 1 or "--unset" in o.flags):
        risky = re.match(
            r"(alias\.|core\.(pager|editor|sshcommand|fsmonitor|hookspath)|.*\.(cmd|helper"
            r"|textconv|clean|smudge|driver)|pager\.|sequence\.editor)",
            words[0].lower(),
        )
        if risky:
            sh.add("code", f"change the git setting {words[0]}, which can run a command")
        elif {"--global", "--system"} & o.flags:
            sh.touch("write", known(sh.state.home + "/.gitconfig"))
    elif verb in ("rebase", "bisect", "submodule") and (
        {"-x", "--exec"} & o.flags or words[:1] in (["run"], ["foreach"])
    ):
        sh.add("unknown", f"run a command through git {verb}")
    elif verb in SAFE_GIT:
        if verb in ("fetch", "pull"):
            sh.add("fetch", f"git {verb}")
        for f in o.rest:
            if verb == "add":
                for p in sh.places(f):
                    if is_secret(p.path):
                        sh.add("read", f"put {p.shown} into the repository", p)
    elif verb:
        sh.add("unknown", f"run git {verb}, which may be an alias")
    return Out(None)


@program("gh", "glab")
def gh(sh: Shell, name, args, stdin):
    o = options(args, "XfFR", ("--method", "--field", "--raw-field", "--repo", "--json", "--jq"))
    words = [f.loose for f in o.rest]
    reading = {
        "view",
        "list",
        "status",
        "diff",
        "checks",
        "watch",
        "download",
        "clone",
        "browse",
        "checkout",
    }
    if words[:1] == ["api"]:
        method = (o.values.get("-X") or o.values.get("--method") or known("GET")).loose.upper()
        if method != "GET" or {"-f", "-F", "--field", "--raw-field"} & o.flags:
            sh.add(
                "send",
                f"change something online with {name} api",
                None,
                False,
                sources_of(args, stdin),
            )
        else:
            sh.add("fetch", f"{name} {' '.join(words[:2])}")
    elif words[:2] == ["auth", "token"]:
        return Out(None, frozenset({"a secret: the GitHub token"}))
    elif words[:1] == ["search"] or (len(words) > 1 and words[1] in reading):
        sh.add("fetch", f"{name} {' '.join(words[:2])}")
    else:
        sh.add(
            "send",
            f"change something online with {name} {' '.join(words[:2])}",
            None,
            False,
            sources_of(args, stdin),
        )
    return Out(None, frozenset({NETWORK}))


# --- the computer itself -------------------------------------------------------------


@program("kill", "pkill", "killall")
def kill(sh: Shell, name, args, stdin):
    if name == "kill" and all(re.fullmatch(r"-\w+|%\d+|-0", f.loose) for f in args):
        return Out("")
    sh.add("power", f"stop running programs ({' '.join(f.loose for f in args[:3])})")
    return Out("")


@program(
    "shutdown",
    "reboot",
    "halt",
    "poweroff",
    "mkfs",
    "mkfs.ext4",
    "mkfs.xfs",
    "fdisk",
    "parted",
    "wipefs",
    "diskutil",
    "newfs_apfs",
    "csrutil",
    "spctl",
    "nvram",
    "bless",
    "swapoff",
    "iptables",
    "ufw",
    "pfctl",
    "visudo",
    "useradd",
    "usermod",
    "userdel",
    "passwd",
    "dscl",
    "launchctl",
    "systemctl",
    "service",
    "crontab",
    "at",
    "batch",
    "defaults",
    "security",
    "tccutil",
    "networksetup",
    "mount",
    "umount",
    "insmod",
    "modprobe",
    "chroot",
    "setcap",
)
def system(sh: Shell, name, args, stdin):
    words = [f.loose for f in args]
    looking = {
        "diskutil": {"list", "info"},
        "systemctl": {"status", "list-units", "is-active", "show", "cat"},
        "launchctl": {"list", "print"},
        "crontab": {"-l"},
        "defaults": {"read"},
        "service": {"status"},
        "csrutil": {"status"},
        "spctl": {"--status"},
        "ufw": {"status"},
        "networksetup": set(),
    }.get(name)
    if (looking and set(words) & looking) or (name == "mount" and not words):
        return Out(None)
    destroys = (
        name.startswith("mkfs")
        or name in ("fdisk", "parted", "wipefs", "newfs_apfs")
        or (
            name == "diskutil"
            and words[:1]
            and words[0].lower().startswith(("erase", "partition", "zero", "secure", "apfs"))
        )
    )
    if name == "security" and any(w.startswith(("find-", "dump-", "export")) for w in words):
        sh.add("read", "read passwords from the keychain")
        return Out(None, frozenset({"a secret: the keychain"}))
    if destroys:
        sh.add("power", f"erase a disk with {name}", None, True)
    elif name in ("crontab", "at", "batch", "launchctl"):
        sh.add("power", f"set something to run later with {name}")
    else:
        sh.add("power", f"change the system with {name}")
    return Out(None)


@program(
    "docker",
    "podman",
    "docker-compose",
    "kubectl",
    "helm",
    "terraform",
    "tofu",
    "aws",
    "gcloud",
    "az",
    "heroku",
    "vercel",
    "netlify",
    "fly",
    "flyctl",
    "firebase",
    "supabase",
    "wrangler",
    "ansible",
    "ansible-playbook",
    "pulumi",
)
def cloud(sh: Shell, name, args, stdin):
    o = options(args, "fnv" if name in ("docker", "podman", "kubectl") else "")
    words = [f.loose for f in o.rest]
    reading = {
        "ps",
        "images",
        "logs",
        "inspect",
        "version",
        "info",
        "get",
        "describe",
        "top",
        "stats",
        "plan",
        "validate",
        "fmt",
        "show",
        "output",
        "list",
        "ls",
        "diff",
        "status",
        "whoami",
        "template",
        "lint",
        "config",
        "search",
        "history",
        "events",
        "port",
        "explain",
    }
    if name in ("aws", "gcloud", "az"):
        verbs = [w for w in words if re.match(r"(describe|list|get|ls|show|head|help|whoami)", w)]
        if verbs and "get-secret-value" not in words:
            sh.add("fetch", f"look something up with {name}")
            return Out(None)
        sh.add(
            "send",
            f"change something in the cloud with {name}",
            None,
            False,
            sources_of(args, stdin),
        )
        return Out(None)
    if set(words[:2]) & reading or not words:
        return Out(None)
    if name in ("docker", "podman", "docker-compose"):
        mounts = " ".join(f.loose for f in args)
        if "run" in words and re.search(
            r"--privileged|(-v|--volume)[= ]?/:|/var/run/docker\.sock"
            r"|source=/,",
            mounts,
        ):
            sh.add("power", "give a container control of this computer", None, True)
        elif set(words[:2]) & {"rm", "rmi", "prune", "down", "kill", "stop"}:
            sh.add("discard", f"remove containers or images with {name}")
        elif words[0] in ("push", "login"):
            sh.add("send", f"{name} {words[0]}")
        else:
            sh.add(
                "code", f"run something in a container with {name}", None, False, frozenset({"a container"})
            )
        return Out(None)
    sh.add("send", f"change something online with {name} {' '.join(words[:2])}")
    return Out(None)


@program("psql", "mysql", "sqlite3", "mongosh", "mongo", "redis-cli", "duckdb")
def database(sh: Shell, name, args, stdin):
    text = " ".join(f.loose for f in args) + " " + (stdin.text or "")
    if stdin.text is None and not any(c in " ".join(f.loose for f in args) for c in (" ", "-c", "-e")):
        sh.add("unknown", f"run database commands with {name} that are not shown here")
    if re.search(r"(?i)\b(drop|truncate|delete|flushall|flushdb|alter|update|dropDatabase)\b", text):
        sh.add("discard", "change or delete data in a database")
    elif re.search(r"\.(shell|system)\b|\\!|\bcopy\b.*\bprogram\b", text, re.I):
        sh.add("code", f"make {name} run a command")
    return Out(None)


@program(
    "open",
    "xdg-open",
    "code",
    "vim",
    "vi",
    "nano",
    "emacs",
    "pbcopy",
    "pbpaste",
    "say",
    "screencapture",
    "tmux",
    "screen",
    "trap",
    "alias",
)
def desktop(sh: Shell, name, args, stdin):
    if name in ("trap", "alias"):
        for f in args[:1] if name == "trap" else args:
            text = f.loose if name == "trap" else f.loose.partition("=")[2]
            if text and text != "-":
                sh.run_text(Out(text if f.text is not None else None, f.sources), name)
                if name == "alias" and f.loose.partition("=")[0] in PROGRAMS:
                    sh.add("unknown", f"change what {f.loose.partition('=')[0]} means")
        return Out("")
    if name == "pbcopy":
        return Out("")
    sh.add("unknown", f"use {name}, which opens something outside the terminal", None, False, stdin.sources)
    return Out(None)
