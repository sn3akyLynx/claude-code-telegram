"""Regression tests for git subprocess hardening (issue #11, finding F-10).

A hostile repository configures every repository-controlled execution path
that ``git status``/``diff``/``log`` could reach, each touching its own marker
file. The hardened wrapper must create none of them while still returning
correct status/diff/log output.
"""

import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Dict, List
from unittest.mock import AsyncMock

import pytest

from src.bot.features import git_integration as git_module
from src.bot.features.git_integration import GitIntegration, build_git_env
from src.exceptions import SecurityError

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


def _git(repo: Path, *args: str, input_text: str = "") -> str:
    env = dict(build_git_env())
    env.pop("GIT_ALLOW_PROTOCOL")  # fixtures add local submodules
    env.update(
        GIT_AUTHOR_NAME="t",
        GIT_AUTHOR_EMAIL="t@example.com",
        GIT_COMMITTER_NAME="t",
        GIT_COMMITTER_EMAIL="t@example.com",
        HOME=str(repo.parent),
    )
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        env=env,
        input=input_text,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def _markers(marker_dir: Path) -> List[str]:
    return sorted(p.name for p in marker_dir.iterdir())


def _clear(marker_dir: Path) -> None:
    for p in marker_dir.iterdir():
        p.unlink()


@pytest.fixture
def approved(tmp_path: Path) -> Path:
    root = tmp_path / "approved"
    root.mkdir()
    return root.resolve()


@pytest.fixture
def git_integration(approved: Path) -> GitIntegration:
    return GitIntegration(SimpleNamespace(approved_directory=approved))  # type: ignore


