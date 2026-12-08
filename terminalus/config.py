import json
import os
from dataclasses import asdict, dataclass, field

CONFIG_DIR = os.path.join(os.path.expanduser("~"), ".config", "terminalus")
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")


@dataclass
class Connection:
    alias: str = ""
    host: str = ""
    port: int = 22
    user: str = ""
    auth: str = "auto"
    password: str = ""
    key: str = ""

    def target(self) -> str:
        return f"{self.user}@{self.host}" if self.user else self.host

    def label(self) -> str:
        name = self.alias or self.target()
        host = self.target()
        if self.port != 22:
            host = f"{host}:{self.port}"
        if self.auth == "password" and self.password:
            how = "пароль"
        elif self.auth == "key" and self.key:
            how = f"ключ {os.path.basename(self.key)}"
        else:
            how = "авто"
        return f"{name} — {host} ({how})"


@dataclass
class Config:
    connections: list = field(default_factory=list)
    font_size: int = 10
    ui: dict = field(default_factory=dict)


_CONNECTION_FIELDS = set(Connection.__dataclass_fields__)


def load_config() -> Config:
    cfg = Config()
    try:
        with open(CONFIG_PATH, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return cfg
    for item in data.get("connections", []):
        if not isinstance(item, dict):
            continue
        kwargs = {k: v for k, v in item.items() if k in _CONNECTION_FIELDS}
        try:
            cfg.connections.append(Connection(**kwargs))
        except TypeError:
            continue
    try:
        cfg.font_size = int(data.get("font_size", 10))
    except (TypeError, ValueError):
        pass
    ui = data.get("ui")
    if isinstance(ui, dict):
        cfg.ui = ui
    return cfg


def save_config(cfg: Config) -> None:
    os.makedirs(CONFIG_DIR, exist_ok=True)
    os.chmod(CONFIG_DIR, 0o700)
    data = {
        "connections": [asdict(c) for c in cfg.connections],
        "font_size": cfg.font_size,
        "ui": cfg.ui,
    }
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, CONFIG_PATH)