"""Process-owned IOKit assertions for the lifetime of executing tasks."""

import ctypes as c
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from functools import cache

from app.utils import get_logger

logger = get_logger("任务电源管理")


@cache
def _frameworks():
    cf = c.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    io = c.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
    cf.CFStringCreateWithCString.argtypes = [c.c_void_p, c.c_char_p, c.c_uint32]
    cf.CFStringCreateWithCString.restype = c.c_void_p
    cf.CFRelease.argtypes = [c.c_void_p]
    cf.CFRelease.restype = None
    io.IOPMAssertionCreateWithName.argtypes = [
        c.c_void_p,
        c.c_uint32,
        c.c_void_p,
        c.POINTER(c.c_uint32),
    ]
    io.IOPMAssertionCreateWithName.restype = c.c_int32
    io.IOPMAssertionRelease.argtypes = [c.c_uint32]
    io.IOPMAssertionRelease.restype = c.c_int32
    return cf, io


def _acquire() -> int:
    cf, io = _frameworks()
    with ExitStack() as strings:

        def string(value: bytes):
            pointer = cf.CFStringCreateWithCString(None, value, 0x08000100)
            if not pointer:
                raise MemoryError("CFStringCreateWithCString")
            strings.callback(cf.CFRelease, pointer)
            return pointer

        assertion = c.c_uint32()
        result = io.IOPMAssertionCreateWithName(
            string(b"PreventUserIdleSystemSleep"),
            255,
            string(b"AUTO-MAS task"),
            c.byref(assertion),
        )
        if result:
            raise OSError(f"IOPMAssertionCreateWithName: {result:#x}")
        return assertion.value


@contextmanager
def prevent_idle_sleep() -> Iterator[None]:
    """Each executing task owns one assertion. macOS also releases it if the backend dies."""
    try:
        assertion = _acquire()
    except (OSError, MemoryError) as exc:
        logger.warning(f"无法申请任务防空闲睡眠：{exc}")
        yield
        return
    try:
        yield
    finally:
        result = _frameworks()[1].IOPMAssertionRelease(assertion)
        if result:
            logger.warning(f"释放任务防空闲睡眠失败：{result:#x}")
