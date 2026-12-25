#!/bin/bash
# Установка: venv, зависимости, юниты systemd (понедельник 08:00), ярлык в меню приложений.
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"
python3 -m venv .venv
.venv/bin/pip install -U pip
.venv/bin/pip install -r requirements.txt
chmod +x run.sh start.sh
mkdir -p ~/.config/systemd/user ~/.local/share/applications
sed "s|@DIR@|$DIR|g" systemd/yt-digest.service > ~/.config/systemd/user/yt-digest.service
cp systemd/yt-digest.timer ~/.config/systemd/user/
cat > ~/.local/share/applications/youtube-digest.desktop <<EOF
[Desktop Entry]
Version=1.0
Type=Application
Name=YouTube-дайджест
Comment=Собрать отчёт по новым роликам за период с последнего запуска
Exec="$DIR/start.sh"
Icon=$DIR/icon.svg
Terminal=false
Categories=Utility;
Keywords=youtube;digest;дайджест;ютуб;отчёт;
EOF
systemctl --user daemon-reload
systemctl --user enable --now yt-digest.timer
echo "Готово. Заполни .env (см. .env.example) и запусти «YouTube-дайджест» из меню приложений."
