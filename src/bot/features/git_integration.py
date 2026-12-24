"""Git integration for safe repository operations.

Hardening (issue #11, finding F-10)
-----------------------------------
Repositories under ``APPROVED_DIRECTORY`` may be hostile (or edited by a
prompt-injected Claude session), and git itself executes programs named in the
repository's ``.git/config`` / ``.gitattributes``. Every invocation made by
this module therefore goes through :meth:`GitIntegration._hardened_command` and
:func:`build_git_env`, which neutralize those vectors while keeping the
argument-array execution model (no shell is ever involved):

* ``core.fsmonitor=false`` -- git-config ``core.fsmonitor``
* ``core.hooksPath=/dev/null`` plus ``GIT_OPTIONAL_LOCKS=0`` -- hooks such as
  ``post-index-change`` fire when ``git status`` refreshes the index (githooks)
* ``--no-ext-diff`` / ``--no-textconv`` -- ``diff.external``,
  ``diff.<driver>.command`` and ``diff.<driver>.textconv`` (git-diff)
* ``--no-show-signature`` and ``log.showSignature=false`` -- ``gpg.program``
* ``format.pretty=medium`` and every ``gpg*.program`` pointed at ``/dev/null``
  -- ``%G`` placeholders verify signatures whatever the options above say
* ``filter.<name>.{clean,smudge,process}`` found in the repository config are
  blanked and ``filter.<name>.required=false`` (gitattributes: filter drivers
  run when ``status``/``diff`` compare working-tree content). Names are handled
  as bytes, as git does
* ``GIT_NO_LAZY_FETCH=1`` and, for git without it, an empty
  ``GIT_ALLOW_PROTOCOL`` and inert ``GIT_SSH_COMMAND`` -- a partial clone with
  a missing object would otherwise contact its remote, running
  ``remote.<name>.uploadpack``, ``core.sshCommand`` or a remote helper
* ``status -v`` (textconv) and ``--remerge-diff``/``--diff-merges`` (merge
  drivers) are rejected, ``log.diffMerges`` is pinned
* ``describe --dirty``/``--broken`` are rejected (they look into submodules)
* ``GIT_EDITOR=false`` -- ``core.editor``
* ``--ignore-submodules=all`` and ``submodule.recurse=false`` -- status/diff
  would otherwise run git inside submodules, whose own config/filters are not
  covered by the filter overrides (submodule changes are therefore not shown)
* ``--no-pager`` -- ``core.pager`` / ``pager.<cmd>``
* a minimal child environment (no inherited ``GIT_DIR``, ``GIT_EXTERNAL_DIFF``,
  ``GIT_PAGER``, ``GIT_CONFIG_*`` ...), system/global config disabled.

Git-version assumptions: ``GIT_CONFIG_GLOBAL`` needs git >= 2.32 (older
versions are covered by pointing ``HOME`` at a non-existent directory),
``GIT_NO_LAZY_FETCH`` >= 2.45 (git(1)), ``GIT_ALLOW_PROTOCOL`` >= 2.6.1,
``GIT_OPTIONAL_LOCKS`` >= 2.15, ``--no-show-signature`` >= 2.10. See
docs/configuration.md ("Git subprocess hardening") for documentation links.
"""

import asyncio
import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple, Union

from src.config.settings import Settings
from src.exceptions import SecurityError

logger = logging.getLogger(__name__)


class GitError(Exception):
    """Git operation error."""


def build_git_env() -> Dict[str, str]:
    """Build a minimal, deterministic environment for git child processes.

    Nothing is inherited from the bot's environment except ``PATH`` so that
    ``GIT_DIR``, ``GIT_WORK_TREE``, ``GIT_EXTERNAL_DIFF``, ``GIT_PAGER``,
    ``GIT_CONFIG_*`` and similar variables cannot redirect or arm git.
    """
    return {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        # No user config: HOME covers git < 2.32, GIT_CONFIG_GLOBAL >= 2.32.
        "HOME": "/nonexistent",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_OPTIONAL_LOCKS": "0",
        # Never fetch a missing object. Older git ignores the first variable,
        # so no transport is allowed either, and ssh has nothing to run.
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_ALLOW_PROTOCOL": "",
        "GIT_SSH_COMMAND": "false",
        "GIT_EDITOR": "false",
        "LC_ALL": "C",
    }


