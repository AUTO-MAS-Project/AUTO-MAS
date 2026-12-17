"""市场制品规则使用的可辨识二进制和加壳特征。"""

from __future__ import annotations

import ast
import re
from pathlib import PurePosixPath
from typing import IO

_COMPILED_SUFFIXES = {
    ".exe",
    ".dll",
    ".pyd",
    ".so",
    ".dylib",
    ".node",
    ".ocx",
    ".sys",
    ".scr",
    ".pyc",
    ".pyo",
}
_SHARED_OBJECT = re.compile(r"\.so(?:\.\d+)+$")
_MACH_O = {
    b"\xfe\xed\xfa\xce",
    b"\xce\xfa\xed\xfe",
    b"\xfe\xed\xfa\xcf",
    b"\xcf\xfa\xed\xfe",
}
_PYARMOR_CALL = re.compile(
    rb"(?m)^__pyarmor__\(\s*__name__\s*,\s*__file__\s*,\s*b['\"]PY"
)
_JS_PACKER = re.compile(
    rb"(?>(?:[\s;]+|//[^\n]*\n|/\*[\s\S]*?\*/)*)"
    rb"eval\s*\(\s*function\s*\(\s*p\s*,\s*a\s*,\s*c\s*,\s*k\s*,"
    rb"\s*e\s*,\s*[dr]\s*\)\s*\{\s*e\s*=\s*function\s*\("
)


def binary_artifact_kind(path: str, stream: IO[bytes]) -> str | None:
    """识别原生格式和仅含编译产物的模块，普通资源只读取文件头。"""
    name = PurePosixPath(path).name.casefold()
    if PurePosixPath(name).suffix in _COMPILED_SUFFIXES or _SHARED_OBJECT.search(name):
        return "原生二进制或编译产物"
    header = stream.read(64)
    if (
        len(header) >= 16
        and header.startswith(b"\x7fELF")
        and header[4] in (1, 2)
        and header[5] in (1, 2)
        and header[6] == 1
    ):
        return "ELF 二进制"
    if len(header) == 64 and header.startswith(b"MZ"):
        pe_offset = int.from_bytes(header[60:64], "little")
        if 64 <= pe_offset <= 65536:
            stream.seek(pe_offset)
            if stream.read(4) == b"PE\0\0":
                return "Windows PE 二进制"
    if len(header) >= 32 and header[:4] in _MACH_O:
        return "Mach-O 二进制"
    if (
        header.startswith((b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"))
        and len(header) >= 28
    ):
        # Java class 同样使用 CAFEBABE，进一步核对通用 Mach-O 的架构表。
        count = int.from_bytes(header[4:8], "big")
        cpu = int.from_bytes(header[8:12], "big")
        if 1 <= count <= 32 and cpu in {7, 12, 18, 0x01000007, 0x0100000C, 0x0200000C}:
            return "Mach-O 通用二进制"
    return None


def packed_source_kind(path: str, content: bytes) -> str | None:
    """只识别具体包装器特征，压缩、变量改名和源码体积不作为证据。"""
    suffix = PurePosixPath(path).suffix.casefold()
    if suffix == ".py" and _PYARMOR_CALL.search(content):
        try:
            tree = ast.parse(content)
        except SyntaxError:
            return None  # 常规 Python 源码检查报告不可解析文件。
        for stmt in tree.body:
            match stmt:
                case ast.Expr(
                    value=ast.Call(
                        func=ast.Name(id="__pyarmor__"),
                        args=[
                            ast.Name(id="__name__"),
                            ast.Name(id="__file__"),
                            ast.Constant(value=bytes() as payload),
                        ],
                    )
                ) if payload.startswith(b"PY"):
                    return "PyArmor 加密入口"
    if suffix in {".js", ".mjs", ".cjs"}:
        # 只识别文件入口处的 Packer 包装器，文档字符串及普通压缩代码不触发。
        if _JS_PACKER.match(content.removeprefix(b"\xef\xbb\xbf")[:4096]):
            return "JavaScript Packer 加壳入口"
    return None
