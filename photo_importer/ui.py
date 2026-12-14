"""PySide6によるUI。操作する人向けに、ボタンと短い案内だけを出す。"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from threading import Event

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QLabel, QMainWindow, QMessageBox, QProgressBar,
    QPushButton, QVBoxLayout, QWidget,
)

from . import __version__, config, core, diagnose, drives, mtp

LOG_PATH = Path(os.environ.get("APPDATA", Path.home())) / "PhotoImporter" / "log.txt"
ASK_STAFF = "担当の人に知らせてください。"

STYLE = """
QWidget { font-size: 13pt; }
QLabel#title { font-size: 22pt; font-weight: bold; }
QPushButton { padding: 10px; }
QPushButton#main {
    font-size: 22pt; font-weight: bold; padding: 22px;
    color: white; background: #1f6feb; border: none; border-radius: 10px;
}
QPushButton#main:hover { background: #1a5fd0; }
QPushButton#main:disabled { background: #b8c2d0; }
QPushButton#gear { font-size: 18pt; padding: 2px 8px; border: none; color: #555; }
QPushButton#gear:hover { background: #dde3ec; border-radius: 6px; }
QProgressBar {
    font-size: 15pt; min-height: 38px; text-align: center;
    border: 1px solid #b8c2d0; border-radius: 8px; background: white; color: black;
}
QProgressBar::chunk { background: #7fb0ff; border-radius: 7px; }
"""


def write_log(message: str) -> None:
    """担当者があとで原因を調べるための記録。"""
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {message}\n")
    except OSError:
        pass  # 記録できなくても取り込みは続ける


class Worker(QThread):
    progressed = Signal(int, int, str)
    fraction = Signal(float)
    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, job, parent=None):
        super().__init__(parent)
        self.cancel = Event()
        self._job = job

    def run(self):
        try:
            self.succeeded.emit(self._job(self))
        except core.Cancelled:
            self.failed.emit("")
        except Exception as error:  # スレッド内の例外は画面に出す
            self.failed.emit(str(error) or type(error).__name__)


class MainWindow(QMainWindow):
    def __init__(self, config_path: Path):
        super().__init__()
        self.config_path = config_path
        self.settings: config.Config | None = None
        self.setWindowTitle("写真取り込み")
        self.resize(640, 440)

        self.source: str | mtp.Camera = ""
        self.media = "カード"  # 案内の文に使う
        self.worker: Worker | None = None

        self.title = _label("title")
        self.detail = _label("detail")
        self.progress = QProgressBar()
        self.gear_button = QPushButton("⚙", objectName="gear")
        self.gear_button.setToolTip("設定")
        self.gear_button.clicked.connect(self.open_settings)
        self.main_button = QPushButton("取り込む", objectName="main")
        self.cancel_button = QPushButton("中止する")
        self.open_button = QPushButton("保存した写真を見る")
        self.main_button.clicked.connect(self.start_import)
        self.cancel_button.clicked.connect(self.cancel_work)
        self.open_button.clicked.connect(self.open_destination)

        layout = QVBoxLayout()
        layout.setContentsMargins(32, 12, 32, 24)
        layout.setSpacing(14)
        top = QHBoxLayout()
        top.addStretch(1)
        top.addWidget(self.gear_button)
        layout.addLayout(top)
        layout.addStretch(1)
        layout.addWidget(self.title)
        layout.addWidget(self.detail)
        layout.addStretch(1)
        layout.addWidget(self.progress)
        layout.addWidget(self.main_button)
        layout.addWidget(self.cancel_button)
        layout.addWidget(self.open_button)
        central = QWidget()
        central.setLayout(layout)
        self.setCentralWidget(central)

        self.show_state(
            "写真を取り込みます", "SDカードやカメラをつないで、\n下のボタンを押してください。"
        )
        self.load_settings()

    # ---- 画面の状態 ----

    def show_state(self, title: str, detail: str = ""):
        self.title.setText(title)
        self.detail.setText(detail)
        self.update_buttons()

    def update_buttons(self):
        busy = self.worker is not None
        self.progress.setVisible(busy)
        self.cancel_button.setVisible(busy)
        self.main_button.setVisible(not busy)
        self.gear_button.setVisible(not busy)
        self.open_button.setVisible(
            not busy and bool(self.settings) and self.settings.destination.is_dir()
        )

    # ---- 設定 ----

    def load_settings(self) -> bool:
        """編集がすぐ反映されるように、取り込みのたびに読み直す。"""
        try:
            self.settings = config.load(self.config_path)
        except (OSError, ValueError) as error:
            self.settings = None
            self.problem("設定に誤りがあります", str(error))
            return False
        return True

    def open_settings(self):
        try:
            if not self.config_path.exists():
                self.load_settings()  # 無ければ既定の内容で作られる
            subprocess.Popen(["notepad.exe", str(self.config_path)])
        except OSError as error:
            self.problem("設定を開けません", str(error))

    # ---- 取り込み元を探す ----

    def find_source(self) -> str | mtp.Camera | None:
        """ボタンが押された時点のUSBとカメラを調べる。決められないときは画面に理由を出す。"""
        if self.settings.source:
            return self.settings.source
        usable = [
            d for d in drives.list_drives()
            if (d.has_dcim or (d.removable and self.settings.include_usb_without_dcim))
            and not _on_drive(self.settings.destination, d.root)
        ]
        try:
            cameras = mtp.list_cameras()
        except OSError as error:
            write_log(str(error))
            cameras = []
        # DCIMのあるドライブとカメラを先に。どちらも無ければUSBメモリ
        found = [d for d in usable if d.has_dcim] + cameras or usable
        if len(found) == 1:
            return found[0] if isinstance(found[0], mtp.Camera) else found[0].source
        if found:
            # 削除もあり得るので、どれを取り込むかは勝手に決めない
            names = "、".join(
                d.name if isinstance(d, mtp.Camera) else d.root[:2] for d in found
            )
            self.show_state(
                "SDカードやカメラが\n2つ以上あります",
                f"取り込むものだけをつないで、もう一度押してください。\n({names})",
            )
        else:
            self.show_state(
                "SDカードやカメラが\n見つかりません",
                "つなぎ直して、少し待ってから\nもう一度押してください。\n"
                "(カメラは電源を入れてください)",
            )
        return None

    # ---- スキャン ----

    def start_import(self):
        if self.worker or not self.load_settings():
            return
        source = self.find_source()
        if source is None:
            return
        self.source = source
        camera = isinstance(source, mtp.Camera)
        self.media = "カメラ" if camera else "カード"
        write_log(f"版{__version__} 取り込み元: {source}")
        options = self.settings.options(source)
        anchor = options.destination.anchor
        if anchor and not os.path.isdir(anchor):
            self.problem("写真の保存先が見つかりません", f"保存先: {options.destination}")
            return
        if not camera and not os.path.isdir(source):
            self.problem("取り込み元が見つかりません", f"取り込み元: {source}")
            return
        self.run_worker(
            lambda w: core.scan(options, w.progressed.emit, w.cancel), self.scan_done
        )
        self.show_state("写真を探しています…", self.keep_connected())

    def scan_done(self, items: list[core.Item]):
        options = self.settings.options(self.source)
        new = sum(1 for i in items if not i.duplicate_of)
        done = len(items) - new
        if not new and not (done and options.delete_duplicates):
            detail = f"取り込み済み: {done}件\n" if done else ""
            self.show_state("新しい写真はありません", detail + self.safe_to_remove())
            return
        if options.delete_after_import and self.settings.confirm_delete:
            if not self.confirm_delete(new, done if options.delete_duplicates else 0):
                self.show_state("中止しました", "写真はそのままです。")
                return
        self.run_worker(
            lambda w: core.import_items(
                options, items, w.progressed.emit, w.cancel, on_fraction=w.fraction.emit
            ),
            lambda results: self.import_done(results, len(items)),
        )
        self.show_state("取り込んでいます…", self.keep_connected())

    # ---- 取り込み ----

    def keep_connected(self) -> str:
        if self.media == "カメラ":
            return "カメラの電源やケーブルは、そのままにしてください。"
        return "カードを抜かないでください。"

    def safe_to_remove(self) -> str:
        if self.media == "カメラ":
            return "カメラを外しても大丈夫です。"
        return "カードを抜いても大丈夫です。"

    def confirm_delete(self, new: int, done: int) -> bool:
        lines = []
        if new:
            # カメラは読み出すまで取り込み済みか分からないので、「新しい」とは言わない
            kind = "カメラの写真" if self.media == "カメラ" else "新しい写真"
            lines.append(f"{kind} {new}件を取り込んで、{self.media}から消します。")
        if done:
            lines.append(f"取り込み済みの写真 {done}件も、{self.media}から消します。")
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("確認")
        box.setText(
            "\n".join(lines) + "\n消した写真は、" + self.media + "には戻せません。\n\nよろしいですか?"
        )
        yes = box.addButton("はい", QMessageBox.ButtonRole.YesRole)
        box.setDefaultButton(box.addButton("いいえ", QMessageBox.ButtonRole.NoRole))
        box.exec()
        return box.clickedButton() is yes

    def import_done(self, results: list[core.Result], total: int):
        copied = sum(1 for r in results if r.status == "copied")
        errors = sum(1 for r in results if r.status == "error")
        deleted = sum(1 for r in results if r.deleted)
        for r in results:
            if r.message:
                write_log(f"{r.item.source}: {r.message}")
        write_log(
            f"取り込み {copied}件 / エラー {errors}件 / 削除 {deleted}件 / 対象 {total}件"
        )

        notes = []
        if deleted:
            notes.append(f"{self.media}から{deleted}件を消しました。")
        kept = sum(1 for r in results if r.message and r.status != "error")
        if kept:
            notes.append(f"{kept}件は{self.media}に残しました。")

        if errors:
            self.problem(
                f"{errors}件を取り込めませんでした",
                "\n".join([f"取り込めた写真: {copied}件"] + notes),
            )
            QMessageBox.warning(
                self, "取り込めない写真があります",
                f"{errors}件を取り込めませんでした。\n{ASK_STAFF}",
            )
        elif len(results) < total:
            self.show_state("中止しました", "\n".join([f"取り込んだ写真: {copied}件"] + notes))
        else:
            title = f"{copied}件を\n取り込みました" if copied else "終わりました"
            self.show_state(title, "\n".join(notes + [self.safe_to_remove()]))

    def problem(self, title: str, detail: str):
        write_log(f"{title} / {detail}")
        self.show_state(title, f"{detail}\n{ASK_STAFF}")

    def open_destination(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.settings.destination)))

    # ---- ワーカー ----

    def run_worker(self, job, on_success):
        self.worker = Worker(job, self)
        self.worker.progressed.connect(self.show_progress)
        self.worker.fraction.connect(self.show_fraction)
        self.worker.succeeded.connect(self.work_finished)
        self.worker.succeeded.connect(on_success)
        self.worker.failed.connect(self.work_finished)
        self.worker.failed.connect(self.work_failed)
        self.progress.setRange(0, 0)  # 件数が分かるまでは動き続ける表示
        self.worker.start()

    def work_finished(self, *_):
        # 結果を画面に出す前に、処理中の状態を解除しておく
        self.worker.wait()
        self.worker.deleteLater()
        self.worker = None

    def work_failed(self, message: str):
        if message:
            self.problem("うまくいきませんでした", message)
        else:
            self.show_state("中止しました")

    def show_progress(self, number: int, total: int, name: str):
        if number:
            self.detail.setText(f"{self.keep_connected()}\n{number}件目 / 全{total}件")

    def show_fraction(self, value: float):
        self.progress.setRange(0, 1000)
        self.progress.setValue(int(value * 1000))
        self.progress.setFormat(f"{int(value * 100)}%")

    def cancel_work(self):
        if self.worker:
            self.worker.cancel.set()

    def closeEvent(self, event):
        if self.worker:
            QMessageBox.information(
                self, "処理中です", "終わるまで待つか、「中止する」を押してください。"
            )
            event.ignore()
        else:
            event.accept()


def _label(name: str) -> QLabel:
    label = QLabel(objectName=name)
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    label.setWordWrap(True)
    return label


def _on_drive(path, root: str) -> bool:
    return str(path).upper().startswith(root[:2].upper())


def run_diagnose():
    """実機の情報を書き出して、メモ帳で開く。"""
    report = config.default_path().with_name("診断結果.txt")
    box = QMessageBox(QMessageBox.Icon.Information, "診断", "調べています…\nしばらくお待ちください。")
    box.setStandardButtons(QMessageBox.StandardButton.NoButton)
    box.show()
    QApplication.processEvents()
    try:
        diagnose.run(report)
        subprocess.Popen(["notepad.exe", str(report)])
    except OSError as error:
        box.hide()
        QMessageBox.warning(None, "診断", f"書き出せませんでした。\n{error}")


def main():
    if sys.platform == "win32":
        # ソースから起動してもタスクバーに自分のアイコンが出るようにする
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("PhotoImporter")
    app = QApplication(sys.argv)
    app.setWindowIcon(QIcon(str(Path(__file__).with_name("icon.ico"))))
    app.setStyleSheet(STYLE)
    if "--diagnose" in sys.argv:
        run_diagnose()
        return
    window = MainWindow(config.default_path())
    window.show()
    sys.exit(app.exec())
