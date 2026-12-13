import os
import stat
import struct
from datetime import datetime
from threading import Event

import pytest
from PIL import Image

from photo_importer import core, metadata


def make_jpeg(path, date="2025:03:14 15:09:26", model="TestCam", color="red"):
    path.parent.mkdir(parents=True, exist_ok=True)
    exif = Image.Exif()
    exif[0x0110] = model
    exif.get_ifd(0x8769)[0x9003] = date
    Image.new("RGB", (16, 16), color).save(path, exif=exif)
    return path


@pytest.fixture
def options(tmp_path):
    (tmp_path / "card").mkdir()
    return core.Options(tmp_path / "card", tmp_path / "pictures")


def run(options):
    return core.import_items(options, core.scan(options))


def test_exif_date_and_camera(tmp_path):
    info = metadata.read_info(make_jpeg(tmp_path / "a.jpg"))
    assert info.taken == datetime(2025, 3, 14, 15, 9, 26)
    assert (info.camera, info.date_source) == ("TestCam", metadata.SOURCE_EXIF)


def test_tiff_based_raw(tmp_path):
    path = tmp_path / "a.nef"
    exif = Image.Exif()
    exif[0x0132] = "2024:01:02 03:04:05"
    Image.new("RGB", (4, 4)).save(path, format="TIFF", exif=exif)
    assert metadata.read_info(path).taken == datetime(2024, 1, 2, 3, 4, 5)


def test_video_date(tmp_path):
    box = lambda kind, body: struct.pack(">I4s", len(body) + 8, kind) + body
    moment = datetime(2024, 6, 15, 12, 0, 0)
    seconds = int(moment.timestamp()) + 2082844800
    path = tmp_path / "a.mp4"
    path.write_bytes(
        box(b"ftyp", b"isom\0\0\0\0")
        + box(b"moov", box(b"mvhd", b"\0\0\0\0" + struct.pack(">I", seconds) + bytes(92)))
    )
    info = metadata.read_info(path)
    assert (info.taken, info.date_source) == (moment, metadata.SOURCE_VIDEO)


def test_falls_back_to_mtime(tmp_path):
    path = tmp_path / "a.jpg"
    path.write_bytes(b"\xff\xd8broken")
    os.utime(path, (1_600_000_000, 1_600_000_000))
    info = metadata.read_info(path)
    assert info.date_source == metadata.SOURCE_MTIME
    assert info.taken == datetime.fromtimestamp(1_600_000_000)


@pytest.mark.parametrize(
    "rule, expected",
    [
        ("{yyyy}-{mm}", "2025-03"),
        ("{yyyy}-{mm}-{dd}", "2025-03-04"),
        ("{yyyy}/{yyyy}-{mm}-{dd}", "2025/2025-03-04"),
        ("{camera}\\{yy}", "A_B/25"),
        ("../..", ""),
    ],
)
def test_folder_rule(rule, expected):
    assert core.format_folder(rule, datetime(2025, 3, 4), "A/B") == expected


@pytest.mark.parametrize("rule", ["{year}", "C:/x", "a*b", "{yyyy", "CON"])
def test_bad_folder_rule(rule):
    with pytest.raises(ValueError):
        core.format_folder(rule, datetime(2025, 3, 4))


def test_copies_into_dated_folder_and_keeps_source(options):
    source = make_jpeg(options.source / "DCIM" / "a.jpg")
    [result] = run(options)
    assert result.status == "copied"
    assert result.target == options.destination / "2025-03" / "a.jpg"
    assert result.target.read_bytes() == source.read_bytes()
    assert source.exists()


def test_duplicate_detected_even_when_renamed(options):
    source = make_jpeg(options.source / "a.jpg")
    existing = options.destination / "other" / "renamed.jpg"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(source.read_bytes())
    options.delete_after_import = True
    [result] = run(options)
    assert result.status == "duplicate" and not result.deleted
    assert source.exists()

    options.delete_duplicates = True
    [result] = run(options)
    assert result.deleted and not source.exists() and existing.exists()


def test_same_name_different_content_gets_number(options):
    make_jpeg(options.source / "100" / "a.jpg", color="red")
    make_jpeg(options.source / "101" / "a.jpg", color="blue")
    names = [r.target.name for r in run(options)]
    assert names == ["a.jpg", "a_1.jpg"]


def test_duplicates_within_source(options):
    first = make_jpeg(options.source / "a.jpg")
    (options.source / "b.jpg").write_bytes(first.read_bytes())
    items = core.scan(options)
    assert [bool(i.duplicate_of) for i in items] == [False, True]
    # 1件目を選ばなければ、2件目は普通に取り込まれる
    [result] = core.import_items(options, items[1:])
    assert result.status == "copied"


def test_delete_after_import(options):
    source = make_jpeg(options.source / "a.jpg")
    options.delete_after_import = True
    [result] = run(options)
    assert result.deleted and not source.exists() and result.target.exists()


def test_protected_source_is_kept(options):
    source = make_jpeg(options.source / "a.jpg")
    source.chmod(stat.S_IREAD)
    options.delete_after_import = True
    try:
        [result] = run(options)
        if os.name == "nt":
            assert result.status == "copied" and not result.deleted
            assert source.exists() and result.message
    finally:
        if source.exists():
            source.chmod(stat.S_IWRITE)


def test_failed_verification_keeps_source_and_leaves_no_file(options, monkeypatch):
    source = make_jpeg(options.source / "a.jpg")
    options.delete_after_import = True
    items = core.scan(options)
    monkeypatch.setattr(core, "file_digest", lambda *a: "broken")
    [result] = core.import_items(options, items)
    assert result.status == "error" and source.exists()
    assert not [p for p in options.destination.rglob("*") if p.is_file()]


def test_cancel(options):
    make_jpeg(options.source / "a.jpg")
    items = core.scan(options)
    cancel = Event()
    cancel.set()
    assert core.import_items(options, items, cancel=cancel) == []


@pytest.mark.parametrize("relative", [".", "sub", ".."])
def test_overlapping_folders_rejected(options, relative):
    options.destination = options.source / relative
    with pytest.raises(ValueError):
        core.scan(options)


def test_progress_advances_inside_a_large_file(options):
    (options.source / "big.mp4").write_bytes(os.urandom(core.CHUNK * 3))
    values = []
    core.import_items(options, core.scan(options), on_fraction=values.append)
    assert values == sorted(values) and values[0] == 0 and values[-1] == 1
    assert len(values) > 4
