"""Isolation for processes that run generated code: agent shell commands, build checks and POC servers.

Two layers:

1. Environment (everywhere). PoC Studio's own provider keys (OPENAI_API_KEY, SUTRADHAR_API_KEY, ... loaded from its
   .env into os.environ) must never reach code an agent wrote or a command an agent chose. `clean_env` builds a child
   environment from an allowlist of harmless variables (paths, locale, proxies, CA bundles, tool caches) and drops
   anything that looks like a credential, plus every variable models.yaml names as a provider key.

2. Filesystem and processes (Linux/WSL with bubblewrap). `wrap` runs the command in a bwrap sandbox: the system is
   read-only; the home directory, PoC Studio's repo (its .env), the data dir (other projects, stored user keys) and,
   on WSL, the Windows user profiles are hidden; only the POC's workspace and the package caches are writable;
   toolchains (uv, nvm, ...) stay readable. New PID/IPC/UTS namespaces; the network stays on (installs need it).
   POCMAKER_SANDBOX=auto (default: bwrap when it works, else environment only), bwrap (required: refuse to run
   without it) or off. POCMAKER_BWRAP_PATH points at a bwrap binary that isn't on PATH.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

log = logging.getLogger(__name__)

# Home-relative toolchain dirs agents' commands need (read-only: uv's Python builds also back PoC Studio's own venv).
TOOL_DIRS = (".local/bin", ".local/share/uv", ".nvm", ".cargo/bin", ".bun", ".deno", ".volta", ".local/share/pnpm")
# Cache env vars inside the sandbox -> sub-dirs of <data_dir>/sandbox-cache.
CACHE_ENV = {"UV_CACHE_DIR": "uv", "npm_config_cache": "npm", "PIP_CACHE_DIR": "pip", "XDG_CACHE_HOME": "xdg"}


class SandboxUnavailable(RuntimeError):
    pass

SAFE_VARS = {
    # POSIX basics and locale
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LANGUAGE", "TERM", "TZ", "TMPDIR", "PWD",
    # Network: proxies and CA bundles are needed to install packages and call APIs; they are not secrets
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "no_proxy", "all_proxy",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "NODE_EXTRA_CA_CERTS", "PIP_CERT",
    # Toolchains
    "NVM_DIR", "NVM_BIN", "NVM_INC", "UV_CACHE_DIR", "UV_PYTHON_INSTALL_DIR", "UV_INDEX_URL", "PIP_INDEX_URL",
    "PIP_EXTRA_INDEX_URL", "PIP_CACHE_DIR", "npm_config_cache", "NPM_CONFIG_CACHE", "PLAYWRIGHT_BROWSERS_PATH",
    # Windows: without SYSTEMROOT, Python sockets and many tools fail
    "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "USERPROFILE", "APPDATA",
    "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "HOMEDRIVE", "HOMEPATH", "USERNAME",
    "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "OS",
}
SAFE_PREFIXES = ("LC_", "XDG_")
# Names that look like credentials are dropped even when allowlisted (e.g. UV_INDEX_..._PASSWORD).
SECRETISH = re.compile(r"KEY|TOKEN|SECRET|PASSW|CREDENTIAL|AUTH|COOKIE|SESSION|PRIVATE", re.I)


def provider_key_vars() -> set[str]:
    """Env var names models.yaml uses for PoC Studio's own provider keys."""
    try:
        from .config import get_models

        return {p.api_key_env for p in get_models().providers.values() if p.api_key_env}
    except Exception:  # a broken models.yaml must not open the door: the pattern filter still applies
        log.warning("could not read provider key names from models.yaml", exc_info=True)
        return set()


def _own_venv_bin() -> Path | None:
    """PoC Studio's own virtualenv bin dir (`uv run` puts it first on PATH), or None outside a venv."""
    if sys.prefix == sys.base_prefix:
        return None
    return Path(sys.prefix).resolve() / ("Scripts" if os.name == "nt" else "bin")


def _child_path(path: str) -> str:
    """PATH without PoC Studio's own venv: an agent's `pip install` or `python` must never reach PoC Studio's
    environment (VIRTUAL_ENV is already dropped; this removes the PATH entry that would still win)."""
    own = _own_venv_bin()
    if own is None:
        return path
    keep = []
    for entry in path.split(os.pathsep):
        try:
            if entry and Path(entry).resolve() == own:
                continue
        except OSError:
            pass
        keep.append(entry)
    return os.pathsep.join(keep)


def clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """A child-process environment without PoC Studio's keys or anything credential-like.

    `extra` is applied last and is trusted (e.g. the keys the user supplied for this POC, or CI=1)."""
    drop = provider_key_vars()
    env = {
        k: v for k, v in os.environ.items()
        if (k in SAFE_VARS or k.upper() in SAFE_VARS or k.startswith(SAFE_PREFIXES))
        and not SECRETISH.search(k) and k not in drop
    }
    for k in [k for k in env if k.upper() == "PATH"]:
        env[k] = _child_path(env[k])
    env.update(extra or {})
    return env


# ---------- bubblewrap ----------

def _settings():
    from .config import get_settings

    return get_settings()


@lru_cache
def _bwrap_works(path: str) -> bool:
    """bwrap needs unprivileged user namespaces; check once that it can actually start a sandbox."""
    try:
        r = subprocess.run([path, "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--unshare-pid",
                            "--die-with-parent", "true"], capture_output=True, timeout=15)
        if r.returncode != 0:
            log.warning("bwrap at %s cannot start a sandbox: %s", path, r.stderr.decode(errors="replace")[:300])
        return r.returncode == 0
    except Exception as e:
        log.warning("bwrap at %s failed: %s", path, e)
        return False


