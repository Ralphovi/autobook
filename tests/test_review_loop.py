"""The review loop run by hand: ``review-file`` into a private file, ``decide`` back.

``decide`` refuses a review file that group or others have access to (proposal 0005
section 12), and a shell redirection under the usual umask ``022`` makes such a file. The
help of both commands says so, and what to do. The commands it gives are taken out of the
help and run unchanged. The store is synthetic, built as ``tests/test_decide.py`` builds it.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import stat
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from tests import test_decide

COMMAND = "(umask 077 && autobook review-file > FILE)"

# Reasons `decide` names, and the words the help begins its advice on each with.
MODE = "(mode 0644, not 0600)"
ACL = "it has an access control list (ACL)"
ADVICE = {MODE: "For its mode", ACL: "For an ACL"}

# A default ACL as the kernel takes it (linux/posix_acl_xattr.h): entries of tag,
# permissions and ID. The named entry is the running user's own ID, because a sandbox may
# map no other; the check refuses any named entry.
DEFAULT_ACL = "system.posix_acl_default"
NO_ID = 0xFFFFFFFF
READABLE = [(0x01, 7, NO_ID), (0x04, 5, NO_ID), (0x20, 5, NO_ID)]
NAMED = [READABLE[0], (0x02, 4, os.getuid()), READABLE[1], (0x10, 5, NO_ID), READABLE[2]]

needs_setfacl = pytest.mark.skipif(
    shutil.which("setfacl") is None, reason="setfacl is not installed"
)


class Shell:
    """``/bin/sh`` under umask ``022``, in an empty directory, ``autobook`` on ``PATH``."""

    def __init__(self, root: Path, config: Path) -> None:
        self.config = shlex.quote(str(config))
        self.work = root / "work"
        self.work.mkdir()
        # `autobook` itself need not be installed: a script runs it with this interpreter.
        bin_dir = root / "bin"
        bin_dir.mkdir()
        script = bin_dir / "autobook"
        run = "from autobook.cli import main; raise SystemExit(main())"
        script.write_text(
            f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -c {shlex.quote(run)} "$@"\n',
            encoding="utf-8",
        )
        script.chmod(0o700)
        self.env = dict(
            os.environ,
            PATH=os.pathsep.join([str(bin_dir), os.environ.get("PATH", os.defpath)]),
            PYTHONPATH=os.pathsep.join(path for path in sys.path if path),
            # Since Python 3.14 argparse colours its help, into a pipe too where
            # FORCE_COLOR is set, as it is in CI. This setting goes before that one.
            PYTHON_COLORS="0",
        )

    def run(self, command: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(  # noqa: S603 - our own script and the help's commands
            ["/bin/sh", "-c", command],
            cwd=self.work,
            env=self.env,
            umask=0o022,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )

    def do(self, command: str) -> None:
        done = self.run(command)
        assert (done.returncode, done.stderr) == (0, ""), command

    def help(self, command: str = "") -> str:
        shown = self.run(f"autobook {command} --help")
        assert shown.returncode == 0, shown.stderr
        return shown.stdout

    def line_with(self, words: str) -> str:
        """The line of ``review-file --help`` that gives the command with ``words`` in it."""
        lines = self.help("review-file").splitlines()
        found = [line for line in lines if line.startswith("  ") and words in line]
        assert len(found) == 1, f"the help gives no one command with {words!r} in it"
        return found[0]

    def command_after(self, words: str) -> str:
        """The command ``review-file --help`` gives right after ``words``."""
        text = _collapsed(self.help("review-file"))
        found = re.search(rf"{re.escape(words)}[^`.]*, run `([^`]+)`", text)
        assert found, f"the help gives no command after {words!r}"
        return found[1]

    def inherit(self, entries: list[tuple[int, int, int]]) -> None:
        """Make the directory ``0700``, with a default ACL its new files take."""
        self.work.chmod(0o700)
        acl = struct.pack("<I", 2) + b"".join(struct.pack("<HHI", *entry) for entry in entries)
        os.setxattr(self.work, DEFAULT_ACL, acl)

    def mode(self, name: str) -> int:
        return stat.S_IMODE((self.work / name).stat().st_mode)

    def accepted(self, command: str) -> None:
        """``command``, a ``decide``, accepts the file."""
        done = self.run(f"{command} --config {self.config}")
        assert done.returncode == 0, done.stderr

    def refused(self, command: str, reason: str) -> None:
        """``command``, a ``decide``, refuses the file and names ``reason``."""
        done = self.run(f"{command} --config {self.config}")
        assert done.returncode == 5, done.stderr
        assert reason in done.stderr


@pytest.fixture
def shell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Shell:
    """A shell whose store holds one pending row."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    world = test_decide.World(tmp_path, capsys)
    world.stage()
    # The commands the help gives run unchanged, so the configuration is where they look.
    default = tmp_path / "xdg-config" / "autobook" / "config.toml"
    default.parent.mkdir(parents=True)
    default.symlink_to(world.config)  # its paths stay those of the file it names
    return Shell(tmp_path, world.config)


