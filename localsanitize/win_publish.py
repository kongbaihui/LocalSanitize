"""Keep the NT delete-on-close disposition until a verified copy has its final name."""

import ctypes
from ctypes import wintypes
import msvcrt
import os
import tempfile

from .engine import ReviewError


def publish_windows(data, targets, verify):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    set_info = kernel.SetFileInformationByHandle
    set_info.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    set_info.restype = wintypes.BOOL
    first = next(targets)
    with tempfile.NamedTemporaryFile(dir=first.parent, prefix=".localsanitize-", suffix=".tmp") as stage:
        stage.write(data)
        stage.flush()
        handle = msvcrt.get_osfhandle(stage.fileno())
        # A second handle must share delete access with the original.
        open_read = kernel.CreateFileW
        open_read.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                              wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
        open_read.restype = wintypes.HANDLE
        read_handle = open_read(stage.name, 0x80000000, 7, None, 3, 0, None)
        if read_handle == wintypes.HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        with os.fdopen(msvcrt.open_osfhandle(read_handle, os.O_RDONLY | os.O_BINARY), "rb") as copy:
            saved = copy.read()
        if data != saved:
            raise ReviewError("写出的数据与预期副本不一致。")
        verify(saved)

        target = first
        while True:
            path = str(target)
            length = len(path.encode("utf-16-le"))

            class RenameInfo(ctypes.Structure):
                _fields_ = [("replace", ctypes.c_ubyte), ("root", wintypes.HANDLE),
                            ("length", wintypes.DWORD), ("name", wintypes.WCHAR * (length // 2 + 1))]

            info = RenameInfo(False, None, length, path)
            if set_info(handle, 3, ctypes.byref(info), ctypes.sizeof(info)):  # FileRenameInfo
                break
            error = ctypes.get_last_error()
            if error not in (80, 183) and not (error == 5 and target.exists()):
                raise ctypes.WinError(error)
            target = next(targets)

        # FILE_DISPOSITION_ON_CLOSE without FILE_DISPOSITION_DELETE cancels
        # delete-on-close *after* a non-replacing rename. A killed process thus
        # leaves either a verified output or no file, on either side of rename.
        keep = wintypes.DWORD(8)
        if not set_info(handle, 21, ctypes.byref(keep), ctypes.sizeof(keep)):  # FileDispositionInfoEx
            raise ReviewError("此目标文件系统无法安全完成发布，请选择本机 NTFS 目录。")
    return target