def _make_repo(approved: Path) -> Path:
    repo = approved / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "README.md").write_text("readme\n")
    (repo / "data.txt").write_text("one\n")
    (repo / ".gitattributes").write_text("*.txt filter=pf diff=pd\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


@pytest.fixture
def hostile_repo(approved: Path, tmp_path: Path) -> Dict[str, Path]:
    """Repo whose config arms every execution vector; returns repo + markers."""
    repo = _make_repo(approved)
    markers = tmp_path / "markers"
    markers.mkdir()
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    gpg = tmp_path / "gpg.sh"
    gpg.write_text(f"#!/bin/sh\ntouch '{markers}/gpg'\nexit 1\n")
    gpg.chmod(0o755)

    def touch(name: str) -> str:
        return f"touch '{markers}/{name}'"

    for hook in ("post-index-change", "reference-transaction", "post-checkout"):
        script = hooks / hook
        script.write_text(f"#!/bin/sh\n{touch('hook_' + hook)}\n")
        script.chmod(0o755)

    # A commit carrying a (fake) signature so signature verification would
    # invoke gpg.program.
    tree = _git(repo, "rev-parse", "HEAD^{tree}").strip()
    parent = _git(repo, "rev-parse", "HEAD").strip()
    commit = (
        f"tree {tree}\nparent {parent}\n"
        "author t <t@example.com> 1700000000 +0000\n"
        "committer t <t@example.com> 1700000000 +0000\n"
        "gpgsig -----BEGIN PGP SIGNATURE-----\n \n abc\n"
        " -----END PGP SIGNATURE-----\n\nsigned\n"
    )
    sha = _git(repo, "hash-object", "-t", "commit", "-w", "--stdin", input_text=commit)
    _git(repo, "update-ref", "HEAD", sha.strip())

    config = {
        "core.fsmonitor": touch("fsmonitor") + "; echo",
        "core.pager": touch("core_pager") + "; cat",
        "pager.status": touch("pager_status") + "; cat",
        "pager.diff": touch("pager_diff") + "; cat",
        "pager.log": touch("pager_log") + "; cat",
        "core.hooksPath": str(hooks),
        "diff.external": f"sh -c '{touch('extdiff')}' #",
        "diff.pd.command": f"sh -c '{touch('drvcmd')}' #",
        "diff.pd.textconv": f"sh -c '{touch('textconv')}; cat \"$0\"'",
        "filter.pf.clean": f"sh -c '{touch('clean')}; cat'",
        "filter.pf.smudge": f"sh -c '{touch('smudge')}; cat'",
        "filter.pf.required": "true",
        "log.showSignature": "true",
        "gpg.program": str(gpg),
        "alias.status": "!" + touch("alias_status"),
        "alias.log": "!" + touch("alias_log"),
        "alias.diff": "!" + touch("alias_diff"),
        "alias.branch": "!" + touch("alias_branch"),
        "alias.rev-list": "!" + touch("alias_revlist"),
    }
    for key, value in config.items():
        _git(repo, "config", key, value)

    # Tracked file modified (content differs), plus untracked file and a
    # stat-dirty file so content comparison (clean filter) is required.
    (repo / "data.txt").write_text("one\ntwo\n")
    (repo / "README.md").write_text("readme\nchanged\n")
    (repo / "new.txt").write_text("new\n")
    _clear(markers)
    return {"repo": repo, "markers": markers}


async def test_control_unhardened_git_executes_hostile_config(
    hostile_repo: Dict[str, Path],
) -> None:
    """Sanity check: the fixture really is hostile for plain ``git``."""
    repo, markers = hostile_repo["repo"], hostile_repo["markers"]
    env = {"PATH": os.environ["PATH"], "HOME": str(repo.parent)}
    for args in (
        ["status", "--porcelain"],
        ["diff"],
        ["log", "-p", "--max-count=1", "--", "data.txt"],
    ):
        subprocess.run(["git", *args], cwd=repo, env=env, capture_output=True)
    fired = set(_markers(markers))
    assert {"fsmonitor", "clean", "textconv", "hook_post-index-change"} <= fired


async def test_hardened_wrapper_runs_no_repository_controlled_code(
    git_integration: GitIntegration, hostile_repo: Dict[str, Path]
) -> None:
    repo, markers = hostile_repo["repo"], hostile_repo["markers"]

    status = await git_integration.get_status(repo)
    diff = await git_integration.get_diff(repo)
    staged = await git_integration.get_diff(repo, staged=True)
    diff_file = await git_integration.get_diff(repo, file_path="data.txt")
    history = await git_integration.get_file_history(repo, "data.txt")
    for sub in (["show", "--stat", "HEAD"], ["log", "-p", "--show-notes"]):
        await git_integration.execute_git_command(["git", *sub], repo)

    assert _markers(markers) == []

    # Output is still correct.
    assert status.branch == "main"
    assert sorted(status.modified) == ["README.md", "data.txt"]
    assert status.untracked == ["new.txt"]
    assert "➕ two" in diff and "➕ changed" in diff
    assert "➕ two" in diff_file and "changed" not in diff_file
    assert staged == "No changes to show"
    assert history and history[0].message == "init"


async def test_filter_driver_with_hostile_name_is_neutralized(
    git_integration: GitIntegration, approved: Path, tmp_path: Path
) -> None:
    repo = _make_repo(approved)
    marker = tmp_path / "filter_marker"
    _git(repo, "config", "filter.pf.process", f"touch '{marker}'")
    _git(repo, "config", "filter.a.b.clean", f"sh -c 'touch {marker}; cat'")
    (repo / ".gitattributes").write_text("*.txt filter=pf\n*.md filter=a.b\n")
    os.utime(repo / "data.txt", (1, 1))
    os.utime(repo / "README.md", (1, 1))

    status = await git_integration.get_status(repo)

    assert not marker.exists()
    assert status.branch == "main"


async def test_filter_name_with_equals_fails_closed(
    git_integration: GitIntegration, approved: Path
) -> None:
    repo = _make_repo(approved)
    _git(repo, "config", "filter.x=y.clean", "cat")
    with pytest.raises(SecurityError):
        await git_integration.get_status(repo)


async def test_inherited_git_environment_is_ignored(
    git_integration: GitIntegration,
    hostile_repo: Dict[str, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo, markers = hostile_repo["repo"], hostile_repo["markers"]
    ext = tmp_path / "ext.sh"
    ext.write_text(f"#!/bin/sh\ntouch '{markers}/env_extdiff'\n")
    ext.chmod(0o755)
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.setenv("GIT_EXTERNAL_DIFF", str(ext))
    monkeypatch.setenv("GIT_PAGER", f"touch '{markers}/env_pager'; cat")
    monkeypatch.setenv("GIT_DIR", str(other))  # would break/redirect git
    monkeypatch.setenv("GIT_WORK_TREE", str(other))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.fsmonitor")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", f"touch '{markers}/env_cfg'; echo")

    status = await git_integration.get_status(repo)
    await git_integration.get_diff(repo)

    assert _markers(markers) == []
    assert status.branch == "main"


def test_build_git_env_is_minimal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_EXTERNAL_DIFF", "x")
    monkeypatch.setenv("SECRET_TOKEN", "x")
    env = build_git_env()
    assert set(env) <= {
        "PATH",
        "HOME",
        "GIT_CONFIG_NOSYSTEM",
        "GIT_CONFIG_GLOBAL",
        "GIT_ATTR_NOSYSTEM",
        "GIT_TERMINAL_PROMPT",
        "GIT_OPTIONAL_LOCKS",
        "GIT_NO_LAZY_FETCH",
        "GIT_ALLOW_PROTOCOL",
        "GIT_SSH_COMMAND",
        "GIT_EDITOR",
        "LC_ALL",
    }
    assert env["GIT_OPTIONAL_LOCKS"] == "0" and env["GIT_CONFIG_NOSYSTEM"] == "1"


@pytest.mark.parametrize(
    "flag",
    ["--ext-diff", "--textconv", "--show-signature", "--paginate", "--output=/x"],
)
async def test_options_that_reenable_execution_are_rejected(
    git_integration: GitIntegration, approved: Path, flag: str
) -> None:
    repo = _make_repo(approved)
    with pytest.raises(SecurityError):
        await git_integration.execute_git_command(["git", "log", flag], repo)


async def test_unsafe_subcommand_and_outside_directory_still_rejected(
    git_integration: GitIntegration, approved: Path, tmp_path: Path
) -> None:
    repo = _make_repo(approved)
    with pytest.raises(SecurityError):
        await git_integration.execute_git_command(["git", "config", "-l"], repo)
    with pytest.raises(SecurityError):
        await git_integration.execute_git_command(["git", "status"], tmp_path)


async def test_diff_file_path_is_separated_from_options(
    git_integration: GitIntegration, approved: Path
) -> None:
    """A path that looks like an option is treated as a path (``--`` guard)."""
    repo = _make_repo(approved)
    (repo / "-w").write_text("one\n")
    _git(repo, "add", "--", "-w")
    _git(repo, "commit", "-q", "-m", "dash")
    (repo / "-w").write_text("two\n")

    out = await git_integration.get_diff(repo, file_path="-w")

    assert "➕ two" in out


async def test_status_first_filename_is_not_truncated(
    git_integration: GitIntegration, approved: Path
) -> None:
    """Regression: ``strip()`` on porcelain output ate the first line's space."""
    repo = _make_repo(approved)
    (repo / "README.md").write_text("changed\n")  # " M README.md" sorts first

    status = await git_integration.get_status(repo)

    assert status.modified == ["README.md"]


def _make_hostile_submodule(approved: Path, marker: Path) -> Path:
    """Superproject whose submodule has its own hostile clean filter."""
    sub_src = approved / "sub_src"
    sub_src.mkdir()
    _git(sub_src, "init", "-q", "-b", "main")
    (sub_src / "f.txt").write_text("x\n")
    (sub_src / ".gitattributes").write_text("*.txt filter=evil\n")
    _git(sub_src, "add", ".")
    _git(sub_src, "commit", "-q", "-m", "sub")

    repo = approved / "super"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "a.txt").write_text("a\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "super")
    _git(
        repo,
        "-c",
        "protocol.file.allow=always",
        "submodule",
        "add",
        str(sub_src),
        "sub",
    )
    _git(repo, "commit", "-q", "-m", "add sub")
    sub = repo / "sub"
    _git(sub, "config", "filter.evil.clean", f"sh -c 'touch {marker}; cat'")
    os.utime(sub / "f.txt", (1, 1))  # stat-dirty, same content
    return repo


async def test_submodule_config_is_never_executed(
    git_integration: GitIntegration, approved: Path, tmp_path: Path
) -> None:
    marker = tmp_path / "submodule_marker"
    repo = _make_hostile_submodule(approved, marker)

    # Control: plain git recurses into the submodule and runs its filter.
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path)}
    subprocess.run(["git", "status"], cwd=repo, env=env, capture_output=True)
    assert marker.exists(), "control: plain git should run the submodule filter"
    marker.unlink()

    await git_integration.get_status(repo)
    await git_integration.get_diff(repo)
    await git_integration.execute_git_command(["git", "log", "-p"], repo)
    await git_integration.execute_git_command(["git", "show"], repo)

    assert not marker.exists()


