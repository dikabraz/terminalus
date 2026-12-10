import os
import shlex
import shutil
import tempfile
import time
from datetime import datetime

from PySide6.QtCore import Qt, QMimeData, QUrl
from PySide6.QtGui import QBrush, QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QGridLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .config import Connection
from .sshutil import async_call, exec_script, exec_scp


def _err_text(err: bytes, out: bytes) -> str:
    text = (err or out).decode(errors="replace").strip()
    return text[-300:] if text else "команда завершилась с ошибкой"


_DIR_COLOR = QColor("#e8c46a")  # жёлто-бежевый, как папки на Windows
_CODE_EXT = {
    "py", "sh", "bash", "js", "ts", "c", "h", "cpp", "hpp", "rb", "go",
    "rs", "java", "pl", "lua", "json", "yaml", "yml", "toml", "ini",
    "cfg", "conf", "md", "sql", "css", "html", "xml",
}
_ARCHIVE_EXT = {
    "zip", "tar", "gz", "bz2", "xz", "zst", "7z", "rar", "tgz", "jar",
}
_IMAGE_EXT = {
    "png", "jpg", "jpeg", "gif", "bmp", "svg", "webp", "ico", "tiff",
}
_DOC_EXT = {"txt", "pdf", "doc", "docx", "odt", "rtf", "xls", "xlsx", "csv"}


def _file_color(name: str, kind: str) -> QColor:
    if kind == "d":
        return _DIR_COLOR
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext in _CODE_EXT:
        return QColor("#a6e3a1")
    if ext in _ARCHIVE_EXT:
        return QColor("#fab387")
    if ext in _IMAGE_EXT:
        return QColor("#cba6f7")
    if ext in _DOC_EXT:
        return QColor("#89b4fa")
    return QColor("#cdd6f4")


def _human_size(size: int) -> str:
    if size < 1024:
        return f"{size} Б"
    v = size / 1024.0
    if v < 1000:
        return f"{v:.0f} КБ"
    v /= 1024.0
    if v < 1000:
        return f"{v:.1f} МБ"
    v /= 1024.0
    return f"{v:.1f} ГБ"


def _safe_local_name(name: str) -> str:
    """Только последний компонент пути: обратный слэш или / из удалённого
    имени не должны стать переходом по каталогам при сохранении локально."""
    base = name.replace(chr(92), "/").rsplit("/", 1)[-1]
    base = base.rstrip(". ")
    if base in ("", ".", ".."):
        base = "download"
    return base


class _RemoteTable(QTableWidget):
    """Источник перетаскивания: при drag наружу скачивает объекты во временный каталог."""

    def __init__(self, fm, parent=None):
        super().__init__(0, 3, parent)
        self._fm = fm

    def mimeData(self, indexes):
        return self._fm._drag_mime_data(indexes)