def _collapsed(text: str) -> str:
    return " ".join(text.split())


# --- what the help says -------------------------------------------------------------------


def test_review_file_help_says_how_to_create_the_file_private(shell: Shell) -> None:
    shown = shell.help("review-file")
    # The command is on a line of its own, so that it can be copied.
    assert COMMAND in [line.strip() for line in shown.splitlines()]
    text = _collapsed(shown)
    assert "must be private to you: mode 0600 and no access control list (ACL)" in text
    assert "FILE must be a new file, as a redirection keeps the mode of an existing one" in text
    assert "For a file that exists already, run `chmod 600 FILE`" in text
    assert "a directory of your own with mode 0700 on tmpfs, ext2/3/4, xfs or btrfs" in text
    assert "hand it back with `autobook decide --from FILE`" in text
    assert "keep it private: see its --help" in _collapsed(shell.help())


def _above_the_command(shell: Shell) -> str:
    """What ``review-file --help`` says before the line with the command."""
    above, found, _ = shell.help("review-file").partition(COMMAND)
    assert found
    return _collapsed(above)


def test_review_file_help_names_the_private_directory_before_the_command(shell: Shell) -> None:
    # The command can be copied on first sight, so what it rests on stands above it.
    above = _above_the_command(shell)
    assert "a directory of your own with mode 0700" in above


def test_review_file_help_qualifies_the_0600_before_the_command(shell: Shell) -> None:
    above = _above_the_command(shell)
    assert "default ACL of the directory overrides the umask" in above
    assert "This command makes it 0600, unless a default ACL" in above


def test_review_file_help_gives_no_command_against_the_file_system(shell: Shell) -> None:
    # No change to the file's mode or ACL clears that refusal.
    text = _collapsed(shell.help("review-file"))
    assert (
        "For its file system, or where these do not help, copy the file to another directory"
        " as described above, and delete the original." in text
    )


def test_decide_help_says_the_file_must_be_private(shell: Shell) -> None:
    text = _collapsed(shell.help("decide"))
    assert "--from FILE the saved review file; it must be private to you (mode 0600" in text


# --- what comes of doing it ---------------------------------------------------------------


def test_the_command_the_help_gives_makes_a_file_decide_takes(shell: Shell) -> None:
    shell.do(shell.line_with("umask 077"))
    assert shell.mode("FILE") == 0o600
    assert "MUSTERMARKT" in (shell.work / "FILE").read_text(encoding="utf-8")
    shell.accepted("autobook decide --from FILE")


def test_a_plain_redirection_is_still_refused_until_chmod_600(shell: Shell) -> None:
    shell.do("autobook review-file > review.txt")
    assert shell.mode("review.txt") == 0o644
    shell.refused("autobook decide --from review.txt", MODE)
    shell.do("chmod 600 review.txt")
    shell.accepted("autobook decide --from review.txt")


def test_a_file_that_exists_already_needs_the_chmod_the_help_gives(shell: Shell) -> None:
    shell.do("autobook review-file > FILE")
    shell.do(shell.line_with("umask 077"))
    assert shell.mode("FILE") == 0o644  # the redirection kept it
    shell.do(shell.command_after("For a file that exists already"))
    shell.accepted("autobook decide --from FILE")


@pytest.mark.parametrize(
    ("entries", "reasons"),
    [
        pytest.param(READABLE, [MODE], id="readable"),
        pytest.param(NAMED, [MODE, ACL], id="named", marks=needs_setfacl),
    ],
)
def test_the_advice_on_the_reason_decide_names_clears_the_refusal(
    shell: Shell, entries: list[tuple[int, int, int]], reasons: list[str]
) -> None:
    shell.inherit(entries)
    shell.do(shell.line_with("umask 077"))  # the default ACL overrides the umask
    check = shell.line_with("decide --check")
    for reason in reasons:
        shell.refused(check, reason)
        shell.do(shell.command_after(ADVICE[reason]))
    assert shell.mode("FILE") == 0o600
    shell.accepted(check)


@needs_setfacl
def test_the_command_against_an_acl_clears_the_mode_as_well(shell: Shell) -> None:
    shell.inherit(NAMED)
    shell.do(shell.line_with("umask 077"))
    assert shell.mode("FILE") == 0o644
    shell.do(shell.command_after(ADVICE[ACL]))
    shell.accepted("autobook decide --from FILE")


def test_a_copy_elsewhere_clears_what_the_commands_do_not(shell: Shell) -> None:
    # Here an ACL, where there is no `setfacl` to remove it.
    shell.inherit(NAMED)
    shell.do(shell.line_with("umask 077"))
    shell.do(shell.command_after(ADVICE[MODE]))
    shell.refused(shell.line_with("decide --check"), ACL)
    shell.do("mkdir -m 700 ../other && cp FILE ../other/FILE")
    shell.accepted("autobook decide --from ../other/FILE")
