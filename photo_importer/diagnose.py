"""実機でのカメラの見え方を書き出す(--diagnose)。カメラは読むだけで、変更も削除もしない。"""

from __future__ import annotations

import platform
import re
import tempfile
import time
import traceback
from pathlib import Path

from . import __version__, core, drives, metadata, mtp

MAX_FOLDERS = 8  # 1つのフォルダの中で、中まで調べるフォルダ数
MAX_FILES = 3  # 1つのフォルダで、詳しく書くファイル数
MAX_DEPTH = 5
PROPERTIES = (
    "System.FileName", "System.ItemNameDisplay", "System.FileExtension", "System.Size",
    "System.DateModified", "System.ItemDate", "System.DateCreated",
    "System.FileAttributes", "System.IsReadOnly",
)


def _redact(parsing_name: str) -> str:
    """機器の製造番号は書き出さない。"""
    return re.sub(r"(usb#[^#]+#)[^#]+", r"\1***", parsing_name, flags=re.IGNORECASE)


def run(path: Path) -> None:
    lines: list[str] = []

    def out(text: str = "") -> None:
        lines.append(text)
        # 途中で固まっても、そこまでの内容が残るようにする
        path.write_text("\n".join(lines) + "\n", encoding="utf-8-sig", newline="\r\n")

    def attempt(title: str, job) -> None:
        out(f"\n==== {title} ====")
        start = time.monotonic()
        try:
            job()
        except Exception:
            out(traceback.format_exc())
        out(f"({time.monotonic() - start:.1f}秒)")

    out(f"写真取り込み {__version__} 診断 / {platform.platform()}")
    attempt("ドライブ", lambda: [out(str(d)) for d in drives.list_drives()])
    attempt("PCの中の項目", lambda: _computer(out))
    attempt("取り込み元として認識したカメラ", lambda: _cameras(out))


def _computer(out) -> None:
    with mtp._errors("確認"):
        usb = [i.GetDisplayName(mtp.shellcon.SIGDN_DESKTOPABSOLUTEPARSING) for i in mtp.devices()]
        for item in mtp.children(mtp.item_from_path(mtp.THIS_PC)):
            parsing = item.GetDisplayName(mtp.shellcon.SIGDN_DESKTOPABSOLUTEPARSING)
            filesystem = bool(mtp.attributes(item, mtp.shellcon.SFGAO_FILESYSTEM))
            out(f"\n[{mtp.name_of(item)}] ドライブ={filesystem} 対象={parsing in usb}")
            out(f"  {_redact(parsing)}")
            if not filesystem:
                try:
                    _tree(out, item, 1)
                except Exception:
                    out(traceback.format_exc())


def _tree(out, item, depth: int) -> None:
    pad = "  " * depth
    folders, files = [], []
    for child in mtp.children(item):
        (folders if mtp.is_folder(child) else files).append(child)
    out(f"{pad}(フォルダ{len(folders)} / ファイル{len(files)})")
    mask = mtp.shellcon.SFGAO_CANDELETE | mtp.shellcon.SFGAO_READONLY
    for child in files[:MAX_FILES]:
        out(f"{pad}- {mtp.name_of(child)}  属性={mtp.attributes(child, mask):08X}")
        for name in PROPERTIES:
            out(f"{pad}    {name} = {mtp.prop(child, name)!r}")
    for child in folders[:MAX_FOLDERS]:
        out(f"{pad}+ {mtp.name_of(child)}/")
        if depth < MAX_DEPTH:
            _tree(out, child, depth + 1)


def _cameras(out) -> None:
    cameras = mtp.list_cameras()
    out(f"{len(cameras)}台")
    for camera in cameras:
        start = time.monotonic()
        files = camera.files(core.PHOTO_EXTS | core.VIDEO_EXTS, lambda: None)
        out(f"\n{camera.name}: 写真・動画 {len(files)}件 (一覧 {time.monotonic() - start:.1f}秒)")
        # 写真と動画を1件ずつ、実際に読み出してみる(読み出したファイルはすぐ消す)
        for extensions in (core.PHOTO_EXTS, core.VIDEO_EXTS):
            sample = next((f for f in files if Path(f.name).suffix.lower() in extensions), None)
            if sample is None:
                continue
            out(f"  読み出し: {sample.name} 大きさ={sample.size} 日時={sample.modified}")
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as work:
                start = time.monotonic()
                try:
                    local = sample.fetch(Path(work))
                    info = metadata.read_info(local)
                    out(
                        f"    成功 方法={sample.method} {local.stat().st_size}バイト "
                        f"{time.monotonic() - start:.1f}秒 撮影={info.taken} "
                        f"({info.date_source}) 機種={info.camera!r}"
                    )
                except Exception:
                    out(f"    失敗 方法={sample.method}\n{traceback.format_exc()}")
