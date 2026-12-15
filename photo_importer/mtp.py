"""ドライブ文字の付かないカメラ(MTP/PTP)の読み出しと削除(Windows)。

エクスプローラーと同じShellの仕組み(pywin32)を使う。画面の処理と取り込みは別スレッドで
動くため、COMのオブジェクトは持ち回らず、場所を表すPIDL(ただのデータ)を持つ。
"""

from __future__ import annotations

import contextlib
import os
import sys
from datetime import datetime
from pathlib import Path
from threading import Event
from typing import Callable

if sys.platform == "win32":
    import pythoncom
    import pywintypes
    import win32timezone  # noqa: F401  日時の読み取りでpywin32が内部で使う。無いとexeに入らない
    from win32com.propsys import propsys
    from win32com.shell import shell, shellcon

THIS_PC = "::{20D04FE0-3AEA-1069-A2D8-08002B30309D}"
CHUNK = 1024 * 1024
SKIP_DIRS = {"$recycle.bin", "system volume information", ".trashes", ".spotlight-v100"}


@contextlib.contextmanager
def _errors(what: str):
    """COMのエラーは、ファイル操作のエラー(OSError)として扱う。"""
    pythoncom.CoInitialize()  # スレッドごとに必要。何度呼んでもよい
    try:
        yield
    except pywintypes.com_error as error:
        raise OSError(f"{what}に失敗しました ({error.hresult & 0xFFFFFFFF:08X} {error.strerror})") from error


# ---- Shellの項目 -----------------------------------------------------------


def item_from_path(path: str):
    return shell.SHCreateItemFromParsingName(path, None, shell.IID_IShellItem2)


def item_from_pidl(pidl):
    return shell.SHCreateItemFromIDList(pidl, shell.IID_IShellItem2)


def children(item) -> list:
    enum = item.BindToHandler(None, shell.BHID_EnumItems, shell.IID_IEnumShellItems)
    return [child.QueryInterface(shell.IID_IShellItem2) for child in enum]


def attributes(item, mask: int) -> int:
    return item.GetAttributes(mask) & mask


def is_folder(item) -> bool:
    found = attributes(item, shellcon.SFGAO_FOLDER | shellcon.SFGAO_STREAM)
    return found == shellcon.SFGAO_FOLDER  # zipは両方立つのでファイル扱い


def prop(item, name: str):
    """プロパティの値。無ければNone。"""
    try:
        return item.GetProperty(propsys.PSGetPropertyKeyFromName(name))
    except pywintypes.com_error:
        return None


def name_of(item) -> str:
    """拡張子を含む名前。機器によって持っている項目が違うので、順に調べる。"""
    names = [prop(item, "System.FileName"), prop(item, "System.ItemNameDisplay")]
    names.append(item.GetDisplayName(shellcon.SIGDN_NORMALDISPLAY))
    names = [n for n in names if isinstance(n, str) and n]
    return next((n for n in names if Path(n).suffix), names[0])


def modified_of(item) -> datetime | None:
    for key in ("System.DateModified", "System.ItemDate", "System.DateCreated"):
        value = prop(item, key)
        if isinstance(value, datetime) and value.year >= 1990:
            return datetime.fromtimestamp(value.timestamp())  # PCの現地時刻にそろえる
    return None


# ---- カメラ ----------------------------------------------------------------


