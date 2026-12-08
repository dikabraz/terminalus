import sys

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

from .main import MainWindow


def _dark_palette() -> QPalette:
    bg = QColor("#1e1e2e")
    bg_alt = QColor("#262637")
    fg = QColor("#cdd6f4")
    fg_dim = QColor("#a6adc8")
    accent = QColor("#89b4fa")
    highlight = QColor("#45475a")
    button = QColor("#313244")
    disabled = QColor("#6c7086")

    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, bg)
    pal.setColor(QPalette.ColorRole.WindowText, fg)
    pal.setColor(QPalette.ColorRole.Base, bg_alt)
    pal.setColor(QPalette.ColorRole.AlternateBase, bg)
    pal.setColor(QPalette.ColorRole.Text, fg)
    pal.setColor(QPalette.ColorRole.Button, button)
    pal.setColor(QPalette.ColorRole.ButtonText, fg)
    pal.setColor(QPalette.ColorRole.BrightText, fg)
    pal.setColor(QPalette.ColorRole.Highlight, highlight)
    pal.setColor(QPalette.ColorRole.HighlightedText, fg)
    pal.setColor(QPalette.ColorRole.Link, accent)
    pal.setColor(QPalette.ColorRole.PlaceholderText, disabled)
    pal.setColor(QPalette.ColorRole.ToolTipBase, bg_alt)
    pal.setColor(QPalette.ColorRole.ToolTipText, fg)
    pal.setColor(QPalette.ColorRole.Mid, button)
    pal.setColor(QPalette.ColorRole.Midlight, highlight)
    pal.setColor(QPalette.ColorRole.Dark, bg)
    pal.setColor(QPalette.ColorRole.Shadow, bg)
    pal.setColor(QPalette.ColorRole.Light, button)
    return pal


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("Terminalus")
    app.setStyle("Fusion")
    app.setPalette(_dark_palette())
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())