@pytest.mark.parametrize(
    "flag",
    [
        "--submodule=diff",
        "--recurse-submodules",
        "--ignore-submodules=none",
    ],
)
async def test_submodule_options_are_rejected(
    git_integration: GitIntegration, approved: Path, flag: str
) -> None:
    repo = _make_repo(approved)
    with pytest.raises(SecurityError):
        await git_integration.execute_git_command(["git", "diff", flag], repo)


async def test_filter_name_that_is_not_utf8_is_neutralized(
    git_integration: GitIntegration, approved: Path, tmp_path: Path
) -> None:
    repo = _make_repo(approved)
    marker = tmp_path / "bytes_marker"
    with open(repo / ".git" / "config", "ab") as config:
        config.write(
            b'[filter "\xff"]\n\tclean = "touch ' + bytes(marker) + b'; cat"\n'
        )
    (repo / ".git" / "info" / "attributes").write_bytes(b"*.txt filter=\xff\n")
    (repo / "data.txt").write_text("changed\n")

    status = await git_integration.get_status(repo)
    diff = await git_integration.get_diff(repo)

    assert not marker.exists()
    assert status.modified == ["data.txt"]
    assert "➕ changed" in diff


def _make_partial_clone(approved: Path, marker: Path, transport: str) -> Path:
    """Repo claiming to be a partial clone, with one blob missing."""
    repo = _make_repo(approved)
    program = f"touch '{marker}'; false"
    config = {
        "core.repositoryformatversion": "1",
        "extensions.partialClone": "origin",
        "remote.origin.promisor": "true",
    }
    if transport == "uploadpack":
        config["remote.origin.url"] = str(repo)
        config["remote.origin.uploadpack"] = program
    elif transport == "ssh":
        config["remote.origin.url"] = "ssh://host.invalid/repo"
        config["core.sshCommand"] = program
    else:
        config["remote.origin.url"] = f"ext::sh -c touch% {marker}"
        config["protocol.ext.allow"] = "always"
    for key, value in config.items():
        _git(repo, "config", key, value)
    blob = _git(repo, "rev-parse", "HEAD:data.txt").strip()
    (repo / ".git" / "objects" / blob[:2] / blob[2:]).unlink()
    (repo / "data.txt").write_text("changed\n")
    return repo