class CameraFile:
    def __init__(self, camera: str, item, parent_pidl):
        self.camera = camera
        self.name = name_of(item)
        size = prop(item, "System.Size")
        self.size: int | None = size if isinstance(size, int) else None
        self.modified = modified_of(item)
        self.pidl = shell.SHGetIDListFromObject(item)
        self.parent_pidl = parent_pidl
        self.method = ""  # 診断用: 読み出しに使った方法

    def __str__(self) -> str:
        return f"{self.camera}: {self.name}"

    def fetch(
        self,
        folder: Path,
        cancel: Event | None = None,
        on_fraction: Callable[[float], None] | None = None,
    ) -> Path:
        """PCのfolderへ読み出す。大きさが合わなければエラー。"""
        target = folder / Path(self.name).name
        with _errors("カメラからの読み出し"):
            item = item_from_pidl(self.pidl)
            try:
                stream = item.BindToHandler(None, shell.BHID_Stream, pythoncom.IID_IStream)
            except pywintypes.com_error:
                stream = None
            if stream is None:
                self.method = "コピー"
                _shell_copy(item, folder, target.name)
            else:
                self.method = "ストリーム"
                done = 0
                with open(target, "xb") as f:
                    while chunk := stream.Read(CHUNK):
                        if cancel and cancel.is_set():
                            from .core import Cancelled

                            raise Cancelled()
                        f.write(chunk)
                        done += len(chunk)
                        if on_fraction and self.size:
                            on_fraction(min(done / self.size, 1.0))
        actual = target.stat().st_size
        if self.size is not None and actual != self.size:
            raise OSError(f"読み出した大きさが違います ({actual} / {self.size} バイト)")
        if self.modified:
            stamp = self.modified.timestamp()
            os.utime(target, (stamp, stamp))
        return target

    def delete(self) -> None:
        """カメラから消す。消えたことを確かめられなければエラー。"""
        if self.size is None:
            raise OSError("大きさを確認できないため削除しません")
        with _errors("カメラからの削除"):
            item = item_from_pidl(self.pidl)
            flags = attributes(item, shellcon.SFGAO_CANDELETE | shellcon.SFGAO_READONLY)
            if flags != shellcon.SFGAO_CANDELETE:
                raise OSError("カメラ側で削除できない(保護されている)写真です")
            operation = pythoncom.CoCreateInstance(
                shell.CLSID_FileOperation, None, pythoncom.CLSCTX_ALL, shell.IID_IFileOperation
            )
            operation.SetOperationFlags(shellcon.FOF_NO_UI)
            operation.DeleteItem(item)
            operation.PerformOperations()
            if operation.GetAnyOperationsAborted():
                raise OSError("カメラが削除を受け付けませんでした")
            parent = item_from_pidl(self.parent_pidl)
            if any(name_of(child) == self.name for child in children(parent)):
                raise OSError("削除したはずの写真がカメラに残っています")


def _shell_copy(item, folder: Path, name: str) -> None:
    """ストリームで読めない機器向け。エクスプローラーのコピーと同じ方法。"""
    operation = pythoncom.CoCreateInstance(
        shell.CLSID_FileOperation, None, pythoncom.CLSCTX_ALL, shell.IID_IFileOperation
    )
    operation.SetOperationFlags(shellcon.FOF_NO_UI)
    operation.CopyItem(item, item_from_path(str(folder)), name)
    operation.PerformOperations()
    if operation.GetAnyOperationsAborted() or not (folder / name).is_file():
        raise OSError("カメラからコピーできませんでした")


class Camera:
    def __init__(self, name: str, dcim_pidls: list):
        self.name = name
        self.dcim_pidls = dcim_pidls

    def __str__(self) -> str:
        return self.name

    def files(self, extensions: set[str], check: Callable[[], None]) -> list[CameraFile]:
        """DCIM以下の写真・動画を列挙する。checkは中止の確認。"""
        found: list[CameraFile] = []
        with _errors("カメラの読み取り"):
            pending = list(reversed(self.dcim_pidls))
            while pending:
                check()
                pidl = pending.pop()
                folders, files = [], []
                for child in children(item_from_pidl(pidl)):
                    name = name_of(child)
                    if is_folder(child):
                        if name.lower() not in SKIP_DIRS:
                            folders.append((name, shell.SHGetIDListFromObject(child)))
                    elif not name.startswith("._") and Path(name).suffix.lower() in extensions:
                        files.append(CameraFile(self.name, child, pidl))
                found.extend(sorted(files, key=lambda f: f.name))
                pending.extend(p for _, p in sorted(folders, reverse=True))
        return found


def devices() -> list:
    """「PC」の下にある、USB接続でドライブではない機器。"""
    result = []
    for item in children(item_from_path(THIS_PC)):
        if attributes(item, shellcon.SFGAO_FILESYSTEM):
            continue
        if "usb#" in item.GetDisplayName(shellcon.SIGDN_DESKTOPABSOLUTEPARSING).lower():
            result.append(item)
    return result


def _find_dcim(device) -> list:
    """機器の直下か、記憶域(SDカードなど)の直下にあるDCIMフォルダ。"""
    found = []
    for child in children(device):
        if not is_folder(child):
            continue
        if name_of(child).lower() == "dcim":
            found.append(shell.SHGetIDListFromObject(child))
            continue
        found.extend(
            shell.SHGetIDListFromObject(sub)
            for sub in children(child)
            if is_folder(sub) and name_of(sub).lower() == "dcim"
        )
    return found


def list_cameras() -> list[Camera]:
    """DCIMフォルダの見える機器を返す。"""
    if sys.platform != "win32":
        return []
    cameras = []
    with _errors("カメラの確認"):
        for device in devices():
            try:
                dcim = _find_dcim(device)
            except pywintypes.com_error:
                continue  # 読めない機器(ロック中のスマートフォンなど)は飛ばす
            if dcim:
                name = device.GetDisplayName(shellcon.SIGDN_NORMALDISPLAY)
                cameras.append(Camera(name, dcim))
    return cameras
