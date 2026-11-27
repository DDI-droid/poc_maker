"""Filesystem sandbox for generated code (bubblewrap on Linux/WSL). Skipped where bwrap isn't usable; set
POCMAKER_BWRAP_PATH to test with a bwrap binary that isn't on PATH."""

import os
import sys
from pathlib import Path

import pytest

from pocmaker import config, sandbox
from pocmaker.workspace import Workspace


def _settings(monkeypatch, tmp_path, **kw):
    s = config.get_settings().model_copy(update={"data_dir": tmp_path / "data", **kw})
    monkeypatch.setattr(sandbox, "_settings", lambda: s)
    return s


def test_no_sandbox_means_plain_shell_and_env_only(monkeypatch, tmp_path):
    _settings(monkeypatch, tmp_path, sandbox="off")
    assert sandbox.shell("echo hi", tmp_path) is None
    assert sandbox.describe()["mode"] == "env-only"


def test_required_sandbox_refuses_to_run_without_bwrap(monkeypatch, tmp_path):
    _settings(monkeypatch, tmp_path, sandbox="bwrap")
    monkeypatch.setattr(sandbox, "bwrap", lambda: None)
    with pytest.raises(sandbox.SandboxUnavailable):
        sandbox.shell("echo hi", tmp_path)


def test_outermost_hidden_paths_only():
    a, b, c = Path("/x"), Path("/x/y"), Path("/z")
    assert set(sandbox._outermost([b, a, c])) == {a.resolve(), c.resolve()}


def _fake_home_with_linked_tool(tmp_path: Path) -> Path:
    """A home like box1's: Node-style tool unpacked in ~/.local/opt, linked from ~/.local/bin; plus a stray link to a
    script in ~/Documents that must not expose the folder."""
    home = tmp_path / "home"
    tool = home / ".local/opt/tool-v1/bin/hello"
    tool.parent.mkdir(parents=True)
    tool.write_text("#!/bin/sh\necho hello-from-tool\n", encoding="utf-8")
    tool.chmod(0o755)
    script = home / "Documents/private/notes.sh"
    script.parent.mkdir(parents=True)
    script.write_text("#!/bin/sh\necho secret\n", encoding="utf-8")
    links = home / ".local/bin"
    links.mkdir(parents=True)
    try:
        (links / "hello").symlink_to(tool)
        (links / "notes").symlink_to(script)
    except OSError:
        pytest.skip("symlinks not permitted here")
    return home


def test_toolchains_linked_from_path_stay_visible(monkeypatch, tmp_path):
    home = _fake_home_with_linked_tool(tmp_path)
    _settings(monkeypatch, tmp_path)
    monkeypatch.setattr(Path, "home", lambda: home)
    found = sandbox.tool_dirs(path=os.pathsep.join([str(home / ".local/bin"), str(home), "/usr/bin"]))
    resolved = {p.resolve() for p in found}
    assert (home / ".local/bin").resolve() in resolved
    assert (home / ".local/opt/tool-v1").resolve() in resolved      # followed: <prefix>/bin/<tool>
    assert home.resolve() not in resolved                            # a PATH entry of home itself: never
    assert not any(p.is_relative_to((home / "Documents").resolve()) for p in resolved)  # stray link: not followed


def test_child_path_drops_pocmakers_own_venv(monkeypatch):
    own = sandbox._own_venv_bin()
    if own is None:
        pytest.skip("not running inside a virtualenv")
    monkeypatch.setenv("PATH", os.pathsep.join([str(own), "/usr/bin"]))
    path = sandbox.clean_env()["PATH"].split(os.pathsep)
    assert str(own) not in path and "/usr/bin" in path


def _usable() -> bool:
    if not sys.platform.startswith("linux"):
        return False
    s = config.get_settings()
    return sandbox.bwrap() is not None or bool(s.bwrap_path)


@pytest.mark.skipif(not _usable(), reason="bubblewrap not usable here (Linux only; sudo apt install bubblewrap)")
async def test_sandboxed_commands_can_only_touch_their_workspace(monkeypatch, tmp_path):
    home = Path.home()
    data = tmp_path / "data"
    secret_store = data / "secrets" / "poc_other.json"
    secret_store.parent.mkdir(parents=True)
    secret_store.write_text('{"LLM_API_KEY": "user-key"}', encoding="utf-8")
    other_project = data / "projects" / "poc_other" / "workspace" / "app.py"
    other_project.parent.mkdir(parents=True)
    other_project.write_text("x = 1", encoding="utf-8")
    ws_root = data / "projects" / "poc_me" / "workspace"
    _settings(monkeypatch, tmp_path, sandbox="bwrap")
    from pocmaker.config import REPO_DIR

    ws = Workspace(ws_root)
    out = await ws.run(
        f"echo ok > mine.txt && cat mine.txt; "
        f"cat {secret_store} 2>&1 | head -1; "
        f"ls {other_project} 2>&1 | head -1; "
        f"ls {REPO_DIR / 'backend' / 'pyproject.toml'} 2>&1 | head -1; "
        f"ls -A {home} | wc -l; "
        f"touch /usr/pwned 2>&1 | head -1; "
        f"echo pids=$(ls /proc | grep -c '^[0-9]'); "
        f"echo uvcache=$UV_CACHE_DIR; touch $UV_CACHE_DIR.probe && echo cache-writable")
    assert out.startswith("exit 0"), out
    assert (ws_root / "mine.txt").read_text().strip() == "ok"   # its own workspace: writable
    assert "user-key" not in out                                  # other projects' stored keys: hidden
    assert "No such file" in out.split("\n")[3]                   # other projects' code: hidden
    assert "No such file" in out.split("\n")[4]                   # PoC Studio's own repo (its .env): hidden
    lines = out.split("\n")
    assert any("Read-only file system" in l or "Permission denied" in l for l in lines)  # system: read-only
    pids = int(next(l for l in lines if l.startswith("pids=")).split("=")[1])
    assert pids < 10                                              # own PID namespace: can't see host processes
    assert f"uvcache={data / 'sandbox-cache' / 'uv'}" in out and "cache-writable" in out  # its own package cache


@pytest.mark.skipif(not _usable(), reason="bubblewrap not usable here (Linux only; sudo apt install bubblewrap)")
async def test_sandboxed_commands_find_toolchains_installed_outside_the_usual_dirs(monkeypatch, tmp_path):
    """box1 regression: Node lives in ~/.local/opt, linked from ~/.local/bin; inside the sandbox `node` was 'not
    found', so every frontend build check failed."""
    home = _fake_home_with_linked_tool(tmp_path)
    _settings(monkeypatch, tmp_path, sandbox="bwrap")
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setenv("PATH", os.pathsep.join([str(home / ".local/bin"), "/usr/bin", "/bin"]))
    ws = Workspace(tmp_path / "data" / "projects" / "poc_me" / "workspace")
    out = await ws.run(f"hello; ls {home / 'Documents'} 2>&1 | head -1")
    assert "hello-from-tool" in out, out
    assert "private" not in out  # the rest of home stays hidden
