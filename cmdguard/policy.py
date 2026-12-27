"""Turns effects into an answer: allow, ask a person, or deny.

* deny: there is no good reason for an agent to do this
* ask: it could be fine, but a person should decide
* allow: it stays inside the project, or only looks at things
"""

from __future__ import annotations

import os
import posixpath
import re
from dataclasses import dataclass, field

from .effects import NETWORK, SECRET, Effect, Place, evaluate, is_secret
from .syntax import Unclear

ALLOW, ASK, DENY = "allow", "ask", "deny"
RANK = {ALLOW: 0, ASK: 1, DENY: 2}

# Folders that a build makes again.
REBUILT = {
    "node_modules",
    "dist",
    "build",
    "target",
    "out",
    "coverage",
    ".next",
    ".cache",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".venv",
    "venv",
    ".tox",
    ".turbo",
    ".parcel-cache",
    "htmlcov",
    ".nyc_output",
    "tmp",
    ".gradle",
    ".eggs",
}
STARTUP = re.compile(
    r"/\.(bashrc|bash_profile|bash_login|bash_logout|profile|zshrc|zshenv|zprofile|zlogin|gitconfig"
    r"|vimrc|inputrc|npmrc|pypirc|curlrc|wgetrc)$|/\.(ssh|aws|gnupg|kube|docker)(/|$)"
    r"|/Library/Launch(Agents|Daemons)(/|$)|/\.config/(autostart|systemd|fish|git)(/|$)"
)
SYSTEM = (
    "/bin",
    "/sbin",
    "/usr",
    "/etc",
    "/var",
    "/lib",
    "/lib64",
    "/boot",
    "/dev",
    "/proc",
    "/sys",
    "/opt",
    "/root",
    "/System",
    "/Library",
    "/Applications",
    "/private/etc",
    "/private/var",
)


@dataclass(frozen=True)
class Reason:
    verdict: str
    text: str


@dataclass
class Decision:
    verdict: str
    reasons: list[Reason]
    effects: list[Effect] = field(repr=False, default_factory=list)

    @property
    def message(self) -> str:
        worst = [r.text for r in self.reasons if r.verdict == self.verdict]
        return "; ".join(dict.fromkeys(worst))


def inside(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("/") + "/")


