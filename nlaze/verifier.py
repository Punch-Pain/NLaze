"""Verifier — primary gate. A candidate is never suggested unless this passes.

Also owns the front door's first-argument validity check (spec §1.1): a command is
valid as typed only if its head resolves AND, for known families, the first argument
is real. This is what stops `cd docments` / `git statts` / `sudo git commmit` from
passing through without ever reaching the corrector.

The check is deterministic and cheap: static subcommand tables, no shelling out to the
command being validated.
"""
from __future__ import annotations
import os
import re
import shlex
import shutil

_BUILTINS = {
    "cd", "exit", "echo", "true", "false", "export", "set", "unset", "source", ".",
    "local", "return", "exec", "command", "builtin", "enable",
}

# Static tables (spec §1.1): "valid iff <sub> is a real subcommand".
GIT_SUBCOMMANDS = frozenset("""
add am annotate apply archive bisect blame branch bundle checkout cherry-pick citool
clean clone column commit config describe diff difftool fetch format-patch gc grep gui
init log ls-files ls-tree merge mergetool mv notes pull push range-diff rebase reflog
remote repack replace request-pull reset restore revert rm shortlog show show-branch
stash status submodule switch tag worktree verify-commit verify-tag version
""".split())

CONTAINER_SUBCOMMANDS = frozenset("""
attach build builder commit container context cp create diff events exec export history
image images import info inspect kill load login logout logs manifest network node pause
plugin port ps pull push rename restart rm rmi run save search secret service stack
start stats stop swarm system tag top unpause update version volume wait compose
""".split())

# HARDENING (audit §9.2): second-argument validity. The front door previously
# checked only argv[1], so `docker system prun` and `git remote addd` were
# "valid as typed" and never reached the corrector — including the dangerous
# `docker system prune` family. These namespaces are small and stable.
_CONTAINER_NS = frozenset(
    "build pull push ls inspect rm rmi tag save load import history prune".split())
_CONTAINER_CONT = frozenset(
    "run start stop restart kill rm pause unpause ls inspect logs exec cp commit "
    "diff port stats top attach wait prune rename update create".split())
_CONTAINER_VOL = frozenset("create inspect ls prune rm".split())
_CONTAINER_NET = frozenset("create connect disconnect inspect ls prune rm".split())
_CONTAINER_SYS = frozenset("df events info prune dial-stdio".split())

FAMILY_SUBSUBS: dict[str, dict[str, frozenset[str]]] = {
    "git": {
        "remote": frozenset("add remove rename set-url set-head get-url prune "
                            "update show set-branches".split()),
        "stash": frozenset("push pop apply list show drop clear create branch store".split()),
        "submodule": frozenset("add init update deinit status foreach sync "
                               "absorbgitdirs set-branch set-url".split()),
        "worktree": frozenset("add list remove move prune lock unlock repair".split()),
    },
    "docker": {
        "system": _CONTAINER_SYS,
        "container": _CONTAINER_CONT,
        "image": _CONTAINER_NS,
        "volume": _CONTAINER_VOL,
        "network": _CONTAINER_NET,
    },
    "podman": {
        "system": _CONTAINER_SYS,
        "container": _CONTAINER_CONT,
        "image": _CONTAINER_NS,
        "volume": _CONTAINER_VOL,
        "network": _CONTAINER_NET,
    },
}

PIP_SUBCOMMANDS = frozenset("""
install uninstall list show freeze check download wheel cache config debug hash
inspect search completion help
""".split())

# Heads whose argv[1] is a subcommand namespace (pip instal -> pip install).
FAMILY_SUBS: dict[str, frozenset[str]] = {
    "pip": PIP_SUBCOMMANDS,
    "pip3": PIP_SUBCOMMANDS,
    "git": GIT_SUBCOMMANDS,
}

# sudo flags that consume the following token as their argument.
_SUDO_FLAGS_WITH_ARG = frozenset({"-u", "-g", "-h", "-p", "-C", "-U", "-r", "-R", "-t", "-T"})

_ENV_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def head_resolves(head: str) -> bool:
    """True iff `head` is an existing command (PATH or shell builtin)."""
    if not head:
        return False
    if head in _BUILTINS:
        return True
    return shutil.which(head) is not None


def path_exists(path: str) -> bool:
    return os.path.exists(os.path.expanduser(path))


def command_is_safe_to_suggest(cmd_line: str) -> bool:
    """Verifier for a *candidate* (not the user's raw input — that uses zero model anyway)."""
    parts = cmd_line.split()
    if not parts:
        return False
    if not head_resolves(parts[0]):
        return False
    # last resort safety floor: never suggest a command that overwrites a raw block device
    if any(p.startswith("of=/dev/") for p in parts[1:]):
        return False
    return True


def _split(cmd_line: str) -> list[str] | None:
    try:
        return shlex.split(cmd_line, posix=True)
    except ValueError:
        return None


def _strip_sudo(parts: list[str]) -> list[str]:
    """Drop sudo's own flags so the *real* command head is what gets validated."""
    i = 0
    while i < len(parts):
        tok = parts[i]
        if tok == "--":
            return parts[i + 1:]
        if tok.startswith("-") and tok != "-":
            i += 2 if (tok in _SUDO_FLAGS_WITH_ARG and i + 1 < len(parts)) else 1
            continue
        return parts[i:]
    return []


def _strip_prefixes(parts: list[str]) -> list[str]:
    """Resolve the effective head through sudo / env / exec-like wrappers."""
    while parts:
        head = parts[0]
        if head == "sudo":
            parts = _strip_sudo(parts[1:])
            continue
        if head == "env":
            parts = parts[1:]
            while parts and (parts[0].startswith("-") or _ENV_ASSIGN.match(parts[0])):
                parts = parts[1:]
            continue
        if head in {"exec", "command", "nohup", "builtin"}:
            parts = parts[1:]
            continue
        break
    return parts