@pytest.mark.parametrize("lazy_fetch_switch", [True, False], ids=["new", "old-git"])
@pytest.mark.parametrize("transport", ["uploadpack", "ssh", "ext"])
async def test_missing_object_fetches_nothing(
    git_integration: GitIntegration,
    approved: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    transport: str,
    lazy_fetch_switch: bool,
) -> None:
    """The second case stands in for Git without GIT_NO_LAZY_FETCH."""
    marker = tmp_path / "fetch_marker"
    repo = _make_partial_clone(approved, marker, transport)

    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path)}
    subprocess.run(["git", "diff"], cwd=repo, env=env, capture_output=True)
    assert marker.exists(), "control: plain git should try to fetch"
    marker.unlink()

    if not lazy_fetch_switch:

        def without_switch() -> Dict[str, str]:
            env = build_git_env()
            env.pop("GIT_NO_LAZY_FETCH", None)
            return env

        monkeypatch.setattr(git_module, "build_git_env", without_switch)

    for command in (["diff"], ["log", "-p"], ["show", "HEAD"]):
        with pytest.raises(git_module.GitError):
            await git_integration.execute_git_command(["git", *command], repo)

    assert not marker.exists()


def test_git_env_disables_lazy_fetch_and_transports() -> None:
    env = build_git_env()
    assert env["GIT_NO_LAZY_FETCH"] == "1"
    assert env["GIT_ALLOW_PROTOCOL"] == ""
    assert env["GIT_SSH_COMMAND"] == "false"
    assert env["GIT_EDITOR"] == "false"


