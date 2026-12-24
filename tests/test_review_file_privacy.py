"""``decide`` believes a review file only if it is private to the user.

Proposal 0005 section 12, the two checks of the file handed back, and the threat model's
hand-back paragraph (chapter 14). Each refused file is one that would otherwise be
accepted: an approving review over a staged row, in the world of ``tests/test_decide.py``.
A refusal is exit 5, records nothing, never parses the file and quotes nothing of it.
Everything is invented.

The owner and the file-system type are injected, since a test can neither give a file
away nor mount. The names this adds are imported inside test bodies, never at module
level, so that a missing one fails a test and not the collection.
"""

from __future__ import annotations

import contextlib
import errno
import importlib
import os
import signal
import stat
import struct
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from tests import test_decide as base

ACCESS_ACL = "system.posix_acl_access"
USER_OBJ, USER, GROUP_OBJ, GROUP, MASK, OTHER = 0x01, 0x02, 0x04, 0x08, 0x10, 0x20
NO_ID = 0xFFFFFFFF

# File-system types, as /proc/self/mountinfo names them.
ACCEPTED_TYPES = ["tmpfs", "ext2", "ext3", "ext4", "xfs", "btrfs"]
REFUSED_TYPES = [
    "nfs4",
    "cifs",
    "overlay",
    "fuse.sshfs",
    "fuseblk",
    "zfs",
    "ramfs",
    "f2fs",
    "bcachefs",
    "ecryptfs",
]


descriptor_1_restored = base.descriptor_1_restored


@pytest.fixture
def world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> base.World:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    return base.World(tmp_path, capsys)


class Handed:
    """A review file that approves one staged row, saved as a driver hands it back."""

    def __init__(self, world: base.World) -> None:
        self.world = world
        self.proposal = world.stage(proposed_account=base.FOOD, name=base.NAME)
        text = world.review()
        self.text = base._edit(text, base._id(text, self.proposal), status="a")
        self.path = self.write(world.root / "inbox" / "saved.review")

    def write(self, path: Path, text: str | None = None) -> Path:
        path.parent.mkdir(exist_ok=True)
        path.write_text(self.text if text is None else text, encoding="utf-8")
        path.chmod(0o600)
        return path

    def decide(self, *options: str, config: Path | None = None) -> tuple[int, str]:
        cli = importlib.import_module("autobook.cli")
        config = self.world.config if config is None else config
        code = cli.main(["decide", "--from", str(self.path), "--config", str(config), *options])
        out, err = self.world.capsys.readouterr()
        assert out == ""
        return code, err

    def accepted(self) -> None:
        assert self.decide() == (0, "")
        assert self.world.row(self.proposal)["status"] == "approved"

    def refused(self, reason: str, *options: str) -> str:
        """``decide`` refuses the file: exit 5, staging unchanged, the file never parsed.
        Returns what it wrote to standard error.

        The parser is watched, not stopped: ``decide`` runs to its end whatever it does
        with the file, and what it did is then held against a refusal. Where it believes
        the file, the failure shows that it parsed it, recorded and exited 0.
        """
        before = self.world.digest()
        parser = importlib.import_module("autobook.pipeline.review_parser")
        real: Callable[[bytes], str] = parser.read_review_id
        parsed: list[int] = []

        def watched(data: bytes) -> str:
            parsed.append(len(data))
            return real(data)

        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(parser, "read_review_id", watched)
            code, err = self.decide(*options)
        done = {"exit": code, "staging unchanged": self.world.digest() == before}
        assert {**done, "times parsed": len(parsed)} == {
            "exit": 5,
            "staging unchanged": True,
            "times parsed": 0,
        }, err
        assert "the review file is refused: " in err
        assert reason in err
        assert "nothing was recorded" in err
        assert not [secret for secret in (base.MEMO, base.NAME) if secret in err], err
        return err


@pytest.fixture
def handed(world: base.World) -> Handed:
    return Handed(world)


def _handback() -> Any:
    return importlib.import_module("autobook.pipeline.handback")


def _inject(monkeypatch: pytest.MonkeyPatch, lookup: str, replacement: object) -> None:
    """Put ``replacement`` in place of the hand-back check's owner or type lookup.

    Where the check is not there (the plain read before it), there is no lookup to
    replace: ``decide`` then runs as it did, and the test fails on what ``decide`` does,
    not on the import. Once the module is there, a lookup missing from it fails loudly.
    """
    try:
        handback = _handback()
    except ModuleNotFoundError as exc:
        if exc.name != "autobook.pipeline.handback":
            raise
        return
    monkeypatch.setattr(handback, lookup, replacement)


