"""カメラ(MTP/PTP)の取り込み。実機の代わりにローカルのフォルダをShell経由で読む。"""

import os
import stat
import sys

import pytest

from photo_importer import core, mtp
from test_core import make_jpeg

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windowsのみ")


@pytest.fixture
def card(tmp_path):
    (tmp_path / "DCIM" / "100CANON").mkdir(parents=True)
    return tmp_path / "DCIM"


def camera_of(folder):
    with mtp._errors("テスト"):
        item = mtp.item_from_path(str(folder))
        return mtp.Camera("TestCam", [mtp.shell.SHGetIDListFromObject(item)])


def options_for(card, tmp_path, **kwargs):
    return core.Options(camera_of(card), tmp_path / "pictures", **kwargs)


def run(options):
    return core.import_items(options, core.scan(options))


def test_find_dcim_under_storage(tmp_path, card):
    with mtp._errors("テスト"):
        assert len(mtp._find_dcim(mtp.item_from_path(str(tmp_path)))) == 1


def test_imports_by_shooting_date(card, tmp_path):
    source = make_jpeg(card / "100CANON" / "a.jpg")
    (card / "100CANON" / "a.thm").write_bytes(b"x")
    values = []
    options = options_for(card, tmp_path)
    [result] = core.import_items(options, core.scan(options), on_fraction=values.append)
    assert result.status == "copied", result.message
    assert result.target == options.destination / "2025-03" / "a.jpg"
    assert result.target.read_bytes() == source.read_bytes()
    assert source.exists() and values == sorted(values) and values[-1] == 1


def test_second_time_is_skipped_without_reading(card, tmp_path, monkeypatch):
    make_jpeg(card / "100CANON" / "a.jpg")
    options = options_for(card, tmp_path)
    run(options)
    monkeypatch.setattr(mtp.CameraFile, "fetch", lambda *a: pytest.fail("読み出した"))
    [result] = run(options)
    assert result.status == "duplicate"


def test_delete_after_import(card, tmp_path):
    source = make_jpeg(card / "100CANON" / "a.jpg")
    [result] = run(options_for(card, tmp_path, delete_after_import=True))
    assert result.deleted, result.message
    assert not source.exists() and result.target.exists()


def test_delete_duplicates_compares_content(card, tmp_path):
    source = make_jpeg(card / "100CANON" / "a.jpg")
    run(options_for(card, tmp_path))
    # 名前・大きさ・日時が同じでも中身が違えば、別の写真として取り込んでから消す
    info = source.stat()
    data = bytearray(source.read_bytes())
    data[-3] ^= 1
    source.write_bytes(data)
    os.utime(source, ns=(info.st_atime_ns, info.st_mtime_ns))
    options = options_for(card, tmp_path, delete_after_import=True, delete_duplicates=True)
    [result] = run(options)
    assert result.status == "copied" and result.target.name == "a_1.jpg" and result.deleted


def test_protected_file_is_kept(card, tmp_path):
    source = make_jpeg(card / "100CANON" / "a.jpg")
    source.chmod(stat.S_IREAD)
    try:
        [result] = run(options_for(card, tmp_path, delete_after_import=True))
        assert result.status == "copied" and not result.deleted
        assert source.exists() and result.message
    finally:
        if source.exists():
            source.chmod(stat.S_IWRITE)


def test_short_read_is_an_error_and_keeps_source(card, tmp_path):
    source = make_jpeg(card / "100CANON" / "a.jpg")
    options = options_for(card, tmp_path, delete_after_import=True)
    items = core.scan(options)
    items[0].source.size += 1
    [result] = core.import_items(options, items)
    assert result.status == "error" and source.exists()