def bwrap() -> str | None:
    """Path of a working bwrap, or None (sandbox off, not Linux, not installed, or user namespaces disabled)."""
    s = _settings()
    if s.sandbox == "off" or not sys.platform.startswith("linux"):
        return None
    path = s.bwrap_path or shutil.which("bwrap")
    if not path or not os.access(path, os.X_OK) or not _bwrap_works(str(path)):
        return None
    return str(path)


def describe() -> dict[str, str]:
    """For /api/health and the logs: what isolation generated code gets on this machine."""
    if bwrap():
        return {"mode": "bwrap", "note": "filesystem sandbox + clean environment"}
    s = _settings()
    if s.sandbox == "off":
        return {"mode": "env-only", "note": "sandbox turned off (POCMAKER_SANDBOX=off); clean environment only"}
    if not sys.platform.startswith("linux"):
        return {"mode": "env-only", "note": "no filesystem sandbox on this OS; clean environment only"}
    return {"mode": "env-only" if s.sandbox == "auto" else "unavailable",
            "note": "bubblewrap not installed or not usable (sudo apt install bubblewrap); clean environment only"}


def _outermost(paths: list[Path]) -> list[Path]:
    out: list[Path] = []
    for p in sorted({p.resolve() for p in paths}, key=lambda x: len(x.parts)):
        if not any(p == o or p.is_relative_to(o) for o in out):
            out.append(p)
    return out


def hidden_paths() -> list[Path]:
    from .config import REPO_DIR

    s = _settings()
    paths = [Path.home(), REPO_DIR, Path(s.data_dir)]
    mnt = Path("/mnt")
    if mnt.is_dir():  # WSL: Windows drives; hide user profiles (browser data, credentials), keep Program Files
        paths += [d / "Users" for d in mnt.iterdir() if len(d.name) == 1 and (d / "Users").is_dir()]
    return [p for p in _outermost(paths) if p.exists()]


def tool_dirs(path: str | None = None) -> list[Path]:
    """Home directories the sandbox must keep readable so agents' commands find their toolchains.

    The fixed TOOL_DIRS cover the usual installers. Toolchains installed elsewhere in home (e.g. Node unpacked in
    ~/.local/opt and linked from ~/.local/bin) are found from PATH: every PATH entry under home, plus the install
    prefix of each symlinked executable in it whose target is `<prefix>/bin/<tool>` elsewhere in home. Home itself,
    PoC Studio's repo and the data dir are never exposed this way."""
    from .config import REPO_DIR

    home = Path.home().resolve()
    never = [REPO_DIR.resolve(), Path(_settings().data_dir).resolve()]

    def ok(p: Path) -> bool:
        return (p != home and p.is_relative_to(home) and p.exists()
                and not any(p == n or p.is_relative_to(n) or n.is_relative_to(p) for n in never))

    found = [home / rel for rel in TOOL_DIRS]
    for entry in (path if path is not None else os.environ.get("PATH", "")).split(os.pathsep):
        if not entry:
            continue
        try:
            d = Path(entry).resolve()
        except OSError:
            continue
        if not ok(d) or not d.is_dir():
            continue
        found.append(d)
        for f in d.iterdir():
            if f.is_symlink():
                try:
                    target = f.resolve(strict=True)
                except OSError:
                    continue
                if target.parent.name == "bin":  # an install prefix (<prefix>/bin/tool); anything else isn't followed
                    found.append(target.parent.parent)
    return _outermost([p for p in found if ok(p.resolve())])


def wrap(argv: list[str], root: Path, *, ro: list[Path] | None = None, die_with_parent: bool = True) -> list[str]:
    """`argv` inside a bwrap sandbox whose only writable project path is `root` (plus read-only `ro` paths);
    unchanged without a sandbox. The command dies with bwrap and with PoC Studio (no orphans)."""
    bw = bwrap()
    if not bw:
        if _settings().sandbox == "bwrap":
            raise SandboxUnavailable("POCMAKER_SANDBOX=bwrap but bubblewrap is not usable here: " + describe()["note"])
        return argv
    root = Path(root).resolve()
    args = [bw, "--new-session", "--unshare-pid", "--unshare-ipc", "--unshare-uts", "--unshare-cgroup-try",
            "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp"]
    if die_with_parent:
        args.append("--die-with-parent")
    for h in hidden_paths():
        args += ["--tmpfs", str(h)]
    for p in tool_dirs():
        args += ["--ro-bind", str(p), str(p)]
    # Package caches of their own (shared by POCs, never PoC Studio's ~/.cache): a poisoned wheel or tarball can't
    # reach PoC Studio's own installs.
    cache = Path(_settings().data_dir).resolve() / "sandbox-cache"
    cache.mkdir(parents=True, exist_ok=True)
    args += ["--bind", str(cache), str(cache)]
    for var, sub in CACHE_ENV.items():
        args += ["--setenv", var, str(cache / sub)]
    for p in ro or []:
        if Path(p).exists():
            args += ["--ro-bind", str(Path(p).resolve()), str(Path(p).resolve())]
    args += ["--bind", str(root), str(root), "--chdir", str(root), "--"]
    return args + list(argv)


def shell(cmd: str, root: Path, *, ro: list[Path] | None = None, die_with_parent: bool = True) -> list[str] | None:
    """argv to run a shell command sandboxed, or None to run it as a plain shell command (no sandbox here)."""
    argv = wrap(["/bin/sh", "-c", cmd], root, ro=ro, die_with_parent=die_with_parent)
    return argv if argv[0] != "/bin/sh" else None
