import threading

from PySide6.QtCore import QThread, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QStatusBar,
    QWidget,
)

from .sshutil import exec_script

STATS_SCRIPT = """
load=$(cut -d' ' -f1-3 /proc/loadavg 2>/dev/null)
mem=$(awk '/^MemTotal:/{t=$2} /^MemAvailable:/{a=$2} END{printf "%d %d", t+0, a+0}' /proc/meminfo 2>/dev/null)
cpu=$(head -1 /proc/stat 2>/dev/null)
disk=$(df -P -k / 2>/dev/null | awk 'NR==2{printf "%d %d", $2, $3}')
cores=$(nproc 2>/dev/null)
up=$(cut -d' ' -f1 /proc/uptime 2>/dev/null)
printf 'LOAD %s\\nMEM %s\\nCPU %s\\nDISK %s\\nCORES %s\\nUP %s\\n' "$load" "$mem" "$cpu" "$disk" "$cores" "$up"
"""


def _fmt_kb(kb: float) -> str:
    v = kb / 1024.0
    if v < 1000:
        return f"{v:.0f} МБ"
    v /= 1024.0
    if v < 1000:
        return f"{v:.1f} ГБ"
    v /= 1024.0
    return f"{v:.1f} ТБ"


def _fmt_uptime(seconds: float) -> str:
    d = int(seconds // 86400)
    h = int(seconds % 86400 // 3600)
    m = int(seconds % 3600 // 60)
    if d:
        return f"{d} дн {h} ч"
    if h:
        return f"{h} ч {m} мин"
    return f"{m} мин"


_BAR_QSS = (
    "QProgressBar {"
    " border: 1px solid #45475a;"
    " border-radius: 3px;"
    " background: #313244; }"
    " QProgressBar::chunk {"
    " background-color: %s; }"
    " QProgressBar::chunk {"
    " border-radius: 2px; }"
)


def _load_color(pct: float) -> QColor:
    """Зелёный на малой загрузке, красный на большой, промежуточная шкала."""
    pct = max(0.0, min(100.0, pct))
    if pct <= 10.0:
        t = 0.0
    elif pct >= 80.0:
        t = 1.0
    else:
        t = (pct - 10.0) / 70.0
    hue = 120.0 * (1.0 - t)  # 120° зелёный -> 0° красный
    return QColor.fromHsvF(hue / 360.0, 0.72, 0.90)


def parse_stats(text: str, prev_cpu):
    fields = {}
    for line in text.splitlines():
        key, _, value = line.partition(" ")
        fields[key] = value.strip()

    sample = {"error": False}
    try:
        sample["load"] = [float(x) for x in fields["LOAD"].split()[:3]]
    except (KeyError, ValueError):
        sample["load"] = None
    try:
        total, avail = (int(x) for x in fields["MEM"].split()[:2])
        sample["mem"] = (total, avail)
    except (KeyError, ValueError):
        sample["mem"] = None
    cpu_prev = None
    try:
        vals = [int(x) for x in fields["CPU"].split()[1:9]]
        total = sum(vals)
        idle = vals[3] + vals[4]
        pct = None
        if prev_cpu is not None:
            dt = total - prev_cpu[0]
            di = idle - prev_cpu[1]
            if dt > 0:
                pct = max(0.0, min(100.0, 100.0 * (dt - di) / dt))
        sample["cpu"] = pct
        cpu_prev = (total, idle)
    except (KeyError, ValueError, IndexError):
        sample["cpu"] = None
    try:
        disk_total, disk_used = (int(x) for x in fields["DISK"].split()[:2])
        sample["disk"] = (disk_total, disk_used)
    except (KeyError, ValueError):
        sample["disk"] = None
    try:
        sample["cores"] = int(fields["CORES"])
    except (KeyError, ValueError):
        sample["cores"] = None
    try:
        sample["uptime"] = float(fields["UP"])
    except (KeyError, ValueError):
        sample["uptime"] = None
    return sample, cpu_prev


class StatsThread(QThread):
    sample = Signal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._conn = None
        self._stop = threading.Event()
        self._prev_cpu = None

    def set_connection(self, conn):
        self._conn = conn

    def stop(self):
        self._stop.set()
        self.wait(3000)

    def run(self):
        while not self._stop.is_set():
            conn = self._conn
            if conn is not None and conn.host:
                host = conn.alias or conn.target()
                try:
                    rc, out, _err = exec_script(conn, STATS_SCRIPT, timeout=10)
                    if rc == 0:
                        sample, self._prev_cpu = parse_stats(
                            out.decode(errors="replace"), self._prev_cpu
                        )
                        sample["host"] = host
                        self.sample.emit(sample)
                    else:
                        self._prev_cpu = None
                        self.sample.emit({"error": True, "host": host})
                except Exception:  # noqa: BLE001
                    self.sample.emit({"error": True, "host": host})
            else:
                self._prev_cpu = None
                self.sample.emit(None)
            self._stop.wait(3.0)


class StatusStrip(QStatusBar):
    def __init__(self, parent=None):
        super().__init__(parent)
        inner = QWidget()
        self.addWidget(inner)
        layout = QHBoxLayout(inner)
        layout.setContentsMargins(8, 2, 8, 2)
        layout.setSpacing(8)

        self.host_label = QLabel("нет подключения")
        layout.addWidget(self.host_label)
        layout.addWidget(self._separator())

        self.cpu_bar = self._bar()
        self.cpu_text = QLabel("—")
        layout.addWidget(QLabel("ЦП"))
        layout.addWidget(self.cpu_bar)
        layout.addWidget(self.cpu_text)
        layout.addWidget(self._separator())

        self.ram_bar = self._bar()
        self.ram_text = QLabel("—")
        layout.addWidget(QLabel("ОЗУ"))
        layout.addWidget(self.ram_bar)
        layout.addWidget(self.ram_text)
        layout.addWidget(self._separator())

        self.disk_bar = self._bar()
        self.disk_text = QLabel("—")
        layout.addWidget(QLabel("Диск /"))
        layout.addWidget(self.disk_bar)
        layout.addWidget(self.disk_text)
        layout.addWidget(self._separator())

        self.load_text = QLabel("загрузка: —")
        layout.addWidget(self.load_text)
        layout.addStretch(1)

    def _bar(self) -> QProgressBar:
        bar = QProgressBar()
        bar.setFixedWidth(72)
        bar.setMaximumHeight(12)
        bar.setTextVisible(False)
        bar.setRange(0, 100)
        bar.setStyleSheet(_BAR_QSS % "#a6e3a1")
        return bar

    def _set_bar(self, bar: QProgressBar, pct: float):
        pct = max(0.0, min(100.0, pct))
        bar.setValue(int(round(pct)))
        bar.setStyleSheet(_BAR_QSS % _load_color(pct).name())

    def _separator(self) -> QFrame:
        line = QFrame()
        line.setFrameShape(QFrame.Shape.VLine)
        line.setFrameShadow(QFrame.Shadow.Sunken)
        line.setMaximumHeight(16)
        return line

    def _reset(self):
        for bar in (self.cpu_bar, self.ram_bar, self.disk_bar):
            self._set_bar(bar, 0)
        self.cpu_text.setText("—")
        self.ram_text.setText("—")
        self.disk_text.setText("—")
        self.load_text.setText("загрузка: —")

    def update_sample(self, sample):
        if sample is None:
            self.host_label.setText("нет подключения")
            self._reset()
            self.setToolTip("")
            return
        host = sample.get("host", "")
        if sample.get("error"):
            self.host_label.setText(f"{host}: ошибка опроса")
            self._reset()
            self.setToolTip("")
            return

        self.host_label.setText(host)

        cpu = sample.get("cpu")
        if cpu is None:
            self._set_bar(self.cpu_bar, 0)
            self.cpu_text.setText("—")
        else:
            self._set_bar(self.cpu_bar, cpu)
            self.cpu_text.setText(f"{cpu:.0f}%")

        mem = sample.get("mem")
        if mem:
            total, avail = mem
            used = max(0, total - avail)
            pct = 100.0 * used / total if total else 0.0
            self._set_bar(self.ram_bar, pct)
            self.ram_text.setText(f"{_fmt_kb(used)} / {_fmt_kb(total)} ({pct:.0f}%)")

        disk = sample.get("disk")
        if disk:
            total, used = disk
            pct = 100.0 * used / total if total else 0.0
            self._set_bar(self.disk_bar, pct)
            self.disk_text.setText(f"{_fmt_kb(used)} / {_fmt_kb(total)} ({pct:.0f}%)")

        load = sample.get("load")
        if load:
            self.load_text.setText(
                "загрузка: " + " ".join(f"{x:.2f}" for x in load)
            )
        else:
            self.load_text.setText("загрузка: —")

        tips = []
        if sample.get("cores"):
            tips.append(f"Ядер: {sample['cores']}")
        if mem:
            tips.append(f"Доступно ОЗУ: {_fmt_kb(mem[1])}")
        if sample.get("uptime") is not None:
            tips.append(f"Аптайм: {_fmt_uptime(sample['uptime'])}")
        self.setToolTip("\n".join(tips))