@dataclass
class GitStatus:
    """Git repository status."""

    branch: str
    modified: List[str]
    added: List[str]
    deleted: List[str]
    untracked: List[str]
    ahead: int
    behind: int

    @property
    def is_clean(self) -> bool:
        """Check if working directory is clean."""
        return not any([self.modified, self.added, self.deleted, self.untracked])


@dataclass
class CommitInfo:
    """Git commit information."""

    hash: str
    author: str
    date: datetime
    message: str
    files_changed: int
    insertions: int
    deletions: int


class GitIntegration:
    """Safe git integration for repositories."""

    # Safe git commands allowed
    SAFE_COMMANDS: Set[str] = {
        "status",
        "log",
        "diff",
        "branch",
        "remote",
        "show",
        "ls-files",
        "ls-tree",
        "rev-parse",
        "rev-list",
        "describe",
    }

    # Dangerous patterns to block
    DANGEROUS_PATTERNS = [
        r"--exec",
        r"--upload-pack",
        r"--receive-pack",
        r"-c\s*core\.gitProxy",
        r"-c\s*core\.sshCommand",
        # Options that re-enable what the wrapper turns off, or write files.
        r"--ext-diff",
        r"--textconv",
        r"--show-signature",
        r"--paginate",
        r"--open-files-in-pager",
        r"--output",
        r"--submodule",
        r"--recurse-submodules",
        r"--ignore-submodules",
        r"--remerge-diff",
        r"--diff-merges",
    ]

    # ``status -v``, in a short-option cluster or as an abbreviated long option.
    _VERBOSE_STATUS_RE = re.compile(r"^(-[^-]*v|--v)")
    # ``describe --dirty``/``--broken``, also abbreviated: the check looks into
    # submodules and ``describe`` has no option to leave them out.
    _DIRTY_DESCRIBE_RE = re.compile(r"^--(di|b)")

    # Subcommands that accept diff options / signature options.
    _DIFF_COMMANDS: Set[str] = {"diff", "log", "show"}
    _SIGNATURE_COMMANDS: Set[str] = {"log", "show"}
    _SUBMODULE_AWARE_COMMANDS: Set[str] = {"status", "diff", "log", "show"}

    # The name may be empty (``[filter ""]``) but never holds a newline.
    _FILTER_KEY_RE = re.compile(rb"^filter\.(?P<name>.*)\.(clean|smudge|process)$")

    def __init__(self, settings: Settings):
        """Initialize git integration.

        Args:
            settings: Application settings
        """
        self.settings = settings
        self.approved_dir = Path(settings.approved_directory)

    def _hardened_command(
        self, command: List[str], filter_overrides: Optional[List[bytes]] = None
    ) -> List[Union[str, bytes]]:
        """Return ``command`` with repository-controlled execution disabled.

        ``command`` must already have passed the SAFE_COMMANDS check.
        """
        subcommand = command[1]
        hardened: List[Union[str, bytes]] = [
            "git",
            "--no-pager",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "core.hooksPath=" + os.devnull,
            "-c",
            "log.showSignature=false",
            "-c",
            "submodule.recurse=false",
            "-c",
            "diff.submodule=short",
            "-c",
            "status.submoduleSummary=false",
            "-c",
            "log.diffMerges=separate",
            "-c",
            "format.pretty=medium",
        ]
        for key in ("gpg", "gpg.openpgp", "gpg.x509", "gpg.ssh"):
            hardened.extend(["-c", f"{key}.program={os.devnull}"])
        for override in filter_overrides or []:
            hardened.extend(["-c", override])
        hardened.append(subcommand)
        if subcommand in self._SUBMODULE_AWARE_COMMANDS:
            # Never run git (and its config/filters) inside a submodule.
            hardened.append("--ignore-submodules=all")
        if subcommand in self._DIFF_COMMANDS:
            hardened.extend(["--no-ext-diff", "--no-textconv"])
        if subcommand in self._SIGNATURE_COMMANDS:
            hardened.append("--no-show-signature")
        hardened.extend(command[2:])
        return hardened

    async def _filter_overrides(self, cwd: Path, env: Dict[str, str]) -> List[bytes]:
        """Config overrides blanking every ``filter.<name>`` driver in the repo.

        Clean/smudge/process filters are executed by ``git status``/``git diff``
        to compare working-tree content, and there is no flag to disable them,
        so each configured driver is neutralized by name. ``git config`` only
        reads configuration and never executes anything.
        """
        process = await asyncio.create_subprocess_exec(
            "git",
            "config",
            "--null",
            "--get-regexp",
            r"^filter\..*\.(clean|smudge|process)$",
            cwd=cwd,
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await process.communicate()
        if process.returncode not in (0, 1):  # 1: no filter configured
            raise GitError("Could not read the repository's git config")

        # Bytes throughout: a name need not be valid UTF-8, and a lossy decode
        # would override some other driver.
        names: List[bytes] = []
        for entry in stdout.split(b"\0"):
            if not entry:
                continue
            match = self._FILTER_KEY_RE.match(entry.split(b"\n", 1)[0])
            if not match:
                # Listed by git but not understood, so it cannot be overridden.
                raise SecurityError("Unsupported git filter key in repository")
            if match.group("name") not in names:
                names.append(match.group("name"))

        overrides: List[bytes] = []
        for name in names:
            if b"=" in name:
                # ``-c key=value`` cannot express this key; fail closed.
                raise SecurityError("Unsupported git filter name in repository")
            prefix = b"filter." + name
            overrides.extend(
                [
                    prefix + b".clean=",
                    prefix + b".smudge=",
                    prefix + b".process=",
                    prefix + b".required=false",
                ]
            )
        return overrides

    async def execute_git_command(
        self, command: List[str], cwd: Path
    ) -> Tuple[str, str]:
        """Execute safe git command.

        Args:
            command: Git command parts
            cwd: Working directory

        Returns:
            Tuple of (stdout, stderr)

        Raises:
            SecurityError: If command is unsafe
            GitError: If git command fails
        """
        # Validate command safety
        if not command or command[0] != "git":
            raise SecurityError("Only git commands allowed")

        if len(command) < 2 or command[1] not in self.SAFE_COMMANDS:
            raise SecurityError(f"Unsafe git command: {command[1]}")

        # Check for dangerous patterns
        cmd_str = " ".join(command)
        for pattern in self.DANGEROUS_PATTERNS:
            if re.search(pattern, cmd_str, re.IGNORECASE):
                raise SecurityError(f"Dangerous pattern detected: {pattern}")

        if command[1] == "status" and any(
            self._VERBOSE_STATUS_RE.match(arg) for arg in command[2:]
        ):
            raise SecurityError("Verbose git status is not allowed")

        if command[1] == "describe" and any(
            self._DIRTY_DESCRIBE_RE.match(arg) for arg in command[2:]
        ):
            raise SecurityError("git describe --dirty/--broken is not allowed")

        # Validate working directory
        try:
            cwd = cwd.resolve()
            if not cwd.is_relative_to(self.approved_dir):
                raise SecurityError("Repository outside approved directory")
        except Exception:
            raise SecurityError("Invalid repository path")

        # Execute command (hardened argument array, sanitized environment)
        try:
            env = build_git_env()
            filter_overrides = await self._filter_overrides(cwd, env)
            process = await asyncio.create_subprocess_exec(
                *self._hardened_command(command, filter_overrides),
                cwd=cwd,
                env=env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )

            stdout, stderr = await process.communicate()

            if process.returncode != 0:
                raise GitError(f"Git command failed: {stderr.decode()}")

            return stdout.decode(), stderr.decode()

        except asyncio.TimeoutError:
            raise GitError("Git command timed out")
        except SecurityError:
            raise
        except Exception as e:
            logger.error(f"Git command error: {e}")
            raise GitError(f"Failed to execute git command: {e}")

    async def get_status(self, repo_path: Path) -> GitStatus:
        """Get repository status.

        Args:
            repo_path: Repository path

        Returns:
            Git status information
        """
        # Get branch and tracking info
        branch_out, _ = await self.execute_git_command(
            ["git", "branch", "--show-current"], repo_path
        )
        branch = branch_out.strip() or "HEAD"

        # Get file status
        status_out, _ = await self.execute_git_command(
            ["git", "status", "--porcelain=v1"], repo_path
        )

        modified = []
        added = []
        deleted = []
        untracked = []

        for line in status_out.splitlines():
            if not line:
                continue

            status = line[:2]
            filename = line[3:]

            if status == "??":
                untracked.append(filename)
            elif "M" in status:
                modified.append(filename)
            elif "A" in status:
                added.append(filename)
            elif "D" in status:
                deleted.append(filename)

        # Get ahead/behind counts
        ahead = behind = 0
        try:
            # Try to get upstream tracking info
            rev_out, _ = await self.execute_git_command(
                ["git", "rev-list", "--count", "--left-right", "HEAD...@{upstream}"],
                repo_path,
            )
            if rev_out.strip():
                parts = rev_out.strip().split("\t")
                if len(parts) == 2:
                    ahead = int(parts[0])
                    behind = int(parts[1])
        except GitError:
            # No upstream configured
            pass

        return GitStatus(
            branch=branch,
            modified=modified,
            added=added,
            deleted=deleted,
            untracked=untracked,
            ahead=ahead,
            behind=behind,
        )

    async def get_diff(
        self, repo_path: Path, staged: bool = False, file_path: Optional[str] = None
    ) -> str:
        """Get repository diff.

        Args:
            repo_path: Repository path
            staged: Show staged changes
            file_path: Specific file to diff

        Returns:
            Formatted diff output
        """
        command = ["git", "diff"]

        if staged:
            command.append("--staged")

        # Add formatting options
        command.extend(["--no-color", "--minimal"])

        if file_path:
            # Validate file path
            file_path_obj = (repo_path / file_path).resolve()
            if not file_path_obj.is_relative_to(repo_path):
                raise SecurityError("File path outside repository")
            command.extend(["--", file_path])

        diff_out, _ = await self.execute_git_command(command, repo_path)

        if not diff_out.strip():
            return "No changes to show"

        # Format diff with indicators
        lines = []
        for line in diff_out.split("\n"):
            if line.startswith("+") and not line.startswith("+++"):
                lines.append(f"➕ {line[1:]}")
            elif line.startswith("-") and not line.startswith("---"):
                lines.append(f"➖ {line[1:]}")
            elif line.startswith("@@"):
                lines.append(f"📍 {line}")
            else:
                lines.append(line)

        return "\n".join(lines)

    async def get_file_history(
        self, repo_path: Path, file_path: str, limit: int = 10
    ) -> List[CommitInfo]:
        """Get file commit history.

        Args:
            repo_path: Repository path
            file_path: File to get history for
            limit: Maximum commits to return

        Returns:
            List of commit information
        """
        # Validate file path
        file_path_obj = (repo_path / file_path).resolve()
        if not file_path_obj.is_relative_to(repo_path):
            raise SecurityError("File path outside repository")

        # Get commit log with stats
        log_out, _ = await self.execute_git_command(
            [
                "git",
                "log",
                f"--max-count={limit}",
                "--pretty=format:%H|%an|%aI|%s",
                "--numstat",
                "--",
                file_path,
            ],
            repo_path,
        )

        commits = []
        current_commit = None

        for line in log_out.strip().split("\n"):
            if not line:
                continue

            if "|" in line and len(line.split("|")) == 4:
                # Commit info line
                parts = line.split("|")

                if current_commit:
                    commits.append(current_commit)

                current_commit = CommitInfo(
                    hash=parts[0][:8],  # Short hash
                    author=parts[1],
                    date=datetime.fromisoformat(parts[2].replace("Z", "+00:00")),
                    message=parts[3],
                    files_changed=0,
                    insertions=0,
                    deletions=0,
                )
            elif current_commit and "\t" in line:
                # Numstat line
                parts = line.split("\t")
                if len(parts) == 3:
                    try:
                        insertions = int(parts[0]) if parts[0] != "-" else 0
                        deletions = int(parts[1]) if parts[1] != "-" else 0
                        current_commit.insertions += insertions
                        current_commit.deletions += deletions
                        current_commit.files_changed += 1
                    except ValueError:
                        pass

        if current_commit:
            commits.append(current_commit)

        return commits

    def format_status(self, status: GitStatus) -> str:
        """Format git status for display.

        Args:
            status: Git status object

        Returns:
            Formatted status string
        """
        lines = [f"🌿 Branch: {status.branch}"]

        # Add tracking info
        if status.ahead or status.behind:
            tracking = []
            if status.ahead:
                tracking.append(f"↑{status.ahead}")
            if status.behind:
                tracking.append(f"↓{status.behind}")
            lines.append(f"📊 Tracking: {' '.join(tracking)}")

        if status.is_clean:
            lines.append("✅ Working tree clean")
        else:
            if status.modified:
                lines.append(f"📝 Modified: {len(status.modified)} files")
                for f in status.modified[:5]:  # Show first 5
                    lines.append(f"  • {f}")
                if len(status.modified) > 5:
                    lines.append(f"  ... and {len(status.modified) - 5} more")

            if status.added:
                lines.append(f"➕ Added: {len(status.added)} files")
                for f in status.added[:5]:
                    lines.append(f"  • {f}")
                if len(status.added) > 5:
                    lines.append(f"  ... and {len(status.added) - 5} more")

            if status.deleted:
                lines.append(f"➖ Deleted: {len(status.deleted)} files")
                for f in status.deleted[:5]:
                    lines.append(f"  • {f}")
                if len(status.deleted) > 5:
                    lines.append(f"  ... and {len(status.deleted) - 5} more")

            if status.untracked:
                lines.append(f"❓ Untracked: {len(status.untracked)} files")
                for f in status.untracked[:5]:
                    lines.append(f"  • {f}")
                if len(status.untracked) > 5:
                    lines.append(f"  ... and {len(status.untracked) - 5} more")

        return "\n".join(lines)

    def format_history(self, commits: List[CommitInfo]) -> str:
        """Format commit history for display.

        Args:
            commits: List of commits

        Returns:
            Formatted history string
        """
        if not commits:
            return "No commit history found"

        lines = ["📜 Commit History:"]

        for commit in commits:
            lines.append(
                f"\n🔹 {commit.hash} - {commit.date.strftime('%Y-%m-%d %H:%M')}"
            )
            lines.append(f"   👤 {commit.author}")
            lines.append(f"   💬 {commit.message}")

            if commit.files_changed:
                stats = []
                if commit.insertions:
                    stats.append(f"+{commit.insertions}")
                if commit.deletions:
                    stats.append(f"-{commit.deletions}")
                lines.append(
                    f"   📊 {commit.files_changed} files changed, {' '.join(stats)}"
                )

        return "\n".join(lines)
