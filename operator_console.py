"""Validate the input channel before enabling local interactive authentication."""

import os
import sys


def has_operator_console() -> bool:
    stream = sys.stdin
    if stream is None or not stream.isatty():
        return False
    if os.name != "nt":
        return True

    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    std_input_handle = wintypes.DWORD(-10).value
    kernel.GetStdHandle.argtypes = (wintypes.DWORD,)
    kernel.GetStdHandle.restype = wintypes.HANDLE
    for name in ("GetConsoleMode", "GetNumberOfConsoleInputEvents"):
        api = getattr(kernel, name)
        api.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        api.restype = wintypes.BOOL
    try:
        actual_input = msvcrt.get_osfhandle(stream.fileno())
    except (OSError, ValueError, AttributeError):
        return False
    result = wintypes.DWORD()
    # NUL is a character device but not a console input buffer. Also check
    # Python's stream in case it differs from the process standard handle.
    return all(
        kernel.GetConsoleMode(handle, ctypes.byref(result))
        and kernel.GetNumberOfConsoleInputEvents(handle, ctypes.byref(result))
        for handle in (kernel.GetStdHandle(std_input_handle), actual_input)
    )
