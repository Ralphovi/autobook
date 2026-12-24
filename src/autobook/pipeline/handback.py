"""The check of the review file handed back (proposal 0005 section 12), and of the rule
candidate file, which ``rules accept`` takes back the same way.

Saving the review file is the approval, so ``decide`` believes only bytes that were, from
the first check to the end of the read, in a regular file owned by the user running
Autobook, with no group, other or ACL access, on a local file system whose permissions the
mode and the ACL describe. Two steps:

- :func:`check`, the command's first step: ``lstat`` the path, open it once and check
  the open descriptor;
- :func:`read`, where the file is parsed: read it through that same descriptor, then
  confirm that it is still the file that was checked.

A file whose check cannot be made is refused, never parsed unchecked. Linux only, and the
standard library only.
"""

from __future__ import annotations

import errno
import fcntl
import os
import stat
import struct
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Final

__all__ = ["HandedBack", "NothingHandedBackError", "RefusedError", "check", "read"]

# The accepted file systems, as the kernel names them; tmpfs is what $XDG_RUNTIME_DIR is.
# Any other, a network, FUSE or overlay mount included, is refused.
_ACCEPTED_TYPES: Final = frozenset({"tmpfs", "ext2", "ext3", "ext4", "xfs", "btrfs"})

_STDERR: Final = 2  # the highest standard descriptor

# With one of these, the first `lstat` counts as nothing handed back.
_NOTHING_THERE: Final = frozenset({errno.ENOENT, errno.ENOTDIR, errno.ENAMETOOLONG})

_ACCESS_ACL: Final = "system.posix_acl_access"
_NFS4_ACL: Final = "system.nfs4_acl"

# The access ACL as the extended attribute holds it (linux/posix_acl_xattr.h): a version,
# then entries of tag, permissions and ID. The owner's, the group's and others' entries
# say what the mode says; every other one grants, or could grant, access beyond it.
_ACL_HEADER: Final = struct.pack("<I", 2)
_ACL_ENTRY: Final = struct.Struct("<HHI")
_BASE_TAGS: Final = frozenset({0x01, 0x04, 0x20})  # ACL_USER_OBJ, _GROUP_OBJ, _OTHER


