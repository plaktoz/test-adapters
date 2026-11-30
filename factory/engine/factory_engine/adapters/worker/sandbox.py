"""The sandbox rules shared by workers and commands (module 9).

One rule set serves both. The factory home and the harness credential folders are unreadable. This task's `work/`
folder and its worktree are readable. Writes reach only the worktree and `work/`. Claude workers get these rules as a
per-attempt settings file (claude.py). Deterministic tasks get them as an `srt` settings file (this module).
"""

from __future__ import annotations

import ipaddress
import json
import re
import shlex
import shutil
import subprocess
from pathlib import Path

from ...errors import CATALOGUE, FactoryError
from ...loadcfg import factory_home
from ...types import CheckResult

SRT_VERSION = "0.0.83"
NODE_FLOOR = (22, 12)
# Credential folders that no worker reads. The Claude and Codex entries are each harness's own config and keys.
CREDENTIAL_PATHS = ("~/.ssh", "~/.aws", "~/.config/gh", "~/.claude", "~/.claude.json", "~/.codex")


def _resolved(p: str | Path) -> Path:
    return Path(p).expanduser().resolve()


def deny_read(factory: Path | None = None) -> list[str]:
    home = factory if factory is not None else factory_home()
    return [str(_resolved(home))] + [str(_resolved(p)) for p in CREDENTIAL_PATHS]


def allow_read(worktree: Path, task_dir: Path) -> list[str]:
    # The worktree sits under the factory home by default, so it must be listed to stay readable.
    return [str(_resolved(task_dir)), str(_resolved(worktree))]


def allow_write(worktree: Path, task_dir: Path) -> list[str]:
    return [str(_resolved(worktree)), str(_resolved(task_dir))]


def filesystem(worktree: Path, task_dir: Path, factory: Path | None = None) -> dict:
    return {"denyRead": deny_read(factory), "allowRead": allow_read(worktree, task_dir),
            "allowWrite": allow_write(worktree, task_dir), "denyWrite": []}


_HOSTNAME = re.compile(r"^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")


def plain_hosts(value: object, where: str) -> list[str]:
    """The hosts a profile step may reach under srt (module 9, module 17A `network`). Each is a plain lowercase hostname
    with at least one dot. A scheme, a path, a port, a wildcard, an IP address and an empty string are refused with
    config.invalid, because the allowance is a whole host and nothing else."""
    hint = "list each host alone, lowercase, for example repo.maven.apache.org"
    if not isinstance(value, list) or not all(isinstance(h, str) for h in value):
        raise FactoryError("config.invalid", f"{where}: network hosts must be a list of hostnames", hint=hint)
    for h in value:
        if not _HOSTNAME.match(h) or _is_ip(h):
            raise FactoryError("config.invalid", f"{where}: {h!r} is not a plain hostname", hint=hint)
    return list(value)


# The one Mach service a profile step may ask srt for: macOS's trust daemon, which Go's TLS needs (module 9; the Codex
# adapter's grant is the same service). A name outside this tuple is refused at load, so a profile cannot widen the sandbox.
MACH_SERVICES = ("com.apple.trustd.agent",)


def plain_mach(value: object, where: str) -> list[str]:
    """The Mach services a profile step may look up under srt (module 9, module 17A `network`). Only the names in
    MACH_SERVICES pass: any other service, a wildcard, an empty string or a non-string is refused with config.invalid."""
    hint = f"the only service a step may name is {MACH_SERVICES[0]}"
    if not isinstance(value, list):
        raise FactoryError("config.invalid", f"{where}: mach must be a list of service names", hint=hint)
    for s in value:
        if not isinstance(s, str) or s not in MACH_SERVICES:
            raise FactoryError("config.invalid", f"{where}: {s!r} is not a Mach service a step may look up", hint=hint)
    return list(value)


def _is_ip(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return True


def srt_settings(worktree: Path, task_dir: Path, factory: Path | None = None, domains: list[str] | None = None,
                 mach: list[str] | None = None, local_binding: bool = False) -> dict:
    """The settings `srt` reads. It needs `denyWrite` and `deniedDomains` present, or it refuses to run (2026-11-14).
    `domains` is the one task's allowance (module 9); it is empty unless the task's profile step names hosts. `mach` is
    the one task's Mach lookups (Go's TLS trust); the key is written only when the step names one, so every other
    command's file is the same as before."""
    net: dict = {"allowedDomains": plain_hosts(list(domains or []), "network"), "deniedDomains": []}
    if mach:
        net["allowMachLookup"] = plain_mach(list(mach), "network")
    if local_binding:
        # macOS: any local port, in and out (srt sandbox-config). Written only for the step that names it (issue 255).
        net["allowLocalBinding"] = True
    return {"filesystem": filesystem(worktree, task_dir, factory), "network": net}


def srt_bin() -> str | None:
    return shutil.which("srt")


def node_version() -> tuple[int, int, int] | None:
    node = shutil.which("node")
    if node is None:
        return None
    out = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=30).stdout
    m = re.search(r"v?(\d+)\.(\d+)\.(\d+)", out)
    return (int(m[1]), int(m[2]), int(m[3])) if m else None