class FileManagerWidget(QWidget):
    def __init__(self, conn: Connection, parent=None):
        super().__init__(parent)
        self._conn = conn
        self._cwd = None
        self._entries = []
        self._loaded = False
        self._pending_msg = ""
        self._drag_tmp = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)

        top = QHBoxLayout()
        self.path_edit = QLineEdit()
        self.path_edit.setPlaceholderText("Путь на сервере")
        self.path_edit.returnPressed.connect(
            lambda: self.goto(self.path_edit.text())
        )
        top.addWidget(self.path_edit, 1)
        self.up_btn = QPushButton("Вверх")
        self.up_btn.clicked.connect(self._go_up)
        self.refresh_btn = QPushButton("Обновить")
        self.refresh_btn.clicked.connect(
            lambda: self.goto(self._cwd or self.path_edit.text() or "/")
        )
        top.addWidget(self.up_btn)
        top.addWidget(self.refresh_btn)
        layout.addLayout(top)

        self.table = _RemoteTable(self)
        self.table.setHorizontalHeaderLabels(["Имя", "Размер", "Изменён"])
        self.table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setDragDropMode(QAbstractItemView.DragDropMode.DragOnly)
        self.table.setDragEnabled(True)
        self.table.doubleClicked.connect(self._activate)
        header = self.table.horizontalHeader()
        for col in range(3):
            header.setSectionResizeMode(
                col, QHeaderView.ResizeMode.Interactive
            )
        header.setStretchLastSection(False)
        self._col_min = [60, 50, 80]
        self._user_sized = False
        header.sectionMoved.connect(self._mark_user_sized)
        self.table.verticalHeader().setVisible(False)
        layout.addWidget(self.table, 1)

        actions = QGridLayout()
        self.new_btn = QPushButton("Создать файл")
        self.new_btn.clicked.connect(self._new_file)
        self.del_btn = QPushButton("Удалить")
        self.del_btn.clicked.connect(self._delete)
        self.dl_btn = QPushButton("Скачать")
        self.dl_btn.clicked.connect(self._download)
        self.ul_btn = QPushButton("Загрузить")
        self.ul_btn.clicked.connect(self._upload)
        actions.addWidget(self.new_btn, 0, 0)
        actions.addWidget(self.del_btn, 0, 1)
        actions.addWidget(self.dl_btn, 1, 0)
        actions.addWidget(self.ul_btn, 1, 1)
        layout.addLayout(actions)

        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        self.setAcceptDrops(True)
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._cleanup_drag_tmp)

    def _mark_user_sized(self, *_args):
        self._user_sized = True

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_columns()

    def _fit_columns(self):
        header = self.table.horizontalHeader()
        viewport = self.table.viewport().width()
        if viewport <= 0:
            return
        widths = [header.sectionSize(i) for i in range(3)]
        if not self._user_sized:
            widths[0] = max(self._col_min[0], viewport - widths[1] - widths[2])
        excess = sum(widths) - viewport
        for idx in (2, 1, 0):
            if excess <= 0:
                break
            room = widths[idx] - self._col_min[idx]
            if room <= 0:
                continue
            take = min(room, excess)
            widths[idx] -= take
            excess -= take
        for idx in range(3):
            if header.sectionSize(idx) != widths[idx]:
                header.resizeSection(idx, widths[idx])

    def ensure_loaded(self):
        if self._loaded:
            return
        self._loaded = True
        self.status_label.setText("Подключение…")
        async_call(self._fetch_home, self._on_home, self._on_op_error)

    def _fetch_home(self):
        rc, out, err = exec_script(self._conn, 'printf "%s\\n" "$HOME"\n', timeout=10)
        if rc != 0:
            raise RuntimeError(_err_text(err, out) or "не удалось подключиться")
        home = out.decode(errors="replace").strip()
        if not home:
            raise RuntimeError("не удалось определить домашний каталог")
        return home

    def _on_home(self, home):
        self.goto(home)

    def goto(self, path: str):
        path = path.strip() or "/"
        self.path_edit.setText(path)
        self.status_label.setText("Загрузка…")
        async_call(lambda: self._list(path), self._on_list, self._on_op_error)

    def _list(self, path: str):
        script = (
            f"cd -- {shlex.quote(path)} 2>/dev/null || "
            "{ echo 'ERR::не удалось открыть каталог'; exit 2; }\n"
            'printf "CWD::%s\\n" "$(pwd -P)"\n'
            "find . -maxdepth 1 -printf '%y\\t%s\\t%T@\\t%f\\n' 2>/dev/null\n"
        )
        rc, out, err = exec_script(self._conn, script, timeout=20)
        if rc != 0:
            raise RuntimeError(_err_text(err, out))
        cwd = path
        entries = []
        for line in out.decode(errors="replace").splitlines():
            if line.startswith("CWD::"):
                cwd = line[5:] or cwd
                continue
            parts = line.split("\t", 3)
            if len(parts) != 4:
                continue
            kind, size, mtime, name = parts
            if name in (".", ".."):
                continue
            entries.append({
                "kind": kind,
                "size": int(size),
                "mtime": mtime,
                "name": name,
            })
        entries.sort(key=lambda e: (0 if e["kind"] == "d" else 1, e["name"].lower()))
        return cwd, entries

    def _on_list(self, result):
        cwd, entries = result
        self._cwd = cwd
        self.path_edit.setText(cwd)
        self._entries = entries
        self.table.setRowCount(len(entries))
        for row, entry in enumerate(entries):
            name_item = QTableWidgetItem(entry["name"])
            name_item.setForeground(QBrush(_file_color(entry["name"], entry["kind"])))
            if entry["kind"] == "d":
                size_text = "—"
            else:
                size_text = _human_size(entry["size"])
            try:
                mtime_text = datetime.fromtimestamp(
                    float(entry["mtime"])
                ).strftime("%Y-%m-%d %H:%M")
            except (ValueError, OSError, OverflowError):
                mtime_text = ""
            self.table.setItem(row, 0, name_item)
            self.table.setItem(row, 1, QTableWidgetItem(size_text))
            self.table.setItem(row, 2, QTableWidgetItem(mtime_text))
        msg = f"{len(entries)} объект(ов)"
        if self._pending_msg:
            msg = f"{self._pending_msg} — {msg}"
            self._pending_msg = ""
        self.status_label.setText(msg)

    def _on_op_error(self, exc):
        self.status_label.setText(f"Ошибка: {exc}")

    def _selected_entries(self):
        rows = sorted({idx.row() for idx in self.table.selectedIndexes()})
        return [self._entries[r] for r in rows if r < len(self._entries)]

    def _activate(self, index):
        row = index.row()
        if row >= len(self._entries) or not self._cwd:
            return
        entry = self._entries[row]
        path = os.path.join(self._cwd, entry["name"])
        if entry["kind"] == "d":
            self.goto(path)
        else:
            dlg = FileEditorDialog(self._conn, path, self)
            dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            dlg.show()

    def _go_up(self):
        if not self._cwd or self._cwd == "/":
            return
        self.goto(os.path.dirname(self._cwd.rstrip("/")) or "/")

    def _run_script(self, script: str, ok_msg: str):
        def task():
            rc, out, err = exec_script(self._conn, script, timeout=30)
            text = out.decode(errors="replace")
            errors = [ln[5:] for ln in text.splitlines() if ln.startswith("ERR::")]
            if rc != 0 and not errors:
                raise RuntimeError(_err_text(err, out))
            return errors, ok_msg

        def done(result):
            errors, msg = result
            if errors:
                self.status_label.setText("; ".join(errors))
            else:
                self._pending_msg = msg
            if self._cwd:
                self.goto(self._cwd)

        async_call(task, done, self._on_op_error)

    def _new_file(self):
        if not self._cwd:
            return
        name, ok = QInputDialog.getText(self, "Новый файл", "Имя файла:")
        if not ok or not name.strip():
            return
        name = name.strip()
        script = (
            f"cd -- {shlex.quote(self._cwd)} || exit 1\n"
            f"touch -- {shlex.quote(name)} || {{ echo 'ERR::не удалось создать'; exit 1; }}\n"
        )
        self._run_script(script, f"Создан файл {name}")

    def _delete(self):
        entries = self._selected_entries()
        if not entries or not self._cwd:
            return
        listing = "\n".join(
            "- " + e["name"] + ("/" if e["kind"] == "d" else "") for e in entries
        )
        reply = QMessageBox.question(
            self, "Удалить?", f"Удалить выбранные объекты?\n\n{listing}"
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        lines = [f"cd -- {shlex.quote(self._cwd)} || exit 1"]
        for entry in entries:
            q = shlex.quote(entry["name"])
            if entry["kind"] == "d":
                msg = shlex.quote("ERR::" + entry["name"] + ": не удалось удалить")
                lines.append(f"rm -rf -- {q} 2>/dev/null || echo {msg}")
            else:
                lines.append(f"rm -f -- {q}")
        self._run_script("\n".join(lines) + "\n", "Удалено")

    def _download(self):
        entries = [e for e in self._selected_entries() if e["kind"] != "d"]
        if not entries or not self._cwd:
            return
        entry = entries[0]
        default_dir = os.path.join(os.path.expanduser("~"), "Downloads")
        target = QFileDialog.getExistingDirectory(self, "Куда сохранить", default_dir)
        if not target:
            return
        local = os.path.join(target, _safe_local_name(entry["name"]))
        remote = f"{self._conn.target()}:{self._cwd.rstrip('/')}/{entry['name']}"

        def task():
            rc, out, err = exec_scp(self._conn, [remote, local], timeout=300)
            if rc != 0:
                raise RuntimeError(_err_text(err, out))
            return local

        async_call(
            task,
            lambda path: self.status_label.setText(f"Скачано: {path}"),
            self._on_op_error,
        )

    def _upload(self):
        if not self._cwd:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Файл для загрузки")
        if not path:
            return
        remote_dir = f"{self._conn.target()}:{self._cwd}"

        def task():
            rc, out, err = exec_scp(self._conn, [path, remote_dir + "/"], timeout=300)
            if rc != 0:
                raise RuntimeError(_err_text(err, out))

        async_call(task, lambda: self.goto(self._cwd), self._on_op_error)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event):
        md = event.mimeData()
        if md.hasFormat("application/x-terminalus-remote"):
            event.ignore()
            return
        if not self._cwd:
            event.ignore()
            return
        paths = [u.toLocalFile() for u in md.urls()]
        paths = [p for p in paths if p]
        if not paths:
            event.ignore()
            return
        event.acceptProposedAction()
        self._upload_paths(paths)

    def _upload_paths(self, paths):
        remote_dir = f"{self._conn.target()}:{self._cwd.rstrip('/')}/"
        self.status_label.setText(f"Загрузка {len(paths)} объект(ов)…")

        def task():
            errors = []
            for p in paths:
                args = ["-r"] if os.path.isdir(p) else []
                args += [p, remote_dir]
                rc, out, err = exec_scp(self._conn, args, timeout=600)
                if rc != 0:
                    errors.append(f"{os.path.basename(p) or p}: {_err_text(err, out)}")
            return errors

        def done(errors):
            if errors:
                self.status_label.setText("; ".join(errors)[:300])
            else:
                self._pending_msg = "Загружено"
            if self._cwd:
                self.goto(self._cwd)

        async_call(task, done, self._on_op_error)

    def _drag_mime_data(self, indexes):
        rows = sorted({idx.row() for idx in indexes})
        entries = [self._entries[r] for r in rows if r < len(self._entries)]
        md = QMimeData()
        if not entries or not self._cwd:
            return md
        self._cleanup_drag_tmp()
        tmp = tempfile.mkdtemp(prefix="terminalus-drag-")
        self._drag_tmp = tmp
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        urls = []
        try:
            for e in entries:
                remote = f"{self._conn.target()}:{self._cwd.rstrip('/')}/{e['name']}"
                local = os.path.join(tmp, _safe_local_name(e["name"]))
                args = ["-r", remote, local] if e["kind"] == "d" else [remote, local]
                try:
                    rc, _out, _err = exec_scp(self._conn, args, timeout=600)
                except Exception:
                    rc = 1
                if rc == 0:
                    urls.append(QUrl.fromLocalFile(local))
        finally:
            QApplication.restoreOverrideCursor()
        if urls:
            md.setUrls(urls)
            md.setData("application/x-terminalus-remote", b"1")
        return md

    def _cleanup_drag_tmp(self):
        tmp = getattr(self, "_drag_tmp", None)
        if not tmp:
            return
        self._drag_tmp = None
        shutil.rmtree(tmp, ignore_errors=True)