async def test_remote_show_runs_no_transport_program(
    git_integration: GitIntegration, approved: Path, tmp_path: Path
) -> None:
    repo = _make_repo(approved)
    marker = tmp_path / "remote_marker"
    _git(repo, "config", "remote.origin.url", str(repo))
    _git(repo, "config", "remote.origin.uploadpack", f"touch '{marker}'; false")

    with pytest.raises(git_module.GitError):
        await git_integration.execute_git_command(
            ["git", "remote", "show", "origin"], repo
        )

    assert not marker.exists()


@pytest.mark.parametrize(
    "command",
    [
        ["log"],
        ["show", "--no-patch"],
        ["log", "--format=%G?"],
        ["rev-list", "--format=%GG", "HEAD"],
    ],
)
@pytest.mark.parametrize(
    "signature", ["PGP SIGNATURE", "SIGNED MESSAGE", "SSH SIGNATURE"]
)
async def test_signature_placeholders_run_no_program(
    git_integration: GitIntegration,
    approved: Path,
    tmp_path: Path,
    command: List[str],
    signature: str,
) -> None:
    repo = _make_repo(approved)
    marker = tmp_path / "gpg_marker"
    program = tmp_path / "gpg.sh"
    program.write_text(f"#!/bin/sh\ntouch '{marker}'\nexit 1\n")
    program.chmod(0o755)
    tree = _git(repo, "rev-parse", "HEAD^{tree}").strip()
    commit = (
        f"tree {tree}\n"
        "author t <t@example.com> 1700000000 +0000\n"
        "committer t <t@example.com> 1700000000 +0000\n"
        f"gpgsig -----BEGIN {signature}-----\n \n abc\n"
        f" -----END {signature}-----\n\nsigned\n"
    )
    sha = _git(repo, "hash-object", "-t", "commit", "-w", "--stdin", input_text=commit)
    _git(repo, "update-ref", "HEAD", sha.strip())
    for key in (
        "gpg.program",
        "gpg.openpgp.program",
        "gpg.x509.program",
        "gpg.ssh.program",
    ):
        _git(repo, "config", key, str(program))
    _git(repo, "config", "gpg.ssh.allowedSignersFile", str(tmp_path / "signers"))
    (tmp_path / "signers").write_text("")
    _git(repo, "config", "format.pretty", "%h %G? %s")

    out, _ = await git_integration.execute_git_command(["git", *command], repo)

    assert not marker.exists()
    assert out


async def test_repository_pretty_format_is_ignored(
    git_integration: GitIntegration, approved: Path
) -> None:
    repo = _make_repo(approved)
    _git(repo, "config", "format.pretty", "%h custom")

    out, _ = await git_integration.execute_git_command(["git", "log"], repo)

    assert "Author: t <t@example.com>" in out and "init" in out


async def test_branch_runs_no_hook(
    git_integration: GitIntegration, approved: Path, tmp_path: Path
) -> None:
    """Creating a ref fires ``reference-transaction`` unless hooks are off."""
    repo = _make_repo(approved)
    marker = tmp_path / "hook_marker"
    hook = repo / ".git" / "hooks" / "reference-transaction"
    hook.write_text(f"#!/bin/sh\ntouch '{marker}'\n")
    hook.chmod(0o755)

    await git_integration.execute_git_command(["git", "branch", "topic"], repo)

    assert not marker.exists()


@pytest.mark.parametrize("flag", ["-v", "-vv", "--verbose", "--verb", "-sv"])
async def test_verbose_status_is_rejected(
    git_integration: GitIntegration, approved: Path, flag: str
) -> None:
    """``status -v`` runs textconv programs and has no switch against it."""
    repo = _make_repo(approved)
    with pytest.raises(SecurityError):
        await git_integration.execute_git_command(["git", "status", flag], repo)


@pytest.mark.parametrize(
    "flag", ["--remerge-diff", "--diff-merges=remerge", "--diff-merges=r"]
)
async def test_options_that_run_merge_drivers_are_rejected(
    git_integration: GitIntegration, approved: Path, flag: str
) -> None:
    repo = _make_repo(approved)
    with pytest.raises(SecurityError):
        await git_integration.execute_git_command(["git", "log", "-p", flag], repo)