def _acl(*entries: tuple[int, int, int]) -> bytes:
    """``system.posix_acl_access`` as the kernel takes it: ``(tag, permissions, ID)``."""
    return struct.pack("<I", 2) + b"".join(struct.pack("<HHI", *entry) for entry in entries)


def _named_acl(tag: int, permissions: int) -> bytes:
    """An ACL with one named user or group, disabled by a mask of 0, so the mode of the
    file stays 0600. The entry names the running user's own ID: the kernel takes only an
    ID mapped in the user namespace, and a sandbox may map no other. That it is the
    owner's changes nothing: any named entry is access the mode does not show."""
    named = (tag, permissions, os.getuid() if tag == USER else os.getgid())
    return _acl(
        *sorted(
            [
                (USER_OBJ, 6, NO_ID),
                named,
                (GROUP_OBJ, 0, NO_ID),
                (MASK, 0, NO_ID),
                (OTHER, 0, NO_ID),
            ]
        )
    )


@contextlib.contextmanager
def _returns_in_time() -> Iterator[None]:
    """Fail, rather than hang, if what runs inside blocks on a FIFO."""

    def late(*_: object) -> None:
        pytest.fail("blocked on a FIFO")

    previous = signal.signal(signal.SIGALRM, late)
    signal.setitimer(signal.ITIMER_REAL, 20)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


# --- accepted -----------------------------------------------------------------------------


def test_a_private_file_is_accepted_and_recorded(handed: Handed) -> None:
    assert stat.S_IMODE(handed.path.stat().st_mode) == 0o600
    handed.accepted()


def test_another_extended_attribute_is_allowed(handed: Handed) -> None:
    os.setxattr(handed.path, "user.autobook_test", b"label")
    handed.accepted()


