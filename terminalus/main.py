from PySide6.QtCore import QByteArray, Qt, QTimer
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QHBoxLayout,
    QMainWindow,
    QMessageBox,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QToolBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .config import load_config, save_config
from .connections import ConnectionDialog, ConnectionsPanel
from .files import FileManagerWidget
from .sshutil import shutdown_threads
from .status import StatsThread, StatusStrip
from .terminal import TerminalWidget


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Terminalus")
        self.resize(1280, 840)
        self.cfg = load_config()
        self._build_ui()
        self._restore_ui()
        if not (self.cfg.ui or {}).get("splitter"):
            QTimer.singleShot(0, lambda: self.splitter.setSizes([340, 940]))

    def _build_ui(self):
        self.tabs = QTabWidget()
        self.tabs.setTabsClosable(True)
        self.tabs.setMovable(True)
        self.tabs.setDocumentMode(True)
        self.tabs.tabCloseRequested.connect(self._close_tab)
        self.tabs.currentChanged.connect(self._tab_changed)

        self.conn_panel = ConnectionsPanel(self.cfg)
        self.conn_panel.connect_requested.connect(self.open_connection)
        self.conn_panel.changed.connect(self._save_config)

        self.right_stack = QStackedWidget()
        self.right_stack.addWidget(self.conn_panel)

        header = QWidget()
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(4, 4, 4, 0)
        self.btn_servers = QToolButton()
        self.btn_servers.setText("Серверы")
        self.btn_servers.setCheckable(True)
        self.btn_servers.setChecked(True)
        self.btn_servers.clicked.connect(lambda: self._show_right("servers"))
        self.btn_files = QToolButton()
        self.btn_files.setText("Файлы")
        self.btn_files.setCheckable(True)
        self.btn_files.clicked.connect(self._files_clicked)
        header_layout.addWidget(self.btn_servers)
        header_layout.addWidget(self.btn_files)
        header_layout.addStretch(1)

        side_panel = QWidget()
        side_panel.setMinimumWidth(150)
        right_layout = QVBoxLayout(side_panel)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.addWidget(header)
        right_layout.addWidget(self.right_stack, 1)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.addWidget(side_panel)
        self.splitter.addWidget(self.tabs)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 3)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setSizes([340, 940])
        self.setCentralWidget(self.splitter)

        toolbar = QToolBar("Основная")
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, toolbar)
        act_new = QAction("Новое подключение…", self)
        act_new.triggered.connect(self._new_connection)
        act_servers = QAction("Подключения", self)
        act_servers.triggered.connect(lambda: self._show_right("servers"))
        act_font_plus = QAction("Шрифт +", self)
        act_font_plus.setShortcut(QKeySequence("Ctrl+="))
        act_font_plus.triggered.connect(lambda: self._change_font(1))
        act_font_minus = QAction("Шрифт −", self)
        act_font_minus.setShortcut(QKeySequence("Ctrl+-"))
        act_font_minus.triggered.connect(lambda: self._change_font(-1))
        toolbar.addActions([act_new, act_servers, act_font_plus, act_font_minus])

        menu = self.menuBar()
        file_menu = menu.addMenu("Файл")
        act_exit = QAction("Выход", self)
        act_exit.setShortcut(QKeySequence("Ctrl+Q"))
        act_exit.triggered.connect(self.close)
        file_menu.addAction(act_exit)
        view_menu = menu.addMenu("Вид")
        view_menu.addAction(act_font_plus)
        view_menu.addAction(act_font_minus)
        help_menu = menu.addMenu("Справка")
        act_about = QAction("О программе", self)
        act_about.triggered.connect(self._about)
        help_menu.addAction(act_about)

        self.strip = StatusStrip()
        self.setStatusBar(self.strip)
        self.stats = StatsThread(self)
        self.stats.sample.connect(self.strip.update_sample)
        self.stats.start()

    def open_connection(self, conn):
        widget = TerminalWidget(conn, self.cfg.font_size)
        widget.conn = conn
        widget.disconnected.connect(
            lambda reason, w=widget: self._on_disconnected(w, reason)
        )
        widget.files = FileManagerWidget(conn)
        title = conn.alias or conn.target()
        index = self.tabs.addTab(widget, title)
        self.tabs.setCurrentIndex(index)
        widget.setFocus()

    def _on_disconnected(self, widget, reason: str):
        index = self.tabs.indexOf(widget)
        if index >= 0:
            base = widget.conn.alias or widget.conn.target()
            self.tabs.setTabText(index, f"{base} (нет связи)")
            if self.tabs.currentWidget() is widget:
                self.stats.set_connection(None)
                self.strip.update_sample(None)

    def _tab_changed(self, index: int):
        widget = self.tabs.widget(index)
        conn = getattr(widget, "conn", None) if widget is not None else None
        if conn is None:
            self.stats.set_connection(None)
            self._show_right("servers")
            return
        self.stats.set_connection(conn)
        files = getattr(widget, "files", None)
        if files is not None:
            files.ensure_loaded()
            self._show_right("files", files)

    def _show_right(self, kind: str, files=None):
        if kind == "files" and files is not None:
            if self.right_stack.indexOf(files) < 0:
                self.right_stack.addWidget(files)
            self.right_stack.setCurrentWidget(files)
        else:
            self.right_stack.setCurrentWidget(self.conn_panel)
        self.btn_servers.setChecked(kind == "servers")
        self.btn_files.setChecked(kind == "files")

    def _files_clicked(self):
        widget = self.tabs.currentWidget()
        files = getattr(widget, "files", None) if widget is not None else None
        if files is not None:
            self._show_right("files", files)
        else:
            self.btn_files.setChecked(False)
            self.btn_servers.setChecked(True)

    def _close_tab(self, index: int):
        widget = self.tabs.widget(index)
        if widget is not None:
            close_session = getattr(widget, "close_session", None)
            if close_session is not None:
                close_session()
        self.tabs.removeTab(index)
        if self.tabs.count() == 0:
            self.stats.set_connection(None)
            self._show_right("servers")

    def _new_connection(self):
        dlg = ConnectionDialog(parent=self)
        if dlg.exec():
            conn = dlg.connection()
            if not conn.host:
                return
            self.conn_panel.add_connection(conn)
            self.open_connection(conn)

    def _change_font(self, delta: int):
        size = max(6, min(32, self.cfg.font_size + delta))
        if size == self.cfg.font_size:
            return
        self.cfg.font_size = size
        for i in range(self.tabs.count()):
            widget = self.tabs.widget(i)
            setter = getattr(widget, "set_font_size", None)
            if setter is not None:
                setter(size)
        self._save_config()

    def _about(self):
        QMessageBox.about(
            self,
            "Terminalus",
            "Terminalus — SSH-терминал для работы с серверами.\n\n"
            "Вкладки терминалов, панель сохранённых подключений, "
            "файловый менеджер удалённой машины и строка состояния "
            "(ЦП / ОЗУ / диск).\n\n"
            "Горячие клавиши: Ctrl+= / Ctrl+- — размер шрифта терминала, "
            "Ctrl+S — сохранить файл в редакторе.",
        )

    def _save_config(self):
        save_config(self.cfg)

    def _restore_ui(self):
        ui = self.cfg.ui or {}
        geometry = ui.get("geometry")
        if geometry:
            self.restoreGeometry(QByteArray.fromBase64(geometry.encode("ascii")))
        splitter = ui.get("splitter")
        if splitter:
            self.splitter.restoreState(QByteArray.fromBase64(splitter.encode("ascii")))

    def closeEvent(self, event):
        self.stats.stop()
        shutdown_threads()
        for i in range(self.tabs.count()):
            widget = self.tabs.widget(i)
            close_session = getattr(widget, "close_session", None)
            if close_session is not None:
                close_session()
        self.cfg.ui = {
            "geometry": self.saveGeometry().toBase64().data().decode("ascii"),
            "splitter": self.splitter.saveState().toBase64().data().decode("ascii"),
        }
        self._save_config()
        super().closeEvent(event)