def valid_as_typed(cmd_line: str) -> tuple[bool, str]:
    """Front door (spec §1.1). True iff the command is valid as typed.

    Narrow but argument-aware:
      - `cd <arg>` valid iff `<arg>` exists after expansion.
      - `git <sub>` valid iff `<sub>` is a real git subcommand.
      - `docker|podman <sub>` valid iff `<sub>` is a real subcommand.
      - general: head resolves -> valid.
    """
    parts = _split(cmd_line)
    if parts is None:
        return False, "unparseable quoting"
    if not parts:
        return False, "empty input"
    parts = _strip_prefixes(parts)
    if not parts:
        return False, "no command after prefixes"
    head = parts[0]
    if not head_resolves(head):
        return False, f"head {head!r} does not resolve"
    arg = parts[1] if len(parts) > 1 else None

    if head == "cd":
        if arg is None or arg == "-":
            return True, "cd with no target / cd -"
        # `cd ~` is always valid in a shell even when $HOME is unset or the
        # directory has not been materialised (audit §2 environment artifact).
        if arg in ("~", "~/"):
            return True, "cd to home"
        target = os.path.expanduser(os.path.expandvars(arg))
        if os.path.isdir(target):
            return True, "cd target exists"
        return False, f"cd target {arg!r} does not exist"

    if head == "git":
        if arg is None or arg.startswith("-"):
            return True, "git with no/option-only invocation"
        if arg not in GIT_SUBCOMMANDS:
            return False, f"git subcommand {arg!r} is unknown"
        subs = FAMILY_SUBSUBS["git"].get(arg)
        if subs:
            sub = parts[2] if len(parts) > 2 else None
            if sub and not sub.startswith("-") and sub not in subs:
                return False, f"git {arg} subcommand {sub!r} is unknown"
        return True, "git subcommand is real"

    if head in {"docker", "podman"}:
        if arg is None or arg.startswith("-"):
            return True, f"{head} with no/option-only invocation"
        if arg not in CONTAINER_SUBCOMMANDS:
            return False, f"{head} subcommand {arg!r} is unknown"
        subs = FAMILY_SUBSUBS.get(head, {}).get(arg)
        if subs:
            sub = parts[2] if len(parts) > 2 else None
            if sub and not sub.startswith("-") and sub not in subs:
                return False, f"{head} {arg} subcommand {sub!r} is unknown"
        return True, f"{head} subcommand is real"

    if head in {"pip", "pip3"} and arg and not arg.startswith("-"):
        if arg not in PIP_SUBCOMMANDS:
            return False, f"pip subcommand {arg!r} is unknown"
        return True, "pip subcommand is real"

    return True, "head resolves; no family-specific check"


def is_complex_input(cmd_line: str) -> tuple[bool, str]:
    """Spec §1.2 — scripts and complex inputs are passthrough (not interactive corrections).

    Passthrough triggers if any of these hold:
      - input length > 200 characters
      - input contains a raw newline (multi-line input)
      - input contains more than 8 top-level tokens separated by unquoted whitespace
      - input is a here-doc/pipeline (detected by `|` at balanced depth after quote stripping,
        or `<<`)
      - input begins with `sudo` plus a conjunctive operator at depth > 0 after the first
        token (scripts wrapped in sudo)
    """
    if "\n" in cmd_line or "\r" in cmd_line:
        return True, "contains raw newline (multi-line input)"
    s = cmd_line.strip()
    if len(s) > 200:
        return True, "input length > 200 characters"

    # Scan unquoted characters with parenthesis/brace depth tracking.
    in_single = False
    in_double = False
    escaped = False
    depth = 0
    tokens = 0
    in_tok = False
    has_top_pipe = False
    has_heredoc = False
    has_nested_conj = False

    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if escaped:
            escaped = False
            if not in_tok:
                tokens += 1
                in_tok = True
            i += 1
            continue
        if ch == "\\" and not in_single:
            escaped = True
            if not in_tok:
                tokens += 1
                in_tok = True
            i += 1
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            if not in_tok:
                tokens += 1
                in_tok = True
            i += 1
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            if not in_tok:
                tokens += 1
                in_tok = True
            i += 1
            continue

        if in_single or in_double:
            i += 1
            continue

        if ch.isspace():
            if depth == 0:
                in_tok = False
            i += 1
            continue

        if not in_tok and depth == 0:
            tokens += 1
            in_tok = True

        if ch in "({[":
            depth += 1
            i += 1
            continue
        if ch in ")}]":
            depth = max(0, depth - 1)
            i += 1
            continue

        # Here-doc `<<` outside quotes
        if ch == "<" and i + 1 < n and s[i + 1] == "<":
            has_heredoc = True
            i += 2
            continue

        # Conjunctive / pipeline checks
        if ch == "|":
            if i + 1 < n and s[i + 1] == "|":
                if depth > 0:
                    has_nested_conj = True
                i += 2
                continue
            if depth == 0:
                has_top_pipe = True
            i += 1
            continue

        if ch == "&" and i + 1 < n and s[i + 1] == "&":
            if depth > 0:
                has_nested_conj = True
            i += 2
            continue

        if ch == ";" and depth > 0:
            has_nested_conj = True
            i += 1
            continue

        i += 1

    if has_heredoc:
        return True, "here-doc detected (<<)"
    if has_top_pipe:
        return True, "pipeline detected (| at balanced depth)"
    if (s.startswith("sudo ") or s.startswith("sudo\t")) and has_nested_conj:
        return True, "sudo with conjunctive operator at depth > 0"
    if tokens > 8:
        return True, f"more than 8 top-level tokens ({tokens})"
    return False, ""

