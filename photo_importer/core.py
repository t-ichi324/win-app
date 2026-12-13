"""スキャン・重複判定・コピー・削除(UIに依存しない)。"""

from __future__ import annotations

import hashlib
import os
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from threading import Event
from typing import Callable

from . import metadata

PHOTO_EXTS = {
    ".jpg", ".jpeg", ".heic", ".heif", ".hif", ".png", ".tif", ".tiff",
    ".cr2", ".cr3", ".crw", ".nef", ".nrw", ".arw", ".srf", ".sr2", ".dng",
    ".orf", ".rw2", ".raf", ".pef", ".srw", ".raw", ".3fr", ".fff", ".iiq", ".x3f",
}
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".avi", ".mts", ".m2ts", ".3gp"}
SKIP_DIRS = {"$recycle.bin", "system volume information", ".trashes", ".spotlight-v100"}
TEMP_SUFFIX = ".importing"
CHUNK = 1024 * 1024
UNKNOWN_CAMERA = "UnknownCamera"

Progress = Callable[[int, int, str], None]


class Cancelled(Exception):
    pass


@dataclass
class Options:
    source: Path
    destination: Path
    folder_rule: str = "{yyyy}-{mm}"
    check_duplicates: bool = True
    include_videos: bool = True
    delete_after_import: bool = False
    delete_duplicates: bool = False


@dataclass
class Item:
    source: Path
    size: int
    taken: datetime
    date_source: str
    camera: str
    folder: str
    duplicate_of: Path | None = None


@dataclass
class Result:
    item: Item
    status: str  # "copied" / "duplicate" / "error"
    target: Path | None = None
    deleted: bool = False
    message: str = ""


# ---- フォルダルール ---------------------------------------------------------

_TOKEN = re.compile(r"\{([^{}]*)\}")
_INVALID = re.compile(r'[<>:"|?*\x00-\x1f]')
_RESERVED = re.compile(r"^(con|prn|aux|nul|com\d|lpt\d)(\..*)?$", re.IGNORECASE)


def format_folder(rule: str, taken: datetime, camera: str = "") -> str:
    """ルール文字列から取り込み先の相対フォルダを作る。不正なルールはValueError。"""
    safe_camera = _INVALID.sub("_", camera.replace("/", "_").replace("\\", "_")).strip(" .")
    values = {
        "yyyy": f"{taken.year:04d}",
        "yy": f"{taken.year % 100:02d}",
        "mm": f"{taken.month:02d}",
        "dd": f"{taken.day:02d}",
        "camera": safe_camera or UNKNOWN_CAMERA,
    }

    def replace(match: re.Match) -> str:
        key = match.group(1).lower()
        if key not in values:
            raise ValueError(f"使えないキーワードです: {{{match.group(1)}}}")
        return values[key]

    parts = []
    for part in re.split(r"[\\/]+", _TOKEN.sub(replace, rule.strip())):
        part = part.rstrip(" .")
        if not part:
            continue
        if _INVALID.search(part) or "{" in part or "}" in part or _RESERVED.match(part):
            raise ValueError(f"フォルダ名に使えない文字・名前です: {part}")
        parts.append(part)
    return "/".join(parts)


# ---- 重複判定 ---------------------------------------------------------------


def file_digest(
    path: Path,
    cancel: Event | None = None,
    on_read: Callable[[int], None] | None = None,
) -> str:
    digest = hashlib.blake2b()
    with open(path, "rb") as f:
        while chunk := f.read(CHUNK):
            _check(cancel)
            digest.update(chunk)
            if on_read:
                on_read(len(chunk))
    return digest.hexdigest()


class DuplicateIndex:
    """サイズで候補を絞り、内容のハッシュで一致を判定する。ファイル名は問わない。"""

    def __init__(self, cancel: Event | None = None):
        self._by_size: dict[int, list[Path]] = defaultdict(list)
        self._digests: dict[Path, str] = {}
        self._cancel = cancel

    def add(self, path: Path, size: int) -> None:
        self._by_size[size].append(path)

    def add_tree(self, root: Path) -> None:
        for folder, _, names in os.walk(root):
            _check(self._cancel)
            for name in names:
                if name.endswith(TEMP_SUFFIX):
                    continue
                path = Path(folder, name)
                try:
                    self.add(path, path.stat().st_size)
                except OSError:
                    continue

    def find(self, source: Path, size: int) -> Path | None:
        candidates = self._by_size.get(size)
        if not candidates:
            return None
        wanted = self._digest(source)
        for path in candidates:
            try:
                if self._digest(path) == wanted:
                    return path
            except OSError:
                continue
        return None

    def _digest(self, path: Path) -> str:
        if path not in self._digests:
            self._digests[path] = file_digest(path, self._cancel)
        return self._digests[path]


# ---- スキャン ---------------------------------------------------------------


def validate(options: Options) -> None:
    """危険な指定を弾く。元と先が重なると、削除で唯一のコピーを失いかねない。"""
    if not str(options.source).strip(" .") or not options.source.is_dir():
        raise ValueError("取り込み元フォルダが見つかりません。")
    if not str(options.destination).strip(" .") or not options.destination.is_absolute():
        raise ValueError("取り込み先フォルダを指定してください。")
    src = Path(os.path.normcase(os.path.realpath(options.source)))
    dst = Path(os.path.normcase(os.path.realpath(options.destination)))
    if src == dst or src in dst.parents or dst in src.parents:
        raise ValueError("取り込み元と取り込み先が同じ、または入れ子になっています。")
    format_folder(options.folder_rule, datetime.now())