def test_an_acl_of_the_three_base_entries_says_only_what_the_mode_says(
    handed: Handed, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The kernel keeps such an ACL as mode bits alone, so it is injected.
    real = os.getxattr
    base_only = _acl((USER_OBJ, 6, NO_ID), (GROUP_OBJ, 0, NO_ID), (OTHER, 0, NO_ID))

    def getxattr(target: Any, attribute: str) -> bytes:
        return base_only if attribute == ACCESS_ACL else real(target, attribute)

    monkeypatch.setattr(os, "getxattr", getxattr)
    handed.accepted()


@pytest.mark.parametrize("found", ACCEPTED_TYPES)
def test_the_listed_file_system_types_are_accepted(
    handed: Handed, monkeypatch: pytest.MonkeyPatch, found: str
) -> None:
    _inject(monkeypatch, "filesystem_type", lambda descriptor: found)
    handed.accepted()


def test_the_type_looked_up_is_that_of_the_open_files_file_system() -> None:
    descriptor = os.open("/proc/self/status", os.O_RDONLY)
    try:
        assert _handback().filesystem_type(descriptor) == "proc"
    finally:
        os.close(descriptor)


@pytest.mark.parametrize("closed", [1, 2], ids=["standard output", "standard error"])
def test_a_command_started_with_a_standard_descriptor_closed_reads_the_file(
    handed: Handed, closed: int
) -> None:
    saved = os.dup(closed)
    try:
        os.close(closed)  # `>&-` or `2>&-`
        handed.accepted()
    finally:
        os.dup2(saved, closed)
        os.close(saved)


# --- refused by the first check -----------------------------------------------------------


@pytest.mark.parametrize("options", [(), ("--check",)], ids=["decide", "decide --check"])
@pytest.mark.parametrize("mode", [0o640, 0o620, 0o604, 0o601], ids=oct)
def test_a_file_group_or_others_can_reach_is_refused(
    handed: Handed, mode: int, options: tuple[str, ...]
) -> None:
    handed.path.chmod(mode)
    handed.refused(f"mode {mode:04o}", *options)


def test_a_file_of_another_user_is_refused(
    handed: Handed, monkeypatch: pytest.MonkeyPatch
) -> None:
    _inject(monkeypatch, "owner_of", lambda info: os.getuid() + 1)
    handed.refused("owned by another user")


@pytest.mark.parametrize(
    ("tag", "permissions"),
    [(USER, 6), (USER, 0), (GROUP, 6)],
    ids=["named user, masked", "named user, no permission", "named group, masked"],
)
def test_a_file_with_an_acl_entry_is_refused_though_its_mode_is_0600(
    handed: Handed, tag: int, permissions: int
) -> None:
    os.setxattr(handed.path, ACCESS_ACL, _named_acl(tag, permissions))
    assert stat.S_IMODE(handed.path.stat().st_mode) == 0o600
    handed.refused("access control list")


def test_a_file_with_an_nfs4_acl_is_refused(
    handed: Handed, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "listxattr", lambda target: ["system.nfs4_acl"])
    handed.refused("access control list")


def test_an_acl_in_an_unknown_form_is_refused(
    handed: Handed, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "getxattr", lambda target, attribute: b"\x03\0\0\0")
    handed.refused("access control list")


def test_a_symbolic_link_to_a_private_file_is_refused(handed: Handed) -> None:
    target = handed.path.rename(handed.path.with_name("target"))
    handed.path.symlink_to(target)
    handed.refused("symbolic link")


def test_a_fifo_is_refused_without_blocking(handed: Handed) -> None:
    handed.path.unlink()
    os.mkfifo(handed.path, 0o600)
    done = threading.Event()

    def feed() -> None:
        """Hand the approving review through the FIFO to whatever opens it to read.

        A non-blocking writer: it opens only once there is a reader, so a ``decide``
        that opens the FIFO gets the review and runs to its end instead of hanging, and
        one that refuses it unopened leaves this to stop when ``decide`` has returned.
        """
        while not done.is_set():
            try:
                descriptor = os.open(handed.path, os.O_WRONLY | os.O_NONBLOCK)
            except OSError as exc:
                if exc.errno != errno.ENXIO:  # no reader yet
                    raise
                done.wait(0.01)
                continue
            try:
                os.write(descriptor, handed.text.encode("utf-8"))
            finally:
                os.close(descriptor)
            return

    writer = threading.Thread(target=feed, daemon=True)
    writer.start()
    try:
        with _returns_in_time():  # a last guard, should the feed itself fail
            handed.refused("not a regular file")
    finally:
        done.set()
        writer.join(5)


@pytest.mark.parametrize("path", ["inbox", "/dev/null"], ids=["directory", "device"])
def test_anything_but_a_regular_file_is_refused_unopened(
    handed: Handed, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    handed.path = handed.world.root / path  # an absolute path stands as it is
    real = os.open
    opened: list[Path] = []

    def opening(target: Any, flags: int, *rest: Any, **more: Any) -> int:
        opened.append(Path(os.fsdecode(target)))
        return real(target, flags, *rest, **more)

    monkeypatch.setattr(os, "open", opening)
    handed.refused("not a regular file")
    assert handed.path not in opened, "it was opened"


# What only the refusal for a file system without ACLs says.
NO_ACLS = "does not report ACLs"


def _assert_says_where_to_save(err: str) -> None:
    assert "refused: its file system is not " in err  # the reason starts with it
    assert not [accepted for accepted in ACCEPTED_TYPES if accepted not in err], err
    assert "save it on one of them" in err
    # Only an example, and only under the condition: it may be on a refused type too.
    assert "for example under $XDG_RUNTIME_DIR if that is on one of them" in err
    assert NO_ACLS not in err


def _refused_by_rules_accept(handed: Handed) -> str:
    """Hand the file to ``rules accept``, which must refuse it as a candidate file and
    record nothing; what it wrote to standard error."""
    cli = importlib.import_module("autobook.cli")
    root = handed.world.root
    rules = root / "rules.yaml"  # neither is made or read
    coa = root / "coa.json"
    before = handed.world.digest()
    argv = ["rules", "accept", "--from", str(handed.path), "--coa", str(coa)]

    code = cli.main([*argv, "--rules", str(rules)])

    out, err = handed.world.capsys.readouterr()
    assert (code, out, handed.world.digest()) == (5, "", before), err
    assert "the candidate file is refused: " in err
    assert "nothing was recorded" in err
    assert "review file" not in err
    assert not rules.exists()
    return err


@pytest.mark.parametrize("found", REFUSED_TYPES)
def test_a_file_on_another_file_system_type_is_refused_saying_where_to_save(
    handed: Handed, monkeypatch: pytest.MonkeyPatch, found: str
) -> None:
    _inject(monkeypatch, "filesystem_type", lambda descriptor: found)
    err = handed.refused("its file system is not")
    _assert_says_where_to_save(err)
    assert found not in err  # whoever mounted a FUSE file system chose its name


def test_rules_accept_says_where_to_save_on_another_file_system_type(
    handed: Handed, monkeypatch: pytest.MonkeyPatch
) -> None:
    _inject(monkeypatch, "filesystem_type", lambda descriptor: "zfs")
    err = _refused_by_rules_accept(handed)
    _assert_says_where_to_save(err)
    assert "zfs" not in err


def test_a_file_whose_file_system_type_cannot_be_looked_up_is_refused(
    handed: Handed, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing(descriptor: int) -> str:
        raise OSError(errno.ENOSYS, os.strerror(errno.ENOSYS))

    _inject(monkeypatch, "filesystem_type", failing)
    handed.refused("cannot be checked")


# The two calls that read the ACL.
ACL_READS = ["listxattr", "getxattr"]


def _fail_the_acl_read(monkeypatch: pytest.MonkeyPatch, call: str, number: int) -> None:
    """Make ``os.listxattr``, or the ``os.getxattr`` of the access ACL, fail."""
    real = getattr(os, call)

    def failing(target: Any, *attribute: str) -> Any:
        if call == "listxattr" or attribute == (ACCESS_ACL,):
            raise OSError(number, os.strerror(number))
        return real(target, *attribute)

    monkeypatch.setattr(os, call, failing)


def _assert_says_what_to_change(err: str) -> None:
    assert "refused: it cannot be checked: " in err  # the reason starts with it
    assert f"its file system {NO_ACLS}" in err
    assert "save it on one that does" in err
    assert not [found for found in ACCEPTED_TYPES if found not in err], err
    # Only an example, and only under the condition: it may not report ACLs either.
    assert "for example under $XDG_RUNTIME_DIR if that one does" in err


# ENOTSUP is EOPNOTSUPP on Linux.
@pytest.mark.parametrize("call", ACL_READS)
def test_a_file_on_a_file_system_without_acls_is_refused_saying_what_to_change(
    handed: Handed, monkeypatch: pytest.MonkeyPatch, call: str
) -> None:
    _fail_the_acl_read(monkeypatch, call, errno.EOPNOTSUPP)
    _assert_says_what_to_change(handed.refused("cannot be checked"))


def test_rules_accept_says_what_to_change_on_a_file_system_without_acls(
    handed: Handed, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fail_the_acl_read(monkeypatch, "getxattr", errno.EOPNOTSUPP)
    _assert_says_what_to_change(_refused_by_rules_accept(handed))


@pytest.mark.parametrize("call", ACL_READS)
def test_a_file_whose_acl_cannot_be_read_is_refused(
    handed: Handed, monkeypatch: pytest.MonkeyPatch, call: str
) -> None:
    _fail_the_acl_read(monkeypatch, call, errno.EIO)
    err = handed.refused(f"it cannot be checked: {os.strerror(errno.EIO)}; ")
    assert NO_ACLS not in err


def test_the_advice_about_acls_is_for_the_acl_read_only(
    handed: Handed, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing(descriptor: int) -> str:
        raise OSError(errno.EOPNOTSUPP, os.strerror(errno.EOPNOTSUPP))

    _inject(monkeypatch, "filesystem_type", failing)
    err = handed.refused(f"it cannot be checked: {os.strerror(errno.EOPNOTSUPP)}; ")
    assert NO_ACLS not in err


# Every `lstat` error but ENOENT, ENOTDIR and ENAMETOOLONG is a refusal. Those three are a
# usage error (exit 2, below).
@pytest.mark.parametrize(
    "number", [errno.EACCES, errno.EIO, errno.ELOOP], ids=errno.errorcode.get
)
def test_a_file_lstat_cannot_inspect_is_refused(
    handed: Handed, monkeypatch: pytest.MonkeyPatch, number: int
) -> None:
    real = os.lstat

    def failing(target: Any, *rest: Any, **more: Any) -> os.stat_result:
        if Path(os.fsdecode(target)) == handed.path:
            raise OSError(number, os.strerror(number))
        return real(target, *rest, **more)

    monkeypatch.setattr(os, "lstat", failing)
    handed.refused("cannot be checked")


def test_a_file_that_cannot_be_opened_is_refused(
    handed: Handed, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = os.open

    def denied(target: Any, flags: int, *rest: Any, **more: Any) -> int:
        if Path(os.fsdecode(target)) == handed.path:
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES))
        return real(target, flags, *rest, **more)

    monkeypatch.setattr(os, "open", denied)
    handed.refused("cannot be opened")


@pytest.mark.parametrize("put", ["symbolic link", "not a regular file"])
def test_what_replaces_the_file_between_the_lstat_and_the_open_is_refused(
    handed: Handed, put: str
) -> None:
    handback = _handback()
    regular = handed.path.lstat()
    if put == "symbolic link":
        target = handed.path.rename(handed.path.with_name("target"))
        handed.path.symlink_to(target)
    else:
        handed.path.unlink()
        os.mkfifo(handed.path, 0o600)
    with _returns_in_time(), pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "lstat", lambda path: regular)  # what was there before
        with pytest.raises(handback.RefusedError, match=put):
            handback.check(handed.path)


@pytest.mark.parametrize("config", ["ledger and store absent", "no configuration"])
def test_a_refused_file_opens_no_store_and_reads_no_ledger(
    handed: Handed, monkeypatch: pytest.MonkeyPatch, config: str
) -> None:
    root = handed.world.root
    absent = root / "absent.toml"
    if config == "ledger and store absent":
        text = handed.world.config.read_text(encoding="utf-8")
        absent.write_text(text.replace("ledger.beancount", "no-ledger.beancount"), "utf-8")
    monkeypatch.setenv("XDG_DATA_HOME", str(root / "no-store"))
    handed.path.chmod(0o640)

    code, err = handed.decide(config=absent)

    assert code == 5, err
    assert "the review file is refused: " in err
    assert "mode 0640" in err
    assert not (root / "no-store").exists()


# --- refused by the second check ----------------------------------------------------------


def _rewritten(handed: Handed) -> None:
    with handed.path.open("a", encoding="utf-8") as file:
        file.write("# one more line\n")


def _moved_in_time(handed: Handed) -> None:
    info = handed.path.stat()
    os.utime(handed.path, ns=(info.st_atime_ns, info.st_mtime_ns - 1_000_000_000))


def _rewritten_in_place(handed: Handed) -> None:
    """The same length, and the modification time put back: the change time tells."""
    info = handed.path.stat()
    time.sleep(0.05)  # past the file system's timestamp granularity
    handed.path.write_text(handed.text.swapcase(), encoding="utf-8")
    os.utime(handed.path, ns=(info.st_atime_ns, info.st_mtime_ns))


def _opened_up(handed: Handed) -> None:
    handed.path.chmod(0o640)


def _given_an_acl(handed: Handed) -> None:
    time.sleep(0.05)
    os.setxattr(handed.path, ACCESS_ACL, _named_acl(USER, 6))


def _renamed_over(handed: Handed) -> None:
    handed.write(handed.path.with_name("other")).rename(handed.path)


def _directory_swapped(handed: Handed) -> None:
    """Another file at the path, and the one opened not touched at all."""
    handed.path.parent.rename(handed.world.root / "old")
    handed.write(handed.path)


def _linked_to_itself(handed: Handed) -> None:
    """The path now a link to the very file opened: the lookup follows no link."""
    handed.path.parent.rename(handed.world.root / "old")
    handed.path.parent.mkdir()
    handed.path.symlink_to(handed.world.root / "old" / handed.path.name)


def _removed(handed: Handed) -> None:
    handed.path.unlink()


def _directory_now_a_file(handed: Handed) -> None:
    """The path now runs through a regular file: its `lstat` fails with ENOTDIR."""
    handed.path.parent.rename(handed.world.root / "old")
    handed.path.parent.write_bytes(b"")


CHANGES: dict[Callable[[Handed], None], str] = {
    _rewritten: "changed after",
    _moved_in_time: "changed after",
    _rewritten_in_place: "changed after",
    _opened_up: "changed after",
    _given_an_acl: "changed after",
    _renamed_over: "after it was checked",  # its change time and its inode both tell
    _directory_swapped: "replaced after",
    _linked_to_itself: "replaced after",
    _removed: "cannot be checked again",
    _directory_now_a_file: "cannot be checked again",
}


def test_the_two_steps_read_an_unchanged_file(handed: Handed) -> None:
    handback = _handback()
    content = handed.path.read_bytes()
    with handback.check(handed.path) as checked:
        assert handback.read(checked, len(content) + 1) == content
    with handback.check(handed.path) as checked:
        assert handback.read(checked, 7) == content[:7]
    with pytest.raises(OSError, match="Bad file descriptor"):
        os.fstat(checked.descriptor)  # closed with the block


@pytest.mark.parametrize("change", CHANGES, ids=lambda change: change.__name__[1:])
def test_a_file_changed_or_replaced_between_the_steps_is_refused(
    handed: Handed, change: Callable[[Handed], None]
) -> None:
    handback = _handback()
    with handback.check(handed.path) as checked:
        change(handed)
        with pytest.raises(handback.RefusedError, match=CHANGES[change]):
            handback.read(checked, 1 << 20)


def test_a_file_whose_owner_changed_between_the_steps_is_refused(
    handed: Handed, monkeypatch: pytest.MonkeyPatch
) -> None:
    handback = _handback()
    with handback.check(handed.path) as checked:
        monkeypatch.setattr(handback, "owner_of", lambda info: os.getuid() + 1)
        with pytest.raises(handback.RefusedError, match="changed after"):
            handback.read(checked, 1 << 20)


def test_decide_refuses_a_file_replaced_while_it_loads_the_ledger(
    handed: Handed, monkeypatch: pytest.MonkeyPatch
) -> None:
    reader = importlib.import_module("autobook.book.reader")
    real = reader.read

    def load(*args: Any, **kwargs: Any) -> Any:
        _renamed_over(handed)  # between the check and the read
        return real(*args, **kwargs)

    monkeypatch.setattr(reader, "read", load)
    before = handed.world.digest()

    code, err = handed.decide()

    assert (code, handed.world.digest()) == (5, before), err
    assert "the review file is refused: " in err
    assert "nothing was recorded" in err


# --- nothing handed back ------------------------------------------------------------------


def _missing(handed: Handed) -> Path:
    return handed.path.with_name("missing")


def _under_a_file(handed: Handed) -> Path:
    """Through the saved review file itself, which is a regular file: ENOTDIR."""
    return handed.path / "x"


def _name_too_long(handed: Handed) -> Path:
    longest = os.pathconf(handed.path.parent, "PC_NAME_MAX")
    return handed.path.with_name("x" * (longest + 1))


# The `lstat` errors that count as no file handed back.
NOTHING_THERE: dict[Callable[[Handed], Path], int] = {
    _missing: errno.ENOENT,
    _under_a_file: errno.ENOTDIR,
    _name_too_long: errno.ENAMETOOLONG,
}


def _nothing_at(handed: Handed, make: Callable[[Handed], Path]) -> str:
    """Point ``handed`` at such a path, a real one; the system's words for its error."""
    handed.path = make(handed)
    words = os.strerror(NOTHING_THERE[make])
    with pytest.raises(OSError, match=words) as found:
        os.lstat(handed.path)
    assert found.value.errno == NOTHING_THERE[make]
    return words


@pytest.mark.parametrize("options", [(), ("--check",)], ids=["decide", "decide --check"])
@pytest.mark.parametrize("make", NOTHING_THERE, ids=lambda make: make.__name__[1:])
def test_a_path_with_no_file_to_hand_back_is_a_usage_error_of_decide(
    handed: Handed, make: Callable[[Handed], Path], options: tuple[str, ...]
) -> None:
    words = _nothing_at(handed, make)
    before = handed.world.digest()

    code, err = handed.decide(*options)

    assert (code, handed.world.digest()) == (2, before), err
    assert err == f"error: cannot read the review file: {words}\n"


@pytest.mark.parametrize("make", NOTHING_THERE, ids=lambda make: make.__name__[1:])
def test_a_path_with_no_file_to_hand_back_is_a_usage_error_of_rules_accept(
    handed: Handed, make: Callable[[Handed], Path]
) -> None:
    words = _nothing_at(handed, make)
    cli = importlib.import_module("autobook.cli")
    root = handed.world.root
    rules = root / "rules.yaml"  # neither is made or read
    coa = root / "coa.json"
    before = handed.world.digest()
    argv = ["rules", "accept", "--from", str(handed.path), "--coa", str(coa)]

    code = cli.main([*argv, "--rules", str(rules)])

    out, err = handed.world.capsys.readouterr()
    assert (code, out, handed.world.digest()) == (2, "", before), err
    assert err == f"error: cannot read the candidate file: {words}\n"
    assert not rules.exists()


def test_a_close_that_fails_after_the_read_is_no_usage_error_of_rules_accept(
    handed: Handed,
) -> None:
    cli = importlib.import_module("autobook.cli")
    real = os.close

    def close(descriptor: int) -> None:
        real(descriptor)
        raise OSError(errno.EIO, os.strerror(errno.EIO))

    argv = ["rules", "accept", "--from", str(handed.path), "--coa", str(handed.path)]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "close", close)
        # The file was there and was read: the error is not reported as a missing file.
        with pytest.raises(OSError, match=os.strerror(errno.EIO)):
            cli.main(argv)

    assert handed.world.capsys.readouterr() == ("", "")
