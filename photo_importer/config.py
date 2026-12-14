"""担当者が編集する設定ファイル(setting.ini)の読み込み。"""

from __future__ import annotations

import configparser
import os
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import core

FILE_NAME = "setting.ini"
SECTION = "settings"

TEMPLATE = """\
; 写真取り込みの設定ファイルです。
; 書き換えて保存すると、次に「取り込む」を押したときから反映されます。
; 行の先頭が ; の行は説明です。

[settings]
; 写真の保存先。空欄なら「ピクチャ」の中の「取り込み」フォルダ。
; 例: D:\\写真    %USERPROFILE%\\Pictures\\デジカメ
destination =

; 保存先の中のフォルダ分け。{yyyy}=年 {mm}=月 {dd}=日 {camera}=機種名、/ で階層
; 例: {yyyy}-{mm}    {yyyy}-{mm}-{dd}    {yyyy}/{yyyy}-{mm}-{dd}
folder_rule = {yyyy}-{mm}

; 取り込み元。通常は空欄(ボタンを押したときにSDカードやUSB、カメラを探します)。
; 固定したい場合だけフォルダを指定します。
source =

; DCIMフォルダの無いUSBメモリも取り込み元にする (yes / no)
include_usb_without_dcim = no

; 内容が同じ写真は取り込まない (yes / no)
check_duplicates = yes

; 動画も取り込む (yes / no)
include_videos = yes

; 取り込んだ写真をカードから削除する (yes / no)
; 削除した写真は元に戻せません。
delete_after_import = no

; すでに取り込み済みだった写真もカードから削除する (yes / no)
; delete_after_import と check_duplicates が yes のときだけ働きます。
delete_duplicates = no

; 削除する前に確認の画面を出す (yes / no)
confirm_delete = yes
"""

_BOOLEANS = {
    "はい": True, "いいえ": False, "yes": True, "no": False,
    "true": True, "false": False, "on": True, "off": False, "1": True, "0": False,
}
_DEFAULTS = {
    "destination": "",
    "folder_rule": "{yyyy}-{mm}",
    "source": "",
    "include_usb_without_dcim": "no",
    "check_duplicates": "yes",
    "include_videos": "yes",
    "delete_after_import": "no",
    "delete_duplicates": "no",
    "confirm_delete": "yes",
}


@dataclass
class Config:
    destination: Path
    folder_rule: str
    source: str  # 空なら自動認識
    include_usb_without_dcim: bool
    check_duplicates: bool
    include_videos: bool
    delete_after_import: bool
    delete_duplicates: bool
    confirm_delete: bool

    def options(self, source) -> core.Options:
        """sourceはフォルダのパスかカメラ。"""
        return core.Options(
            source=Path(source) if isinstance(source, str) else source,
            destination=self.destination,
            folder_rule=self.folder_rule,
            check_duplicates=self.check_duplicates,
            include_videos=self.include_videos,
            delete_after_import=self.delete_after_import,
            delete_duplicates=self.delete_after_import
            and self.check_duplicates
            and self.delete_duplicates,
        )


def default_path() -> Path:
    """exeと同じフォルダ。ソースから起動した場合はプロジェクト直下。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent / FILE_NAME
    return Path(__file__).resolve().parents[1] / FILE_NAME


def load(path: Path) -> Config:
    """設定を読む。無ければ既定の内容で作る。書き間違いはValueError。"""
    if not path.exists():
        path.write_text(TEMPLATE, encoding="utf-8-sig", newline="\r\n")
    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str
    try:
        parser.read_string(path.read_text(encoding="utf-8-sig"))
    except UnicodeDecodeError:
        raise ValueError("文字コードをUTF-8にして保存してください。") from None
    except configparser.Error as error:
        raise ValueError(f"書き方に誤りがあります。\n{error}") from None
    if not parser.has_section(SECTION):
        raise ValueError(f"[{SECTION}] の行がありません。")

    # 項目名の打ち間違いに気づけるよう、知らない項目はエラーにする
    unknown = [key for key in parser[SECTION] if key not in _DEFAULTS]
    if unknown:
        raise ValueError("知らない項目があります: " + ", ".join(unknown))
    values = {**_DEFAULTS, **{k: v.strip() for k, v in parser[SECTION].items()}}

    def flag(key: str) -> bool:
        try:
            return _BOOLEANS[values[key].lower()]
        except KeyError:
            raise ValueError(f"「{key}」は yes か no で指定してください。") from None

    def folder(key: str) -> str:
        # エクスプローラーの「パスのコピー」で付く引用符は外す
        return os.path.expandvars(values[key].strip('"'))

    destination = Path(folder("destination") or Path.home() / "Pictures" / "取り込み")
    if not destination.is_absolute():
        raise ValueError("destination(保存先)は D:\\写真 のようにドライブから指定してください。")
    rule = values["folder_rule"]
    core.format_folder(rule, datetime.now())

    return Config(
        destination=destination,
        folder_rule=rule,
        source=folder("source"),
        include_usb_without_dcim=flag("include_usb_without_dcim"),
        check_duplicates=flag("check_duplicates"),
        include_videos=flag("include_videos"),
        delete_after_import=flag("delete_after_import"),
        delete_duplicates=flag("delete_duplicates"),
        confirm_delete=flag("confirm_delete"),
    )
