import os

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .config import Connection, Config


class ConnectionDialog(QDialog):
    def __init__(self, conn: Connection | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Изменение подключения" if conn else "Новое подключение")
        self.setMinimumWidth(440)

        form = QFormLayout(self)
        self.alias_edit = QLineEdit(conn.alias if conn else "")
        self.host_edit = QLineEdit(conn.host if conn else "")
        self.host_edit.setPlaceholderText("хост или алиас из ~/.ssh/config")
        self.port_spin = QSpinBox()
        self.port_spin.setRange(1, 65535)
        self.port_spin.setValue(conn.port if conn else 22)
        self.user_edit = QLineEdit(conn.user if conn else "")
        self.auth_box = QComboBox()
        self.auth_box.addItems([
            "Авто (ключи, агент, ~/.ssh/config)",
            "Пароль",
            "Ключ",
        ])
        self.auth_box.setCurrentIndex({"auto": 0, "password": 1, "key": 2}.get(
            conn.auth if conn else "auto", 0
        ))
        self.password_edit = QLineEdit(conn.password if conn else "")
        self.password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit = QLineEdit(conn.key if conn else "")
        self.browse_btn = QPushButton("Обзор…")
        self.browse_btn.clicked.connect(self._browse_key)
        key_row = QHBoxLayout()
        key_row.setContentsMargins(0, 0, 0, 0)
        key_row.addWidget(self.key_edit, 1)
        key_row.addWidget(self.browse_btn)
        key_widget = QWidget()
        key_widget.setLayout(key_row)

        form.addRow("Псевдоним:", self.alias_edit)
        form.addRow("Хост:", self.host_edit)
        form.addRow("Порт:", self.port_spin)
        form.addRow("Пользователь:", self.user_edit)
        form.addRow("Аутентификация:", self.auth_box)
        form.addRow("Пароль:", self.password_edit)
        form.addRow("Ключ:", key_widget)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

        self.auth_box.currentIndexChanged.connect(self._update_auth_fields)
        self._update_auth_fields()

    def _update_auth_fields(self):
        idx = self.auth_box.currentIndex()
        self.password_edit.setEnabled(idx == 1)
        self.key_edit.setEnabled(idx == 2)
        self.browse_btn.setEnabled(idx == 2)

    def _browse_key(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Выберите ключ", os.path.expanduser("~/.ssh")
        )
        if path:
            self.key_edit.setText(path)

    def connection(self) -> Connection:
        idx = self.auth_box.currentIndex()
        auth = ("auto", "password", "key")[idx]
        return Connection(
            alias=self.alias_edit.text().strip(),
            host=self.host_edit.text().strip(),
            port=self.port_spin.value(),
            user=self.user_edit.text().strip(),
            auth=auth,
            password=self.password_edit.text() if auth == "password" else "",
            key=self.key_edit.text().strip() if auth == "key" else "",
        )


class ConnectionsPanel(QWidget):
    connect_requested = Signal(object)
    changed = Signal()

    def __init__(self, cfg: Config, parent=None):
        super().__init__(parent)
        self._cfg = cfg

        layout = QVBoxLayout(self)
        hint = QLabel("Двойной клик по серверу — открыть терминал")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.list_widget = QListWidget()
        self.list_widget.itemDoubleClicked.connect(self._connect_item)
        self.list_widget.itemSelectionChanged.connect(self._update_buttons)
        layout.addWidget(self.list_widget, 1)

        grid = QGridLayout()
        self.connect_btn = QPushButton("Подключить")
        self.connect_btn.clicked.connect(self._connect_selected)
        self.add_btn = QPushButton("Добавить…")
        self.add_btn.clicked.connect(self._add)
        self.edit_btn = QPushButton("Изменить…")
        self.edit_btn.clicked.connect(self._edit)
        self.remove_btn = QPushButton("Удалить")
        self.remove_btn.clicked.connect(self._remove)
        grid.addWidget(self.connect_btn, 0, 0)
        grid.addWidget(self.add_btn, 0, 1)
        grid.addWidget(self.edit_btn, 1, 0)
        grid.addWidget(self.remove_btn, 1, 1)
        layout.addLayout(grid)

        self._refresh()

    def add_connection(self, conn: Connection):
        self._cfg.connections.append(conn)
        self._refresh()
        self.changed.emit()

    def _refresh(self):
        self.list_widget.clear()
        for conn in self._cfg.connections:
            item = QListWidgetItem(conn.label())
            item.setData(Qt.ItemDataRole.UserRole, conn)
            self.list_widget.addItem(item)
        self._update_buttons()

    def _current(self) -> Connection | None:
        item = self.list_widget.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def _update_buttons(self):
        has = self._current() is not None
        self.connect_btn.setEnabled(has)
        self.edit_btn.setEnabled(has)
        self.remove_btn.setEnabled(has)

    def _connect_item(self, item: QListWidgetItem):
        conn = item.data(Qt.ItemDataRole.UserRole)
        if conn is not None:
            self.connect_requested.emit(conn)

    def _connect_selected(self):
        conn = self._current()
        if conn is not None:
            self.connect_requested.emit(conn)

    def _add(self):
        dlg = ConnectionDialog(parent=self)
        if dlg.exec():
            conn = dlg.connection()
            if conn.host:
                self.add_connection(conn)

    def _edit(self):
        conn = self._current()
        if conn is None:
            return
        dlg = ConnectionDialog(conn, self)
        if dlg.exec():
            updated = dlg.connection()
            if not updated.host:
                return
            idx = self._cfg.connections.index(conn)
            self._cfg.connections[idx] = updated
            self._refresh()
            self.changed.emit()

    def _remove(self):
        conn = self._current()
        if conn is None:
            return
        reply = QMessageBox.question(
            self, "Удалить подключение?", f"Удалить «{conn.label()}»?"
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._cfg.connections.remove(conn)
            self._refresh()
            self.changed.emit()