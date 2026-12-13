from pathlib import Path

import pytest

from photo_importer import config


def test_creates_safe_default(tmp_path):
    path = tmp_path / config.FILE_NAME
    settings = config.load(path)
    assert path.exists()
    assert settings.folder_rule == "{yyyy}-{mm}" and settings.source == ""
    assert not settings.delete_after_import and settings.confirm_delete
    assert settings.destination == Path.home() / "Pictures" / "取り込み"


def test_reads_values(tmp_path):
    path = tmp_path / config.FILE_NAME
    path.write_text(
        '[settings]\ndestination = "C:\\写真 100%"\nfolder_rule={yyyy}/{mm}\ndelete_after_import=yes\n'
        "delete_duplicates=yes\n",
        encoding="utf-8",
    )
    settings = config.load(path)
    assert settings.destination == Path("C:\\写真 100%")
    assert settings.options("E:\\DCIM").delete_duplicates


def test_duplicate_delete_needs_delete_enabled(tmp_path):
    path = tmp_path / config.FILE_NAME
    path.write_text("[settings]\ndelete_duplicates=yes\n", encoding="utf-8")
    assert not config.load(path).options("E:\\").delete_duplicates


@pytest.mark.parametrize(
    "text",
    [
        "[settings]\ndelete_after_imprt=yes\n",  # 項目名の誤り
        "[settings]\ndelete_after_import=maybe\n",
        "[settings]\nfolder_rule={year}\n",
        "[settings]\ndestination=写真\n",
        "destination=C:\\a\n",
    ],
)
def test_mistakes_are_reported(tmp_path, text):
    path = tmp_path / config.FILE_NAME
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError):
        config.load(path)