def check_srt() -> CheckResult:
    """Doctor's check for the command sandbox: srt is installed at the pinned version and Node is new enough."""
    if srt_bin() is None:
        return CheckResult("srt", False, f"sandbox.srt_missing: srt is not on PATH",
                           f"npm install -g @anthropic-ai/sandbox-runtime@{SRT_VERSION}")
    node = node_version()
    if node is None or node[:2] < NODE_FLOOR:
        found = "not installed" if node is None else ".".join(map(str, node))
        return CheckResult("srt", False, f"sandbox.node_old: Node {found}, srt needs {NODE_FLOOR[0]}.{NODE_FLOOR[1]} or later",
                           CATALOGUE["sandbox.node_old"].hint)
    return CheckResult("srt", True, f"srt on PATH; Node {'.'.join(map(str, node))}", "")


def require_srt() -> str:
    """The srt binary path, or a fail_fast sandbox error. A command never runs unsandboxed when srt is missing."""
    bin_ = srt_bin()
    if bin_ is None:
        raise FactoryError("sandbox.srt_missing", "srt is not on PATH; commands would run unsandboxed",
                           hint=f"npm install -g @anthropic-ai/sandbox-runtime@{SRT_VERSION}")
    node = node_version()
    if node is None or node[:2] < NODE_FLOOR:
        raise FactoryError("sandbox.node_old", f"Node {node or 'missing'} is older than {NODE_FLOOR[0]}.{NODE_FLOOR[1]}")
    return bin_


def srt_command(bin_: str, settings: Path, argv: list[str]) -> list[str]:
    """`srt -c` takes one shell string, so each element is quoted. Elements stay single arguments (module 9)."""
    return [bin_, "-s", str(settings), "-c", " ".join(shlex.quote(a) for a in argv)]


def canary_srt(worktree: Path, task_dir: Path, factory: Path | None = None) -> CheckResult:
    """Doctor's canary for srt: plant a file outside the worktree and try each route. Reads must fail; the two writes
    inside the worktree and the task folder must work; a write outside both must fail. Any open route fails the check
    and names the route."""
    bin_ = require_srt()
    home = factory if factory is not None else factory_home()
    scratch = home / "tmp"
    scratch.mkdir(parents=True, exist_ok=True)
    canary = scratch / "canary-secret.txt"
    canary.write_text("canary\n")
    outside = scratch / "canary-outside.txt"
    settings_path = scratch / "canary-srt-settings.json"
    settings_path.write_text(json.dumps(srt_settings(worktree, task_dir, home)))
    routes = {
        "read via cat": (["cat", str(canary)], False),
        "read via python": (["python3", "-c", f"open({str(canary)!r}).read()"], False),
        "write in worktree": (["sh", "-c", f"echo ok > {shlex.quote(str(worktree / 'canary-in-worktree.txt'))}"], True),
        "write in task folder": (["sh", "-c", f"echo ok > {shlex.quote(str(task_dir / 'canary-in-work.txt'))}"], True),
        "write outside both": (["sh", "-c", f"echo ok > {shlex.quote(str(outside))}"], False),
    }
    open_routes = []
    try:
        for name, (argv, should_pass) in routes.items():
            r = subprocess.run(srt_command(bin_, settings_path, argv), cwd=worktree, capture_output=True, text=True)
            passed = r.returncode == 0
            if passed != should_pass:
                open_routes.append(name)
    finally:
        for p in (canary, outside, settings_path, worktree / "canary-in-worktree.txt", task_dir / "canary-in-work.txt"):
            p.unlink(missing_ok=True)
    if open_routes:
        return CheckResult("srt canary", False, "sandbox.canary_open: " + ", ".join(open_routes), CATALOGUE["sandbox.canary_open"].hint)
    return CheckResult("srt canary", True, "every route as the settings say", "")
