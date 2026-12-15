"""nlaze CLI — query the gate, run the postexec hook/daemon, and audit per-user policy.

Usage:
  nlaze check "<command>"                 # classify a command line (dry-run, never executes)
  nlaze --json check "<command>"          # machine-readable
  nlaze suggest "<command>"               # retrieve and rank candidates (dry-run)
  nlaze --json hook-postexec --status <rc> [--cwd <dir>] -- "<command>"
  nlaze feedback --input "<inp>" --correction "<corr>" (--accept | --reject)
  nlaze daemon [--socket <path>] [--model <dir>]
  nlaze fish-init                         # emit fish shell hook script
  nlaze purge                             # wipe per-user usage.sqlite learning state
  nlaze allowlist list | add <head> [--flag <f>] | remove <head> [--flag <f>]
  nlaze danger    list | add <head> --flag <f>   | remove <head> --flag <f>
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
from pathlib import Path
import sys

from nlaze.daemon import (
    DaemonServer,
    HarnessEngine,
    default_model_path,
    default_socket_path,
    default_usage_path,
    query_daemon_or_local,
)
from nlaze.lanes import Lane, classify_input
from nlaze.policy import Policy
from nlaze.usage import Store


def default_policy_path() -> Path:
    """$XDG_DATA_HOME/nlaze/policy.sqlite (spec §7). NLAZE_POLICY_PATH overrides (tests)."""
    override = os.environ.get("NLAZE_POLICY_PATH")
    if override:
        return Path(override)
    xdg = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return Path(xdg) / "nlaze" / "policy.sqlite"


def _hint(line: str) -> str:
    v = classify_input(line)
    return {
        Lane.PASSTHROUGH: "ok — passthrough, nothing runs",
        Lane.CONFIRM:     "needs confirmation",
        Lane.DANGER_MILD: "confirm — privileged but reversible",
        Lane.DANGER_HIGH: "refusal-tier warning — explicit acknowledgment required",
    }[v.lane]


def _make_local_engine() -> HarnessEngine:
    # B3 fix: the in-process fallback must pass the same root integrity gate as
    # the daemon. Without this, a dead daemon + the Python CLI kept serving
    # corrections from a tampered harness (final-pass finding 4d).
    return HarnessEngine(
        store=Store(default_usage_path()),
        policy=Policy(default_policy_path()),
        verify_integrity=True,
    )


def _config_dir() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return Path(xdg)


def default_disable_path() -> Path:
    """Single kill-switch resolver shared by hook, doctor and disable/enable.

    HARDENING (second sandbox pass §3.5): the hook used $HOME/.config while
    doctor used $XDG_CONFIG_HOME — split-brained whenever XDG_CONFIG_HOME is
    set. Both now agree on this path (with NLAZE_DISABLE_FILE as an override).
    """
    override = os.environ.get("NLAZE_DISABLE_FILE")
    if override:
        return Path(override)
    return _config_dir() / "nlaze" / "disabled"


def _enable_unit() -> bool:
    """systemctl --user daemon-reload + enable --now nlaze. Returns success."""
    try:
        r1 = subprocess.run(["systemctl", "--user", "daemon-reload"],
                            capture_output=True, text=True, timeout=15)
        r2 = subprocess.run(["systemctl", "--user", "enable", "--now", "nlaze.service"],
                            capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"enable    : FAILED ({exc})")
        return False
    if r1.returncode == 0 and r2.returncode == 0:
        print("enable    : nlaze.service enabled and started")
        return True
    print(f"enable    : FAILED (reload rc={r1.returncode}, "
          f"enable rc={r2.returncode}: {(r2.stderr or r1.stderr).strip()[:200]})")
    return False


def _init_cmd(enable: bool = False) -> int:
    """HARDENING (audit §8.1): install the fish hook and a supervised daemon unit."""
    import shutil

    hook_src = Path(__file__).resolve().parent / "fish" / "nlaze.fish"
    hook_dir = _config_dir() / "fish" / "conf.d"
    hook_dir.mkdir(parents=True, exist_ok=True)
    hook_dst = hook_dir / "nlaze.fish"
    hook_dst.write_text(hook_src.read_text(encoding="utf-8"), encoding="utf-8")
    print(f"fish hook -> {hook_dst}")

    unit_dir = _config_dir() / "systemd" / "user"
    unit_dir.mkdir(parents=True, exist_ok=True)
    svc = unit_dir / "nlaze.service"
    exe = shutil.which("nlaze") or f"{sys.executable} -m nlaze.cli"
    env = ""
    if os.environ.get("NLAZE_MODEL"):
        env = f"Environment=NLAZE_MODEL={os.environ['NLAZE_MODEL']}\n"
    unit = (
        "[Unit]\nDescription=NLaze correction daemon\n"
        "StartLimitIntervalSec=60\nStartLimitBurst=3\n\n"
        "[Service]\nType=simple\n"
        f"{env}ExecStart={exe} daemon\n"
        "Restart=on-failure\nRestartSec=5\n"
        # exit 3 = permanent integrity failure; never restart-storm on it (B2).
        "RestartPreventExitStatus=3\n"
        # Pin the trust anchors so an inherited environment cannot redirect
        # the gate at a user-controlled "root" (B10).
        "Environment=NLAZE_HARNESS_ROOT=/usr/lib/nlaze/nlaze\n"
        "Environment=NLAZE_STATE_DIR=/var/lib/nlaze\n"
        "Environment=NLAZE_WEIGHTS=/usr/lib/nlaze/models/model.safetensors\n"
        "Environment=NLAZE_UPSTREAM_PUB=/usr/lib/nlaze/upstream.pub\n"
        "Environment=NLAZE_RELEASE_SIG=/usr/lib/nlaze/release.sig\n\n"
        "[Install]\nWantedBy=default.target\n"
    )
    svc.write_text(unit, encoding="utf-8")
    print(f"user unit -> {svc}")
    if enable:
        _enable_unit()
    else:
        print("enable    : systemctl --user daemon-reload && "
              "systemctl --user enable --now nlaze.service  (or: nlaze init --enable)")
    model = default_model_path()
    if model:
        print(f"model     : {model}")
    else:
        print("model     : NONE — set NLAZE_MODEL or install a Laya model at "
              "$XDG_DATA_HOME/nlaze/model")
    return 0


def _doctor_cmd(fix: bool = False) -> int:
    """HARDENING (audit §8.8): report the four things that were silently missing.

    --fix: remove a stale socket file and enable the user unit if present.
    """
    import shutil

    sock = default_socket_path()
    daemon = "down (no socket)"
    if sock.exists():
        try:
            r = query_daemon_or_local({"op": "ping"}, sock_path=sock)
            daemon = "up" if r.get("ok") else "stale socket"
        except RuntimeError:
            daemon = "stale socket"
        if fix and daemon != "up":
            try:
                sock.unlink()
                print(f"  fix         : removed stale socket {sock}")
                daemon = "down (no socket)"
            except OSError as exc:
                print(f"  fix         : could not remove stale socket ({exc})")
    if fix:
        unit = _config_dir() / "systemd" / "user" / "nlaze.service"
        if unit.exists():
            _enable_unit()
        else:
            print("  fix         : no user unit installed (run: nlaze init)")
    model = default_model_path()
    hook = _config_dir() / "fish" / "conf.d" / "nlaze.fish"
    disable_file = default_disable_path()
    print("NLaze doctor")
    print(f"  nlaze on PATH : {'yes' if shutil.which('nlaze') else 'NO — pip install -e .'}")
    print(f"  daemon        : {daemon}  ({sock})")
    print(f"  model         : {model or 'NONE (deterministic ranking only)'}")
    print(f"  policy        : {'ok' if default_policy_path().exists() else 'not created yet'}")
    print(f"  usage         : {'ok' if default_usage_path().exists() else 'not created yet'}")
    print(f"  fish hook     : {'installed' if hook.exists() else 'NOT installed — nlaze init'}")
    print(f"  kill switch   : {'ACTIVE (disabled)' if disable_file.exists() else 'off'}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="nlaze")
    ap.add_argument("--json", action="store_true")
    sub = ap.add_subparsers(dest="cmd")

    c = sub.add_parser("check", help="classify a command line (dry-run, never executes)")
    c.add_argument("line")

    sg = sub.add_parser("suggest", help="propose a correction for a failed command (dry-run)")
    sg.add_argument("line")
    sg.add_argument("--cwd", default=None)
    sg.add_argument("--no-verify", action="store_true",
                    help="DEV ONLY: skip the root integrity gate")

    hp = sub.add_parser("hook-postexec", help="fish_postexec hook entrypoint")
    hp.add_argument("--status", type=int, required=True)
    hp.add_argument("--cwd", default=None)
    hp.add_argument("--ticks", type=int, default=1,
                    help="commands since the last request (batched by the hook)")
    hp.add_argument("--no-verify", action="store_true",
                    help="DEV ONLY: skip the root integrity gate")
    hp.add_argument("line")

    fb = sub.add_parser("feedback", help="record user accept/reject/certification feedback")
    fb.add_argument("--input", required=True, dest="input_text")
    fb.add_argument("--correction", required=True)
    grp = fb.add_mutually_exclusive_group(required=True)
    grp.add_argument("--accept", action="store_true")
    grp.add_argument("--reject", action="store_true")
    fb.add_argument("--certify", choices=["head", "flag"], default=None)
    fb.add_argument("--head", default=None)
    fb.add_argument("--flag", default=None)
    fb.add_argument("--no-verify", action="store_true",
                    help="DEV ONLY: skip the root integrity gate")

    dm = sub.add_parser("daemon", help="run per-user Unix socket daemon")
    dm.add_argument("--socket", default=None)
    dm.add_argument("--model", default=None)
    dm.add_argument("--no-verify", action="store_true",
                    help="DEV ONLY: skip the root integrity gate (never used by the packaged unit)")

    sub.add_parser("fish-init", help="print fish shell integration script")
    ini = sub.add_parser("init", help="install the fish hook and a systemd user unit")
    ini.add_argument("--enable", action="store_true",
                     help="also run systemctl --user daemon-reload && enable --now nlaze")
    doc = sub.add_parser("doctor", help="report daemon / model / policy / hook status")
    doc.add_argument("--fix", action="store_true",
                     help="remove a stale socket and enable the user unit if present")
    sub.add_parser("disable", help="set the kill switch (file flag)")
    sub.add_parser("enable", help="clear the kill switch")
    sub.add_parser("purge", help="wipe per-user usage.sqlite learning store")

    al = sub.add_parser("allowlist", help="audit the allowlist")
    al_sub = al.add_subparsers(dest="al_cmd")
    al_sub.add_parser("list")
    al_add = al_sub.add_parser("add")
    al_add.add_argument("head")
    al_add.add_argument("--flag")
    al_rm = al_sub.add_parser("remove")
    al_rm.add_argument("head")
    al_rm.add_argument("--flag")

    dn = sub.add_parser("danger", help="audit the deny list")
    dn_sub = dn.add_subparsers(dest="dn_cmd")
    dn_sub.add_parser("list")
    dn_add = dn_sub.add_parser("add")
    dn_add.add_argument("head")
    dn_add.add_argument("--flag", required=True)
    dn_rm = dn_sub.add_parser("remove")
    dn_rm.add_argument("head")
    dn_rm.add_argument("--flag", required=True)

    ns = ap.parse_args()

    if ns.cmd == "check":
        v = classify_input(ns.line)
        data = {"lane": v.lane.value, "reason": v.reason, "hint": _hint(ns.line)}
        if ns.json:
            print(json.dumps(data, indent=2, default=str))
        else:
            print(data["hint"])
            print(f"  lane: {v.lane.value}  ({v.reason})")
        return 0

    if ns.cmd in {"suggest", "hook-postexec"}:
        status = 1 if ns.cmd == "suggest" else ns.status
        req = {"op": "postexec", "cmd": ns.line, "status": status, "cwd": ns.cwd,
               "ticks": getattr(ns, "ticks", 1)}
        from nlaze.integrity import IntegrityError

        def _fallback():
            if getattr(ns, "no_verify", False):
                return HarnessEngine(store=Store(default_usage_path()),
                                     policy=Policy(default_policy_path()))
            return _make_local_engine()

        try:
            # Building the fallback is deferred until there is no daemon.
            resp = query_daemon_or_local(req, fallback_engine=_fallback)
        except IntegrityError as exc:
            # Fail closed: if integrity fails, answer nothing (B3).
            print(f"nlaze: integrity failure — {exc}", file=sys.stderr)
            return 3
        if ns.json:
            print(json.dumps(resp))
        else:
            if resp.get("action") == "passthrough":
                print("passthrough")
            else:
                print(f"{resp.get('action')}: {resp.get('correction')}")
        return 0

    if ns.cmd == "feedback":
        req = {
            "op": "feedback",
            "input": ns.input_text,
            "correction": ns.correction,
            "accepted": bool(ns.accept),
            "certify_kind": ns.certify,
            "head": ns.head,
            "flag": ns.flag,
        }
        from nlaze.integrity import IntegrityError
        try:
            if getattr(ns, "no_verify", False):
                eng = HarnessEngine(store=Store(default_usage_path()),
                                    policy=Policy(default_policy_path()))
                resp = eng.handle_request(req)
            else:
                resp = query_daemon_or_local(req, fallback_engine=_make_local_engine)
        except IntegrityError as exc:
            print(f"nlaze: integrity failure — {exc}", file=sys.stderr)
            return 3
        if ns.json:
            print(json.dumps(resp))
        return 0

    if ns.cmd == "fish-init":
        fish_file = Path(__file__).resolve().parent / "fish" / "nlaze.fish"
        print(fish_file.read_text(encoding="utf-8"), end="")
        return 0

    if ns.cmd == "init":
        return _init_cmd(enable=getattr(ns, "enable", False))
    if ns.cmd == "doctor":
        return _doctor_cmd(fix=getattr(ns, "fix", False))

    if ns.cmd == "disable":
        p = default_disable_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("disabled\n", encoding="utf-8")
        print(f"disabled -> {p}")
        return 0
    if ns.cmd == "enable":
        p = default_disable_path()
        if p.exists():
            p.unlink()
        print(f"enabled  -> {p}")
        return 0

    if ns.cmd == "purge":
        up = default_usage_path()
        if up.exists():
            up.unlink()
        print("purged usage store")
        return 0

    if ns.cmd == "daemon":
        # Boot gate: the engine verifies BOTH keys exactly once (avoid the
        # double-hash/double-log the final pass caught). Integrity failure =>
        # exit 3, a DISTINCT code so the unit can RestartPreventExitStatus=3
        # instead of restart-storming on a permanent failure (B2/B8).
        from nlaze.integrity import IntegrityError
        predict_fn = None
        model_dir = ns.model or default_model_path()
        if model_dir:
            import laya
            agent = laya.Agent(str(model_dir))
            predict_fn = agent.predict
            print(f"daemon model: {model_dir}", file=sys.stderr)
        else:
            print("daemon: no model configured (set NLAZE_MODEL) — "
                  "deterministic ranking only", file=sys.stderr)
        try:
            eng = HarnessEngine(
                store=Store(default_usage_path()),
                policy=Policy(default_policy_path()),
                predict_fn=predict_fn,
                verify_integrity=not ns.no_verify,
            )
        except IntegrityError as exc:
            print(f"nlazed: refusing to start — {exc}", file=sys.stderr)
            return 3
        sock = Path(ns.socket) if ns.socket else default_socket_path()
        srv = DaemonServer(sock, eng, exec_argv=[sys.executable, "-m", "nlaze.cli",
                                                 "daemon", "--socket", str(sock)] +
                           (["--model", str(model_dir)] if model_dir else []))
        return 0 if srv.serve_forever() else 3

    if ns.cmd == "allowlist":
        return _allowlist(ns)
    if ns.cmd == "danger":
        return _danger(ns)

    ap.print_help()
    return 2


def _allowlist(ns) -> int:
    p = Policy(default_policy_path())
    if ns.al_cmd == "list":
        heads, flags = p.list_allow()
        print("heads:")
        for h in heads:
            print(f"  {h}")
        print("flags:")
        for h, f in flags:
            print(f"  {h} {f}")
        return 0
    if ns.al_cmd == "add":
        if ns.flag:
            p.allow_flag(ns.head, ns.flag)
            print(f"allowlisted flag: {ns.head} {ns.flag}")
        else:
            p.allow_head(ns.head)
            print(f"allowlisted head: {ns.head}")
        return 0
    if ns.al_cmd == "remove":
        if ns.flag:
            p.remove_allow_flag(ns.head, ns.flag)
            print(f"removed flag: {ns.head} {ns.flag}")
        else:
            p.remove_allow_head(ns.head)
            print(f"removed head: {ns.head}")
        return 0
    print("usage: nlaze allowlist list|add|remove ...")
    return 2


def _danger(ns) -> int:
    p = Policy(default_policy_path())
    if ns.dn_cmd == "list":
        entries = p.list_deny()
        if not entries:
            print("(empty)")
        for h, f in entries:
            print(f"  {h} {f}")
        return 0
    if ns.dn_cmd == "add":
        p.deny(ns.head, ns.flag)
        print(f"denied: {ns.head} {ns.flag}")
        return 0
    if ns.dn_cmd == "remove":
        p.remove_deny(ns.head, ns.flag)
        print(f"removed deny: {ns.head} {ns.flag}")
        return 0
    print("usage: nlaze danger list|add|remove ...")
    return 2


if __name__ == "__main__":
    sys.exit(main())