class RefusedError(Exception):
    """The file is not one Autobook believes; the text names why, never its content."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(f"the review file is refused: {reason}; nothing was recorded")


class NothingHandedBackError(OSError):
    """The first ``lstat`` of :func:`check` found no file. Nothing else raises it, so a
    caller cannot take a later error for this one."""


@dataclass(frozen=True)
class HandedBack:
    """A review file that passed :func:`check`: open until the ``with`` block ends."""

    path: Path
    descriptor: int
    checked: os.stat_result  # of the descriptor, at the first check

    def __enter__(self) -> HandedBack:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        os.close(self.descriptor)


def owner_of(info: os.stat_result) -> int:
    """The user who owns the file; a function so that a test can name another one."""
    return info.st_uid


def filesystem_type(descriptor: int) -> str:
    """The type of the file system the open file is on, found through the descriptor: the
    ID of its mount (``/proc/self/fdinfo``), then that mount's line in
    ``/proc/self/mountinfo``.

    Python has no ``os.fstatfs``, and calling the C library's means importing
    ``ctypes``, which leaves a library open at a standard descriptor that is closed. The
    device number would not do instead: btrfs gives a file another than its mount's.
    """
    info = Path(f"/proc/self/fdinfo/{descriptor}").read_bytes()
    mounts = [line.split()[1] for line in info.splitlines() if line.startswith(b"mnt_id:")]
    for line in Path("/proc/self/mountinfo").read_bytes().splitlines():
        # `ID parent major:minor root point options [tags] - type source options`, with
        # the spaces inside a field escaped.
        if line.split(b" ", 1)[0] in mounts:
            return os.fsdecode(line.partition(b" - ")[2].split(b" ", 1)[0])
    raise OSError(errno.ENOENT, "its mount is not listed")


def check(path: Path) -> HandedBack:
    """Open ``path`` if it is a private regular file of the user's; the first step.

    Raises :class:`RefusedError` for any other file and for one that cannot be checked,
    and :class:`NothingHandedBackError` only where the first ``lstat`` fails with
    ``ENOENT``, ``ENOTDIR`` or ``ENAMETOOLONG``.
    """
    try:
        found = os.lstat(path)
    except OSError as exc:
        if exc.errno in _NOTHING_THERE:
            raise NothingHandedBackError(exc.errno, exc.strerror) from None
        # A file may be there, but it cannot be told what it is.
        raise RefusedError(f"it cannot be checked: {_why(exc)}") from None
    # Before the open, so that a device is never opened.
    _require_regular(found)
    try:
        descriptor = _open(path)
    except OSError as exc:
        if exc.errno == errno.ELOOP:  # a link put there since the `lstat`
            raise RefusedError("it is a symbolic link") from None
        raise RefusedError(f"it cannot be opened: {_why(exc)}") from None
    try:
        return HandedBack(path, descriptor, _checked(descriptor))
    except BaseException as exc:
        os.close(descriptor)
        if isinstance(exc, OSError):
            raise RefusedError(f"it cannot be checked: {_why(exc)}") from None
        raise


def read(handed: HandedBack, limit: int) -> bytes:
    """The content of the checked file, at most ``limit`` bytes of it; the second step.

    It is read through the descriptor :func:`check` opened, never by the path again.
    Raises :class:`RefusedError` if the file changed since that check, if the path no
    longer names it, or if that cannot be told.
    """
    try:
        data = _read_up_to(handed.descriptor, limit)
        now = os.fstat(handed.descriptor)
        named = os.lstat(handed.path)
    except OSError as exc:
        raise RefusedError(f"it cannot be checked again: {_why(exc)}") from None
    # The owner was the user at the first check, or there would be no `handed`.
    if owner_of(now) != os.getuid() or _state(now) != _state(handed.checked):
        raise RefusedError("it changed after it was checked")
    if (named.st_dev, named.st_ino) != (now.st_dev, now.st_ino):
        raise RefusedError("it was replaced after it was checked")
    return data


def _require_regular(info: os.stat_result) -> None:
    if stat.S_ISLNK(info.st_mode):
        raise RefusedError("it is a symbolic link")
    if not stat.S_ISREG(info.st_mode):
        raise RefusedError("it is not a regular file")


def _open(path: Path) -> int:
    # O_NONBLOCK: a FIFO put there since the `lstat` cannot block.
    lowest = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    if lowest > _STDERR:
        return lowest
    # A command started with a standard descriptor closed gets that number here, and
    # `decide` points descriptor 1 elsewhere afterwards: keep the file above them.
    try:
        return fcntl.fcntl(lowest, fcntl.F_DUPFD_CLOEXEC, 3)
    finally:
        os.close(lowest)


def _checked(descriptor: int) -> os.stat_result:
    info = os.fstat(descriptor)
    _require_regular(info)
    if owner_of(info) != os.getuid():
        raise RefusedError("it is owned by another user")
    mode = stat.S_IMODE(info.st_mode)
    if mode & 0o077:
        raise RefusedError(f"group or others have access to it (mode {mode:04o}, not 0600)")
    try:
        has_acl = _has_acl(descriptor)
    except OSError as exc:
        if exc.errno != errno.EOPNOTSUPP:
            raise
        # Every file there ends here, so say what to change. The type is not checked yet,
        # and $XDG_RUNTIME_DIR may report no ACLs either: a tmpfs can be built without.
        raise RefusedError(
            "it cannot be checked: its file system does not report ACLs; save it on one "
            "that does and is tmpfs, ext2, ext3, ext4, xfs or btrfs, for example under "
            "$XDG_RUNTIME_DIR if that one does"
        ) from None
    if has_acl:
        raise RefusedError("it has an access control list (ACL)")
    if filesystem_type(descriptor) not in _ACCEPTED_TYPES:
        # Without the type that was found: whoever mounted a FUSE file system chose its name.
        raise RefusedError(
            "its file system is not tmpfs, ext2, ext3, ext4, xfs or btrfs; save it on one "
            "of them, for example under $XDG_RUNTIME_DIR if that is on one of them"
        )
    return info


def _has_acl(descriptor: int) -> bool:
    """Whether the file has an ACL entry beyond the mode bits, one the mask disables
    included. Other extended attributes, such as a security label, do not count."""
    if _NFS4_ACL in os.listxattr(descriptor):
        return True
    try:
        value = os.getxattr(descriptor, _ACCESS_ACL)
    except OSError as exc:
        if exc.errno == errno.ENODATA:  # no such attribute
            return False
        raise
    header, entries = value[: len(_ACL_HEADER)], value[len(_ACL_HEADER) :]
    if header != _ACL_HEADER or len(entries) % _ACL_ENTRY.size:
        return True  # not the form known here, so not shown to grant nothing
    return any(tag not in _BASE_TAGS for tag, _, _ in _ACL_ENTRY.iter_unpack(entries))


def _read_up_to(descriptor: int, limit: int) -> bytes:
    data = bytearray()
    while len(data) < limit:
        chunk = os.read(descriptor, min(limit - len(data), 1 << 16))
        if not chunk:
            break
        data += chunk
    return bytes(data)


def _state(info: os.stat_result) -> tuple[int, int, int, int]:
    """What, with the owner, must be the same before and after the read."""
    return (info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _why(exc: OSError) -> str:
    return exc.strerror or "an I/O error"
