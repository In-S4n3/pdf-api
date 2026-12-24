"""Run LibreOffice with only its own installation and the request's folder in reach.

Run as: python -I _office_sandbox.py <request folder> <command> [args...]

Landlock limits the files and seccomp the sockets; both stay on for the command and everything
it starts, and neither needs a privilege. If the kernel lacks one of them, or a file outside
can still be read, the command does not run and the exit code is EX_UNAVAILABLE.
"""

import ctypes
import os
import platform
import shutil
import struct
import sys

# include/uapi/linux/landlock.h
_EXECUTE, _WRITE, _READ, _LIST, _UNLINK, _SOCKET = 1, 2, 4, 8, 1 << 5, 1 << 9
_TRUNCATE = 1 << 14  # from ABI 3
_ABI_1 = (1 << 13) - 1
_NOT_FOR_FILES = _ABI_1 & ~(_EXECUTE | _WRITE | _READ)
_CREATE_RULESET, _ADD_RULE, _RESTRICT_SELF = 444, 445, 446

_READABLE = (
    "/usr/bin",
    "/usr/lib",
    "/usr/lib64",
    "/usr/share",
    "/etc/fonts",
    "/etc/ghostscript",
    "/etc/ld.so.cache",
    "/etc/libreoffice",
    "/etc/papersize",
    "/var/cache/fontconfig",
    "/var/lib/ghostscript",
    "/var/lib/libreoffice",
    "/dev/urandom",
    "/sys/devices/system/cpu/online",  # how many threads to start
)
# machine: (AUDIT_ARCH, socket, seccomp)
_SYSCALLS = {"x86_64": (0xC000003E, 41, 317), "aarch64": (0xC00000B7, 198, 277)}
_IO_URING_SETUP = 425  # it opens sockets without the socket call
_X32 = 0x40000000  # x86_64's second table of syscall numbers
PASSED_ON = ("PATH", "LANG", "LC_ALL", "TMPDIR")  # pdf_tools._spawn uses it too

_libc = ctypes.CDLL(None, use_errno=True)


def _call(function, *args) -> int:
    result = function(*args)
    if result < 0:
        raise OSError(ctypes.get_errno(), f"{function.__name__}{args[:1]} failed")
    return result


def _limit_files(folder: str) -> None:
    abi = _call(_libc.syscall, _CREATE_RULESET, None, 0, 1)
    handled = _ABI_1 | (_TRUNCATE if abi >= 3 else 0)
    ruleset = _call(_libc.syscall, _CREATE_RULESET, struct.pack("Q", handled), 8, 0)

    def allow(path: str, access: int) -> None:
        try:
            fd = os.open(path, os.O_PATH)
        except FileNotFoundError:
            return
        if not os.path.isdir(path):
            access &= ~_NOT_FOR_FILES
        rule = struct.pack("=Qi", access & handled, fd)
        _call(_libc.syscall, _ADD_RULE, ruleset, 1, rule, 0)
        os.close(fd)

    for path in _READABLE:
        allow(path, _EXECUTE | _READ | _LIST)
    allow("/dev/null", _READ | _WRITE | _TRUNCATE)
    allow("/tmp", _SOCKET | _UNLINK)  # LibreOffice's own socket: it has no setting for the place
    allow(folder, handled)
    _call(_libc.prctl, 38, 1, 0, 0, 0)  # PR_SET_NO_NEW_PRIVS, which both limits ask for
    _call(_libc.syscall, _RESTRICT_SELF, ruleset, 0)


def _limit_sockets() -> None:
    arch, socket_call, seccomp_call = _SYSCALLS[platform.machine()]
    load, equal, at_least, answer = 0x20, 0x15, 0x35, 0x06  # BPF_LD/JMP/RET codes
    program = [
        # (code, value, skip if true, skip if false)
        (load, 4, 0, 0),  # seccomp_data.arch
        (equal, arch, 0, 6),
        (load, 0, 0, 0),  # seccomp_data.nr
        (at_least, _X32, 4, 0),
        (equal, _IO_URING_SETUP, 3, 0),
        (equal, socket_call, 0, 3),
        (load, 16, 0, 0),  # its first argument, the family
        (equal, 1, 1, 0),  # AF_UNIX
        (answer, 0x00050000 | 13, 0, 0),  # SECCOMP_RET_ERRNO, EACCES
        (answer, 0x7FFF0000, 0, 0),  # SECCOMP_RET_ALLOW
    ]
    code = ctypes.create_string_buffer(
        b"".join(struct.pack("HBBI", op, yes, no, value) for op, value, yes, no in program)
    )
    filters = struct.pack("H6xQ", len(program), ctypes.addressof(code))
    _call(_libc.syscall, seccomp_call, 1, 0, filters)  # SECCOMP_SET_MODE_FILTER


def _check_limits() -> None:
    """What the kernel accepted must also hold: this file is outside, and so is the network."""
    try:
        os.close(os.open(__file__, os.O_RDONLY))
    except PermissionError:
        if _libc.socket(2, 1, 0) < 0:
            return
    raise OSError("the limits are not in force")


def main() -> None:
    folder, command = sys.argv[1], sys.argv[2:]
    program = shutil.which(command[0])
    try:
        if program is None:
            raise FileNotFoundError(command[0])
        _limit_files(folder)
        _limit_sockets()
        _check_limits()
    except (AttributeError, KeyError, OSError) as exc:  # not Linux, unknown machine, refused
        print(f"office sandbox unavailable: {exc!r}", file=sys.stderr)
        sys.exit(os.EX_UNAVAILABLE)
    kept = {name: os.environ[name] for name in PASSED_ON if name in os.environ}
    os.execve(program, command, {**kept, "HOME": folder})


if __name__ == "__main__":
    main()