def scan(
    options: Options, progress: Progress | None = None, cancel: Event | None = None
) -> list[Item]:
    validate(options)
    extensions = PHOTO_EXTS | (VIDEO_EXTS if options.include_videos else set())

    files: list[Path] = []
    for folder, dirs, names in os.walk(options.source):
        _check(cancel)
        dirs[:] = sorted(d for d in dirs if d.lower() not in SKIP_DIRS)
        files.extend(
            Path(folder, n)
            for n in sorted(names)
            if not n.startswith("._") and Path(n).suffix.lower() in extensions
        )

    index = DuplicateIndex(cancel)
    if options.check_duplicates:
        if progress:
            progress(0, len(files), "取り込み先を確認中…")
        index.add_tree(options.destination)

    items = []
    for number, path in enumerate(files, 1):
        _check(cancel)
        if progress:
            progress(number, len(files), path.name)
        try:
            size = path.stat().st_size
            info = metadata.read_info(path)
            duplicate = index.find(path, size) if options.check_duplicates else None
        except OSError:
            size, duplicate = -1, None  # 取り込み時にエラーとして報告する
            info = metadata.PhotoInfo(datetime(1970, 1, 1), "読み取り失敗")
        folder = format_folder(options.folder_rule, info.taken, info.camera)
        items.append(
            Item(path, size, info.taken, info.date_source, info.camera, folder, duplicate)
        )
        if options.check_duplicates and duplicate is None and size >= 0:
            index.add(path, size)  # 取り込み元の中の重複も検出する
    return items


# ---- 取り込み ---------------------------------------------------------------


def import_items(
    options: Options,
    items: list[Item],
    progress: Progress | None = None,
    cancel: Event | None = None,
    on_result: Callable[[Result], None] | None = None,
    on_fraction: Callable[[float], None] | None = None,
) -> list[Result]:
    """on_fractionには全体の進み具合(0〜1)を渡す。"""
    validate(options)
    options.destination.mkdir(parents=True, exist_ok=True)
    index = DuplicateIndex(cancel)
    if options.check_duplicates:
        try:
            index.add_tree(options.destination)
        except Cancelled:
            return []

    results: list[Result] = []
    for number, item in enumerate(items, 1):
        if cancel and cancel.is_set():
            break
        if progress:
            progress(number, len(items), item.source.name)
        def file_fraction(part: float, done: int = number - 1) -> None:
            if on_fraction:
                on_fraction((done + part) / len(items))

        file_fraction(0.0)
        try:
            result = _import_one(options, item, index, cancel, file_fraction)
        except Cancelled:
            break
        except OSError as error:
            result = Result(item, "error", message=str(error))
        results.append(result)
        file_fraction(1.0)
        if on_result:
            on_result(result)
    return results


def _import_one(
    options: Options,
    item: Item,
    index: DuplicateIndex,
    cancel: Event | None,
    on_fraction: Callable[[float], None],
) -> Result:
    size = item.source.stat().st_size
    if options.check_duplicates:
        # スキャン後に状況が変わっている可能性があるので、ここで判定し直す
        existing = index.find(item.source, size)
        if existing:
            result = Result(item, "duplicate", existing)
            if options.delete_after_import and options.delete_duplicates:
                # 削除の判断にはキャッシュを使わず、両方を読み直して照合する
                if os.path.samefile(item.source, existing):
                    result.message = "同じファイルのため削除しません"
                elif file_digest(item.source, cancel) == file_digest(existing, cancel):
                    _delete_source(result)
                else:
                    result.message = "照合が一致しないため削除しません"
            return result

    folder = options.destination / item.folder
    folder.mkdir(parents=True, exist_ok=True)
    target = copy_verified(item.source, folder, cancel, on_fraction)
    index.add(target, size)
    result = Result(item, "copied", target)
    if options.delete_after_import:
        _delete_source(result)
    return result


def _delete_source(result: Result) -> None:
    try:
        result.item.source.unlink()
        result.deleted = True
    except OSError as error:
        # カメラ側の保護(読み取り専用)やカードの書き込み禁止はそのまま残す
        result.message = f"元ファイルを削除できませんでした: {error}"


def copy_verified(
    source: Path,
    folder: Path,
    cancel: Event | None = None,
    on_fraction: Callable[[float], None] | None = None,
) -> Path:
    """一時ファイルへコピーし、内容を照合してから正式な名前にする。"""
    temp = folder / f"{source.name}.{os.getpid()}{TEMP_SUFFIX}"
    digest = hashlib.blake2b()
    total = max(source.stat().st_size * 2, 1)  # コピーと照合で2回読む
    done = 0

    def advance(length: int) -> None:
        nonlocal done
        done += length
        if on_fraction:
            on_fraction(min(done / total, 1.0))

    try:
        with open(source, "rb") as src, open(temp, "xb") as dst:
            while chunk := src.read(CHUNK):
                _check(cancel)
                digest.update(chunk)
                dst.write(chunk)
                advance(len(chunk))
            dst.flush()
            os.fsync(dst.fileno())
        if file_digest(temp, cancel, advance) != digest.hexdigest():
            raise OSError("コピー後の照合に失敗しました")
        stat = source.stat()
        os.utime(temp, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        number = 0
        while True:  # 同名で中身が違うファイルは上書きせず連番を付ける
            suffix = f"_{number}" if number else ""
            target = folder / f"{source.stem}{suffix}{source.suffix}"
            if not target.exists():
                os.rename(temp, target)  # Windowsでは既存ファイルがあると失敗する
                return target
            number += 1
    finally:
        temp.unlink(missing_ok=True)


def _check(cancel: Event | None) -> None:
    if cancel and cancel.is_set():
        raise Cancelled()
