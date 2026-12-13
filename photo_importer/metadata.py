"""写真・動画から撮影日時と機種名を読み取る(標準ライブラリのみ)。

対応: JPEG / TIFF系RAW(CR2, NEF, ARW, DNG, ORF, RW2 など) / CR3 / RAF / HEIC / MP4・MOV
読み取れない場合はファイルの更新日時を使う。
"""

from __future__ import annotations

import io
import struct
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import BinaryIO, Iterator

SOURCE_EXIF = "撮影情報"
SOURCE_VIDEO = "動画情報"
SOURCE_MTIME = "更新日時"

_TIFF_MAGIC = (b"II*\x00", b"MM\x00*", b"IIRO", b"IIRS", b"IIU\x00")
_TAG_MODEL = 0x0110
_TAG_DATETIME = 0x0132
_TAG_EXIF_IFD = 0x8769
_TAG_DATETIME_ORIGINAL = 0x9003
_TAG_DATETIME_DIGITIZED = 0x9004
_CR3_UUID = bytes.fromhex("85c0b687820f11e08111f4ce462b6a48")


@dataclass
class PhotoInfo:
    taken: datetime
    date_source: str
    camera: str = ""


def read_info(path: Path) -> PhotoInfo:
    tags: dict[int, object] = {}
    video_date = None
    try:
        with open(path, "rb") as f:
            head = f.read(16)
            if head[:2] == b"\xff\xd8":
                _read_jpeg(f, 0, tags)
            elif head[:4] in _TIFF_MAGIC:
                _read_tiff(f, 0, tags)
            elif head.startswith(b"FUJIFILMCCD-RAW"):
                f.seek(84)
                _read_jpeg(f, struct.unpack(">I", f.read(4))[0], tags)
            elif head[4:8] == b"ftyp":
                video_date = _read_bmff(f, head[8:12], tags)
    except (OSError, struct.error, ValueError, OverflowError):
        pass  # 壊れたメタデータは更新日時で代替する

    camera = str(tags.get(_TAG_MODEL, "")).strip()
    for tag in (_TAG_DATETIME_ORIGINAL, _TAG_DATETIME_DIGITIZED, _TAG_DATETIME):
        taken = _parse_date(tags.get(tag))
        if taken:
            return PhotoInfo(taken, SOURCE_EXIF, camera)
    if video_date:
        return PhotoInfo(video_date, SOURCE_VIDEO, camera)
    return PhotoInfo(datetime.fromtimestamp(path.stat().st_mtime), SOURCE_MTIME, camera)


def _parse_date(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.strptime(value.strip()[:19], "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None


def _read_jpeg(f: BinaryIO, start: int, tags: dict) -> None:
    f.seek(start + 2)
    while True:
        marker = f.read(4)
        if len(marker) < 4 or marker[0] != 0xFF or marker[1] in (0xD9, 0xDA):
            return
        length = struct.unpack(">H", marker[2:])[0]
        if length < 2:
            return
        next_pos = f.tell() + length - 2
        if marker[1] == 0xE1 and f.read(6) == b"Exif\x00\x00":
            _read_tiff(io.BytesIO(f.read(length - 8)), 0, tags)
            return
        f.seek(next_pos)


def _read_tiff(f: BinaryIO, base: int, tags: dict) -> None:
    f.seek(base)
    header = f.read(8)
    order = "<" if header[:2] == b"II" else ">"
    pending = [struct.unpack(order + "I", header[4:8])[0]]
    visited: set[int] = set()
    while pending:
        offset = pending.pop()
        if offset in visited:
            continue
        visited.add(offset)
        f.seek(base + offset)
        count = struct.unpack(order + "H", f.read(2))[0]
        entries = f.read(count * 12)
        for i in range(len(entries) // 12):
            tag, kind, n = struct.unpack(order + "HHI", entries[i * 12 : i * 12 + 8])
            raw = entries[i * 12 + 8 : i * 12 + 12]
            if tag == _TAG_EXIF_IFD:
                pending.append(struct.unpack(order + "I", raw)[0])
            elif kind == 2 and tag in (
                _TAG_MODEL,
                _TAG_DATETIME,
                _TAG_DATETIME_ORIGINAL,
                _TAG_DATETIME_DIGITIZED,
            ):
                if n > 4:
                    f.seek(base + struct.unpack(order + "I", raw)[0])
                    raw = f.read(min(n, 256))
                tags.setdefault(tag, raw.split(b"\x00")[0].decode("ascii", "replace"))


def _boxes(f: BinaryIO, start: int, end: int) -> Iterator[tuple[bytes, int, int]]:
    """ISO BMFFのボックスを (種類, 中身の開始, 終了) で列挙する。"""
    pos = start
    while pos + 8 <= end:
        f.seek(pos)
        size, kind = struct.unpack(">I4s", f.read(8))
        header = 8
        if size == 1:
            size = struct.unpack(">Q", f.read(8))[0]
            header = 16
        elif size == 0:
            size = end - pos
        if size < header:
            return
        yield kind, pos + header, min(pos + size, end)
        pos += size


def _read_bmff(f: BinaryIO, brand: bytes, tags: dict) -> datetime | None:
    end = f.seek(0, io.SEEK_END)
    if brand in (b"heic", b"heix", b"mif1", b"msf1", b"hevc", b"avif"):
        f.seek(0)
        chunk = f.read(8 * 1024 * 1024)
        pos = chunk.find(b"Exif\x00\x00")
        while pos >= 0:
            if chunk[pos + 6 : pos + 10] in _TIFF_MAGIC:
                _read_tiff(io.BytesIO(chunk[pos + 6 :]), 0, tags)
                break
            pos = chunk.find(b"Exif\x00\x00", pos + 1)
        return None

    video_date = None
    for kind, start, stop in _boxes(f, 0, end):
        if kind != b"moov":
            continue
        for child, c_start, c_stop in _boxes(f, start, stop):
            if child == b"mvhd":
                video_date = _read_mvhd(f, c_start)
            elif child == b"uuid":  # Canon CR3
                f.seek(c_start)
                if f.read(16) != _CR3_UUID:
                    continue
                for name, t_start, t_stop in _boxes(f, c_start + 16, c_stop):
                    if name in (b"CMT1", b"CMT2"):
                        f.seek(t_start)
                        _read_tiff(io.BytesIO(f.read(t_stop - t_start)), 0, tags)
    return video_date


def _read_mvhd(f: BinaryIO, start: int) -> datetime | None:
    f.seek(start)
    version = f.read(4)[0]
    fmt, size = (">Q", 8) if version == 1 else (">I", 4)
    seconds = struct.unpack(fmt, f.read(size))[0]
    if not seconds:
        return None
    utc = datetime(1904, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=seconds)
    if utc.year < 1990:
        return None
    return utc.astimezone().replace(tzinfo=None)