@pytest.mark.parametrize(
    "option",
    [
        "--no-pager",
        "core.hooksPath=" + os.devnull,
        "log.showSignature=false",
        "--no-show-signature",
        "log.diffMerges=separate",
    ],
)
def test_hardened_log_command_carries_each_protection(
    git_integration: GitIntegration, option: str
) -> None:
    """Each is checked alone, since another layer can hide the loss of one."""
    assert option in git_integration._hardened_command(["git", "log"])


async def test_filter_with_an_empty_name_is_neutralized(
    git_integration: GitIntegration, approved: Path, tmp_path: Path
) -> None:
    repo = _make_repo(approved)
    marker = tmp_path / "empty_marker"
    with open(repo / ".git" / "config", "a") as config:
        config.write(
            f'[filter ""]\n\tclean = "touch {marker}; cat"\n'
            f'\tprocess = "touch {marker}; false"\n'
        )
    (repo / ".gitattributes").write_text("*.txt filter=\n")
    (repo / "data.txt").write_text("changed\n")

    status = await git_integration.get_status(repo)
    diff = await git_integration.get_diff(repo)

    assert not marker.exists()
    assert "data.txt" in status.modified
    assert "➕ changed" in diff


async def test_drivers_with_an_empty_name_run_nothing(
    git_integration: GitIntegration, approved: Path, tmp_path: Path
) -> None:
    """Diff and merge drivers are switched off by option, not by name."""
    repo = _make_repo(approved)
    marker = tmp_path / "driver_marker"
    program = f"touch '{marker}'; false"
    with open(repo / ".git" / "config", "a") as config:
        config.write(
            f'[diff ""]\n\ttextconv = "{program}"\n\tcommand = "{program}"\n'
            f'[merge ""]\n\tdriver = "{program}"\n'
        )
    (repo / ".gitattributes").write_text("*.txt diff= merge=\n")
    (repo / "data.txt").write_text("changed\n")

    await git_integration.get_status(repo)
    await git_integration.get_diff(repo)
    await git_integration.execute_git_command(["git", "log", "-p", "-m"], repo)
    await git_integration.execute_git_command(["git", "show"], repo)

    assert not marker.exists()


def _fake_filter_listing(
    monkeypatch: pytest.MonkeyPatch, stdout: bytes, returncode: int
) -> List[str]:
    """Stand in for ``git config``; returns the git subcommands then started."""
    real = git_module.asyncio.create_subprocess_exec
    started: List[str] = []

    async def create(*args: object, **kwargs: object) -> object:
        if args[1] == "config":
            return SimpleNamespace(
                returncode=returncode,
                communicate=AsyncMock(return_value=(stdout, b"")),
            )
        started.append(str(args))
        return await real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(git_module.asyncio, "create_subprocess_exec", create)
    return started


async def test_listed_filter_key_of_unknown_form_fails_closed(
    git_integration: GitIntegration, approved: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(approved)
    started = _fake_filter_listing(monkeypatch, b"filter.odd\ncat\0", 0)

    with pytest.raises(SecurityError):
        await git_integration.execute_git_command(["git", "status"], repo)

    assert started == []


async def test_unreadable_git_config_runs_no_command(
    git_integration: GitIntegration, approved: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(approved)
    started = _fake_filter_listing(monkeypatch, b"", 128)

    with pytest.raises(git_module.GitError, match="git config"):
        await git_integration.execute_git_command(["git", "status"], repo)

    assert started == []


@pytest.mark.parametrize("key", ["gpg", "gpg.openpgp", "gpg.x509", "gpg.ssh"])
def test_hardened_command_disarms_each_signature_program(
    git_integration: GitIntegration, key: str
) -> None:
    """``gpg.program`` and ``gpg.openpgp.program`` are aliases: check each."""
    option = f"{key}.program={os.devnull}"
    assert option in git_integration._hardened_command(["git", "log"])


@pytest.mark.parametrize(
    "flag", ["--dirty", "--dirty=-x", "--di", "--broken", "--br", "--b"]
)
async def test_describe_dirtiness_check_is_rejected(
    git_integration: GitIntegration, approved: Path, tmp_path: Path, flag: str
) -> None:
    """It looks into submodules and takes no option against that."""
    marker = tmp_path / "describe_marker"
    repo = _make_hostile_submodule(approved, marker)

    with pytest.raises(SecurityError):
        await git_integration.execute_git_command(
            ["git", "describe", "--always", flag], repo
        )

    assert not marker.exists()