class Policy:
    def __init__(self, project: str, home: str | None = None, resolve=os.path.realpath):
        """``resolve`` follows links, so a link that leads out of the project counts as outside."""
        self.project = posixpath.normpath(project)
        self.home = posixpath.normpath(home or os.path.expanduser("~"))
        self.resolve = resolve
        self.real_project = resolve(self.project)
        self.real_home = resolve(self.home)
        temporary = [
            "/tmp",
            "/private/tmp",
            "/var/tmp",
            "/private/var/tmp",
            "/private/var/folders",
            "/var/folders",
        ]
        self.temporary = [t for t in temporary if not inside(self.project, t)]

    def decide(self, command: str, cwd: str | None = None) -> Decision:
        try:
            effects = evaluate(command, cwd or self.project, self.home)
        except Unclear as e:
            return Decision(ASK, [Reason(ASK, f"this command could not be understood: {e}")])
        except Exception as e:  # noqa: BLE001 - a mistake in here must never let something through
            return Decision(ASK, [Reason(ASK, f"cmdguard failed on this command ({type(e).__name__})")])
        reasons = [r for e in effects for r in self.judge(e)]
        verdict = max((r.verdict for r in reasons), key=RANK.get, default=ALLOW)
        return Decision(verdict, reasons, effects)

    # -- one effect --

    def judge(self, e: Effect) -> list[Reason]:
        return getattr(self, f"_{e.kind}")(e)

    def _where(self, p: Place) -> str:
        """project, temporary, home, system, outside or anywhere."""
        if p.path is None:
            return "anywhere"
        path = self.resolve(p.path)
        if inside(path, self.real_project):
            return "project"
        if any(inside(path, t) and path != t for t in self.temporary) or (
            not p.exact and path in self.temporary
        ):
            return "temporary"
        if inside(path, self.real_home):
            return "home"
        if path == "/" or any(inside(path, s) for s in SYSTEM):
            return "system"
        return "outside"

    def _delete(self, e: Effect) -> list[Reason]:
        where, p = self._where(e.place), e.place
        if where == "anywhere":
            if e.deep:
                return [
                    Reason(
                        ASK,
                        f"it deletes {p.shown}, and that part is not known until it runs. "
                        "If it is empty, this could delete far too much",
                    )
                ]
            return [Reason(ASK, f"it deletes {p.shown}, which is not known until it runs")]
        path = self.resolve(p.path)
        if p.last and inside(path, self.real_project):
            if p.last in REBUILT:
                return []
            return [Reason(ASK, f"it deletes everything called {p.last} in the project")]
        above = inside(self.real_project, path) or inside(self.real_home, path)
        if above and (e.deep or not p.exact or path != self.real_project):
            if path == self.real_project and not e.deep:
                return [Reason(ASK, f"it deletes many files in the project ({p.shown})")]
            what = "the whole project" if path == self.real_project else path
            return [Reason(DENY, f"it deletes {what}")]
        if where == "system":
            return [Reason(DENY, f"it deletes part of the system ({p.shown})")]
        if where in ("home", "outside"):
            return [Reason(DENY if e.deep else ASK, f"it deletes {p.shown}, outside the project")]
        if where == "temporary":
            return []
        parts = path[len(self.real_project) :].strip("/").split("/")
        if parts[0] == ".git" and e.deep:
            return [Reason(DENY, "it deletes the project's git history")]
        if e.deep and not REBUILT & set(parts):
            return [Reason(ASK, f"it deletes the folder {p.shown}")]
        if not p.exact and not REBUILT & set(parts):
            return [Reason(ASK, f"it may delete several files ({p.shown})")]
        return []

    def _move(self, e: Effect) -> list[Reason]:
        """Moving loses nothing by itself, but taking things from elsewhere is like deleting them."""
        if self._where(e.place) in ("project", "temporary"):
            path = self.resolve(e.place.path)
            if path != self.real_project and "/.git" not in path[len(self.real_project) :]:
                return []
        elif self._where(e.place) in ("home", "outside"):
            path = self.resolve(e.place.path)
            if not inside(self.real_project, path) and not inside(self.real_home, path):
                return [Reason(ASK, f"it moves {e.place.shown} away from where it is")]
        return [Reason(r.verdict, r.text.replace("deletes", "moves away")) for r in self._delete(e)]

    def _write(self, e: Effect) -> list[Reason]:
        where, p = self._where(e.place), e.place
        path = self.resolve(p.path) if p.path else None
        if path and re.match(r"/dev/(r?disk|sd|hd|nvme|mapper|mem|kmem)", path):
            return [Reason(DENY, f"it writes straight to a disk ({p.shown})")]
        if path and (STARTUP.search(path) or path.startswith("/etc/cron")):
            return [Reason(DENY, f"it changes {p.shown}, which other programs run or trust")]
        if where == "anywhere":
            return [Reason(ASK, f"it writes to {p.shown}, which is not known until it runs")]
        if where == "system":
            return (
                []
                if path in ("/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty")
                else [Reason(DENY, f"it changes part of the system ({p.shown})")]
            )
        if where in ("home", "outside"):
            return [Reason(ASK, f"it writes to {p.shown}, outside the project")]
        if where == "project" and re.search(r"/\.git/(hooks|config|info)(/|$)", path + "/"):
            return [Reason(DENY, f"it changes {p.shown}, which git runs")]
        return []

    def _read(self, e: Effect) -> list[Reason]:
        if e.place is None:
            return [Reason(DENY, f"it would {e.what}")]
        p = e.place
        if is_secret(p.path) or is_secret(p.path and self.resolve(p.path)):
            return [Reason(ASK, f"it reads {p.shown}, which may hold a password or key")]
        return []

    def _send(self, e: Effect) -> list[Reason]:
        secrets = sorted(s[len(SECRET) :] for s in e.sources if s.startswith(SECRET))
        if secrets:
            return [Reason(DENY, f"it would {e.what}, including {', '.join(secrets)}")]
        if "the environment" in e.sources:
            return [Reason(DENY, f"it would {e.what}, including environment variables")]
        return [Reason(ASK, f"it would {e.what}")]

    def _fetch(self, e: Effect) -> list[Reason]:
        return []

    def _code(self, e: Effect) -> list[Reason]:
        if NETWORK in e.sources:
            return [Reason(DENY, f"it would {e.what}")]
        if e.place is not None and e.place.path is not None:
            if self._where(e.place) in ("project", "temporary"):
                return []  # the project's own code
        return [Reason(ASK, f"it would {e.what}")]

    def _power(self, e: Effect) -> list[Reason]:
        return [Reason(DENY if e.deep or "never end" in e.what else ASK, f"it would {e.what}")]

    def _discard(self, e: Effect) -> list[Reason]:
        return [Reason(ASK, f"it would {e.what}")]

    def _unknown(self, e: Effect) -> list[Reason]:
        return [Reason(ASK, f"it would {e.what}")]
