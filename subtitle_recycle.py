from __future__ import annotations

import ctypes
import os
import stat
import uuid
from ctypes import wintypes
from pathlib import Path
from threading import Event
from typing import Callable

from subtitle_core import SUBTITLE_TYPES, is_link, walk_folders


_RECYCLE_ON_DELETE = 0x00080000  # FOFX_RECYCLEONDELETE
_QUIET = 0x0004 | 0x0400     # FOF_SILENT | FOF_NOERRORUI
_SINGLE_FILE = 0x1000 | 0x2000  # FOF_NORECURSION | FOF_NO_CONNECTED_ELEMENTS
_EARLY_FAILURE = 0x00100000  # FOFX_EARLYFAILURE
_GUID = ctypes.c_ubyte * 16
_CLSID_FILE_OPERATION = _GUID.from_buffer_copy(uuid.UUID("3ad05575-8857-4850-9277-11b85bdb8e09").bytes_le)
_IID_FILE_OPERATION = _GUID.from_buffer_copy(uuid.UUID("947aab5f-0a5c-4c13-b4d6-4bf7836fc9f8").bytes_le)
_IID_SHELL_ITEM = _GUID.from_buffer_copy(uuid.UUID("43826d1e-e718-42ee-bc55-a1e261c37bfe").bytes_le)


def _checked_hresult(code: int) -> None:
    if code < 0:
        raise OSError(f"خطای سطل بازیافت ویندوز (0x{code & 0xFFFFFFFF:08X})")


def _com_method(interface: ctypes.c_void_p, index: int, result_type, *arg_types):
    vtable = ctypes.cast(interface, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(result_type, ctypes.c_void_p, *arg_types)(vtable[index])


def send_to_recycle_bin(path: Path) -> None:
    if os.name != "nt":
        raise OSError("سطل بازیافت ویندوز در دسترس نیست")

    ole = ctypes.windll.ole32
    shell = ctypes.windll.shell32
    # File operations use a single-threaded COM apartment.
    _checked_hresult(ole.CoInitializeEx(None, 2))
    operation = ctypes.c_void_p()
    item = ctypes.c_void_p()
    try:
        _checked_hresult(ole.CoCreateInstance(ctypes.byref(_CLSID_FILE_OPERATION), None, 1,
                                              ctypes.byref(_IID_FILE_OPERATION), ctypes.byref(operation)))
        _checked_hresult(shell.SHCreateItemFromParsingName(ctypes.c_wchar_p(str(path)), None,
                                                           ctypes.byref(_IID_SHELL_ITEM), ctypes.byref(item)))
        set_flags = _com_method(operation, 5, ctypes.c_long, wintypes.DWORD)
        delete_item = _com_method(operation, 18, ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)
        perform = _com_method(operation, 21, ctypes.c_long)
        was_aborted = _com_method(operation, 22, ctypes.c_long, ctypes.POINTER(wintypes.BOOL))
        _checked_hresult(set_flags(operation, _RECYCLE_ON_DELETE | _QUIET | _SINGLE_FILE | _EARLY_FAILURE))
        _checked_hresult(delete_item(operation, item, None))
        result = perform(operation)
        aborted = wintypes.BOOL()
        _checked_hresult(was_aborted(operation, ctypes.byref(aborted)))
        _checked_hresult(result)
        if aborted.value or path.exists():
            raise OSError("ویندوز نتوانست فایل را به سطل بازیافت منتقل کند")
    finally:
        for interface in (item, operation):
            if interface:
                _com_method(interface, 2, wintypes.ULONG)(interface)
        ole.CoUninitialize()


def find_subtitles(root: Path, stop: Event, progress: Callable) -> dict[Path, os.stat_result]:
    if any(part.casefold() == "$recycle.bin" for part in root.parts):
        raise OSError("پوشهٔ سطل بازیافت را نمی‌توان برای حذف زیرنویس انتخاب کرد")
    found = {}
    for index, (folder, paths) in enumerate(walk_folders(root, stop, progress), 1):
        for path in paths:
            if stop.is_set():
                return found
            if path.suffix.lower() not in SUBTITLE_TYPES:
                continue
            try:
                info = path.lstat()
            except OSError as error:
                progress("log", f"خطای بررسی فایل   {path}   {error}")
                continue
            if stat.S_ISREG(info.st_mode) and not is_link(info):
                found[path] = info
        progress("discover_subtitles", index, len(found), str(folder))
    return found


def recycle_subtitles(root: Path, files: dict[Path, os.stat_result], stop: Event,
                      progress: Callable) -> tuple[set[Path], int]:
    recycled = set()
    failed = 0
    for index, (path, original) in enumerate(files.items(), 1):
        if stop.is_set():
            break
        progress("recycle", index, len(files), path.name)
        try:
            resolved = path.resolve(strict=True)
            if (resolved != path or not resolved.is_relative_to(root)
                    or path.suffix.lower() not in SUBTITLE_TYPES):
                raise OSError("مسیر فایل پس از تأیید تغییر کرده است")
            current = path.lstat()
            if (not stat.S_ISREG(current.st_mode) or is_link(current)
                    or not os.path.samestat(current, original)
                    or (current.st_mtime_ns, current.st_size) != (original.st_mtime_ns, original.st_size)):
                raise OSError("فایل پس از تأیید تغییر کرده است")
            send_to_recycle_bin(resolved)
        except (OSError, ValueError, RuntimeError, ctypes.ArgumentError) as error:
            failed += 1
            progress("log", f"انتقال انجام نشد   {path}   {error}")
        else:
            recycled.add(path)
    return recycled, failed
