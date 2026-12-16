"""Small Win32 boundary for owner-and-SYSTEM recovery outputs.

Only new objects receive a descriptor. Never change an existing ACL. Compare
the owner and protected DACL the filesystem reports with the descriptor we
requested, before disclosing any restored bytes. Fail on unsupported volumes.
"""

import ctypes as c
import os
from contextlib import contextmanager
from ctypes import wintypes as w

_PTR = c.c_void_p
_OUT = c.POINTER(_PTR)
_SIZE = c.POINTER(w.DWORD)
_OWNER_AND_DACL = 0x1 | 0x4
_TOKEN_QUERY = 0x8
_TOKEN_USER = 1
_INSUFFICIENT_BUFFER = 122
_CREATE_NEW = 1
_READ_WRITE = 0x80000000 | 0x40000000
_SHARE_READ = 1
_NORMAL = 0x80


class _Attributes(c.Structure):
    _fields_ = [("length", w.DWORD), ("descriptor", _PTR), ("inherit", w.BOOL)]


def _function(dll, name, result, *parameters):
    func = getattr(dll, name)
    func.restype = result
    func.argtypes = parameters
    return func


_system = c.WinDLL("kernel32", use_last_error=True)
_access = c.WinDLL("advapi32", use_last_error=True)
_free = _function(_system, "LocalFree", _PTR, _PTR)
_close = _function(_system, "CloseHandle", w.BOOL, w.HANDLE)
_process = _function(_system, "GetCurrentProcess", w.HANDLE)
_open_token = _function(_access, "OpenProcessToken", w.BOOL, w.HANDLE, w.DWORD, _OUT)
_token_info = _function(
    _access, "GetTokenInformation", w.BOOL, w.HANDLE, w.DWORD, _PTR, w.DWORD, _SIZE
)
_sid_text = _function(_access, "ConvertSidToStringSidW", w.BOOL, _PTR, _OUT)
_descriptor = _function(
    _access,
    "ConvertStringSecurityDescriptorToSecurityDescriptorW",
    w.BOOL,
    w.LPCWSTR,
    w.DWORD,
    _OUT,
    _SIZE,
)
_describe = _function(
    _access,
    "ConvertSecurityDescriptorToStringSecurityDescriptorW",
    w.BOOL,
    _PTR,
    w.DWORD,
    w.DWORD,
    _OUT,
    _SIZE,
)
_get_security = _function(
    _access, "GetFileSecurityW", w.BOOL, w.LPCWSTR, w.DWORD, _PTR, w.DWORD, _SIZE
)
_create_dir = _function(_system, "CreateDirectoryW", w.BOOL, w.LPCWSTR, c.POINTER(_Attributes))
_create_file = _function(
    _system,
    "CreateFileW",
    w.HANDLE,
    w.LPCWSTR,
    w.DWORD,
    w.DWORD,
    c.POINTER(_Attributes),
    w.DWORD,
    w.DWORD,
    w.HANDLE,
)


def _check(ok):
    if not ok:
        raise c.WinError(c.get_last_error())


def _allocated_text(output):
    try:
        return c.wstring_at(output)
    finally:
        _free(output)


def _user():
    token = w.HANDLE()
    _check(_open_token(_process(), _TOKEN_QUERY, c.byref(token)))
    try:
        size = w.DWORD()
        if _token_info(token, _TOKEN_USER, None, 0, c.byref(size)) or (
            c.get_last_error() != _INSUFFICIENT_BUFFER or not size.value
        ):
            raise OSError("Cannot identify the Windows process token")
        data = c.create_string_buffer(size.value)
        _check(_token_info(token, _TOKEN_USER, data, len(data), c.byref(size)))
        # TOKEN_USER starts with SID_AND_ATTRIBUTES, whose first member is PSID.
        output = _PTR()
        _check(_sid_text(c.cast(data, _OUT)[0], c.byref(output)))
        return _allocated_text(output)
    finally:
        _close(token)


def _text(descriptor):
    output = _PTR()
    _check(_describe(descriptor, 1, _OWNER_AND_DACL, c.byref(output), None))
    return _allocated_text(output)


@contextmanager
def _attributes(folder):
    sid = _user()
    flags = "OICI" if folder else ""
    system = f"(A;{flags};FA;;;SY)"
    user = "" if sid == "S-1-5-18" else f"(A;{flags};FA;;;{sid})"
    descriptor = _PTR()
    _check(_descriptor(f"O:{sid}D:P{system}{user}", 1, c.byref(descriptor), None))
    try:
        yield _Attributes(c.sizeof(_Attributes), descriptor, False), _text(descriptor)
    finally:
        _free(descriptor)


def _verify(path, expected):
    # Only the short descriptor generated above can match. Oversized data fails closed.
    data = c.create_string_buffer(4096)
    size = w.DWORD()
    _check(_get_security(str(path), _OWNER_AND_DACL, data, len(data), c.byref(size)))
    if _text(data) != expected:
        raise PermissionError("Recovery output lacks the required owner and protected Windows ACL")


def directory(path):
    with _attributes(True) as (attrs, expected):
        _check(_create_dir(str(path), c.byref(attrs)))
        _verify(path, expected)


def check_directory(path):
    with _attributes(True) as (_, expected):
        _verify(path, expected)


def check_file(path):
    with _attributes(False) as (_, expected):
        _verify(path, expected)


def open_new(path):
    """Create an empty private file exclusively, then transfer its handle to Python."""
    import msvcrt

    with _attributes(False) as (attrs, _):
        handle = _create_file(
            str(path), _READ_WRITE, _SHARE_READ, c.byref(attrs), _CREATE_NEW, _NORMAL, None
        )
        _check(handle != w.HANDLE(-1).value)
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_BINARY | os.O_RDWR | os.O_NOINHERIT)
        except BaseException:
            _close(handle)
            raise
        return os.fdopen(fd, "w+b")