class FileEditorDialog(QDialog):
    def __init__(self, conn: Connection, remote_path: str, parent=None):
        super().__init__(parent)
        self._conn = conn
        self._path = remote_path
        self._binary = False
        self._dirty = False
        self._base_title = os.path.basename(remote_path)
        self.setWindowTitle(self._base_title)
        self.resize(780, 560)

        layout = QVBoxLayout(self)
        self.edit = QPlainTextEdit()
        font = self.edit.font()
        font.setFamily("Monospace")
        font.setStyleHint(font.StyleHint.Monospace)
        self.edit.setFont(font)
        self.edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.edit.textChanged.connect(self._on_changed)
        layout.addWidget(self.edit, 1)

        bottom = QHBoxLayout()
        self.status_label = QLabel("Загрузка…")
        bottom.addWidget(self.status_label, 1)
        self.save_btn = QPushButton("Сохранить")
        self.save_btn.setEnabled(False)
        self.save_btn.clicked.connect(self.save)
        close_btn = QPushButton("Закрыть")
        close_btn.clicked.connect(self.close)
        bottom.addWidget(self.save_btn)
        bottom.addWidget(close_btn)
        layout.addLayout(bottom)

        shortcut = QShortcut(QKeySequence("Ctrl+S"), self)
        shortcut.activated.connect(self.save)

        async_call(self._load, self._on_loaded, self._on_error)

    def _load(self):
        script = f"cat -- {shlex.quote(self._path)}\n"
        rc, out, err = exec_script(self._conn, script, timeout=30)
        if rc != 0:
            raise RuntimeError(_err_text(err, out) or "не удалось прочитать файл")
        if b"\0" in out[:8192]:
            return None
        try:
            return out.decode("utf-8")
        except UnicodeDecodeError:
            raise RuntimeError("файл не в UTF-8, редактирование недоступно")

    def _on_loaded(self, text):
        if text is None:
            self._binary = True
            self.edit.setReadOnly(True)
            self.status_label.setText("Бинарный файл — редактирование недоступно")
            return
        self.edit.blockSignals(True)
        self.edit.setPlainText(text)
        self.edit.blockSignals(False)
        self.status_label.setText(f"Строк: {text.count(chr(10)) + 1}")
        self.save_btn.setEnabled(True)

    def _on_error(self, exc):
        self.edit.setReadOnly(True)
        self.status_label.setText(f"Ошибка: {exc}")

    def _on_changed(self):
        if self._binary:
            return
        self._dirty = True
        self.save_btn.setEnabled(True)
        self.setWindowTitle(f"{self._base_title} *")

    def save(self):
        if self._binary or not self.save_btn.isEnabled():
            return
        self.save_btn.setEnabled(False)
        self.status_label.setText("Сохранение…")
        text = self.edit.toPlainText()

        def task():
            fd, tmp_local = tempfile.mkstemp(prefix="terminalus-", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(text)
                tmp_remote = f"/tmp/.terminalus-{os.getuid()}-{int(time.time() * 1000)}"
                rc, out, err = exec_scp(
                    self._conn,
                    [tmp_local, f"{self._conn.target()}:{tmp_remote}"],
                    timeout=120,
                )
                if rc != 0:
                    raise RuntimeError(_err_text(err, out))
                target = shlex.quote(self._path)
                script = (
                    'm=""\n'
                    f"[ -e {target} ] && m=$(stat -c %a -- {target} 2>/dev/null)\n"
                    f"mv -f -- {shlex.quote(tmp_remote)} {target} || "
                    "{ echo 'ERR::не удалось сохранить'; exit 3; }\n"
                    f'[ -n "$m" ] && chmod "$m" -- {target} || true\n'
                )
                rc, out, err = exec_script(self._conn, script, timeout=30)
                if rc != 0:
                    raise RuntimeError(_err_text(err, out))
            finally:
                try:
                    os.unlink(tmp_local)
                except OSError:
                    pass
            return time.strftime("%H:%M")

        async_call(task, self._on_saved, self._on_save_error)

    def _on_saved(self, when: str):
        self._dirty = False
        self.save_btn.setEnabled(False)
        self.status_label.setText(f"Сохранено в {when}")
        self.setWindowTitle(self._base_title)

    def _on_save_error(self, exc):
        self.save_btn.setEnabled(True)
        self.status_label.setText(f"Ошибка сохранения: {exc}")
        QMessageBox.warning(self, "Ошибка", str(exc))

    def closeEvent(self, event):
        if self._dirty:
            box = QMessageBox(self)
            box.setWindowTitle("Несохранённые изменения")
            box.setText("Файл изменён. Сохранить перед закрытием?")
            save_button = box.addButton(
                "Сохранить", QMessageBox.ButtonRole.AcceptRole
            )
            box.addButton("Не сохранять", QMessageBox.ButtonRole.DestructiveRole)
            box.addButton("Отмена", QMessageBox.ButtonRole.RejectRole)
            box.exec()
            clicked = box.clickedButton()
            if clicked is save_button:
                self.save()
                if self._dirty:
                    event.ignore()
                    return
            elif clicked is not None and clicked.text() == "Не сохранять":
                pass
            else:
                event.ignore()
                return
        super().closeEvent(event)