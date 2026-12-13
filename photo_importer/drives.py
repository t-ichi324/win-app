"""接続されているドライブの確認(Windows)。"""

from __future__ import annotations

import ctypes
import os
import sys
from dataclasses import dataclass

_REMOVABLE, _FIXED = 2, 3  # GetDriveTypeWの値。USB接続のHDDやSSDは固定扱いになる


@dataclass(frozen=True)
class Drive:
    root: str  # 例: "E:\\"
    has_dcim: bool
    removable: bool

    @property
    def source(self) -> str:
        """取り込み元として使うフォルダ。"""
        return self.root + "DCIM" if self.has_dcim else self.root


def list_drives() -> list[Drive]:
    """メディアが読めるドライブを返す。システムドライブとネットワークドライブは除く。"""
    if sys.platform != "win32":
        return []
    kernel32 = ctypes.windll.kernel32
    system = os.environ.get("SystemDrive", "C:").upper()
    old_mode = kernel32.SetErrorMode(1)  # 空のカードリーダーで警告を出さない
    try:
        mask = kernel32.GetLogicalDrives()
        drives = []
        for i in range(26):
            letter = f"{chr(65 + i)}:"
            if not mask & (1 << i) or letter == system:
                continue
            root = letter + "\\"
            kind = kernel32.GetDriveTypeW(root)
            if kind in (_REMOVABLE, _FIXED) and os.path.isdir(root):
                drives.append(Drive(root, os.path.isdir(root + "DCIM"), kind == _REMOVABLE))
        return drives
    finally:
        kernel32.SetErrorMode(old_mode)
