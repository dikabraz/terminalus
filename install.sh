#!/usr/bin/env bash
# Сборка и установка Terminalus в систему (Arch Linux).
# Собирает пакет через makepkg из packaging/ и ставит его через pacman -U.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT/packaging"

echo "==> Сборка пакета (makepkg)"
makepkg -sf

pkg="$(ls -t terminalus-*-any.pkg.tar.zst 2>/dev/null | head -1)"
if [[ -z "$pkg" ]]; then
    echo "==> Ошибка: собранный пакет не найден" >&2
    exit 1
fi

echo "==> Установка $pkg"
sudo pacman -U --noconfirm "$pkg"

echo "==> Готово. Запуск: terminalus"