from __future__ import annotations

import ctypes
from ctypes import wintypes
import os


_GENERIC = 1
_LOCAL_MACHINE = 2
_NOT_FOUND = 1168


class _Credential(ctypes.Structure):
    _fields_ = [
        ("flags", wintypes.DWORD),
        ("type", wintypes.DWORD),
        ("target", wintypes.LPWSTR),
        ("comment", wintypes.LPWSTR),
        ("last_written", wintypes.FILETIME),
        ("size", wintypes.DWORD),
        ("blob", ctypes.POINTER(wintypes.BYTE)),
        ("persist", wintypes.DWORD),
        ("attribute_count", wintypes.DWORD),
        ("attributes", ctypes.c_void_p),
        ("target_alias", wintypes.LPWSTR),
        ("username", wintypes.LPWSTR),
    ]


class CredentialStore:
    """Store each API key as a generic credential for the current Windows user."""

    def __init__(self, prefix: str = "MovieSubtitleDownloader"):
        if os.name != "nt":
            raise OSError("Windows Credential Manager is unavailable")
        self.prefix = prefix
        self.api = ctypes.WinDLL("advapi32", use_last_error=True)
        pointer = ctypes.POINTER(_Credential)
        self.api.CredReadW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(pointer))
        self.api.CredReadW.restype = wintypes.BOOL
        self.api.CredWriteW.argtypes = (pointer, wintypes.DWORD)
        self.api.CredWriteW.restype = wintypes.BOOL
        self.api.CredDeleteW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD)
        self.api.CredDeleteW.restype = wintypes.BOOL
        self.api.CredFree.argtypes = (ctypes.c_void_p,)
        self.api.CredFree.restype = None

    def read(self, name: str) -> str | None:
        result = ctypes.POINTER(_Credential)()
        if not self.api.CredReadW(f"{self.prefix}/{name}", _GENERIC, 0, ctypes.byref(result)):
            error = ctypes.get_last_error()
            if error == _NOT_FOUND:
                return None
            raise ctypes.WinError(error)
        try:
            credential = result.contents
            return ctypes.string_at(credential.blob, credential.size).decode("utf-8")
        finally:
            self.api.CredFree(result)

    def save(self, name: str, key: str) -> None:
        target = f"{self.prefix}/{name}"
        if not key:
            if not self.api.CredDeleteW(target, _GENERIC, 0):
                error = ctypes.get_last_error()
                if error != _NOT_FOUND:
                    raise ctypes.WinError(error)
            return

        data = key.encode("utf-8")
        if len(data) > 2560:
            raise ValueError("API key is too large for Windows Credential Manager")
        buffer = (wintypes.BYTE * len(data)).from_buffer_copy(data)
        credential = _Credential(type=_GENERIC, target=target, size=len(data), blob=buffer,
                                 persist=_LOCAL_MACHINE, username=name)
        if not self.api.CredWriteW(ctypes.byref(credential), 0):
            raise ctypes.WinError(ctypes.get_last_error())
