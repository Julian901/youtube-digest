#!/bin/bash
# Запуск из меню приложений: период с последнего запуска до сейчас. Второй экземпляр не стартует.
if systemctl --user is-active --quiet yt-digest.service; then
  notify-send "YouTube-дайджест" "Уже работает, смотри иконку в трее" 2>/dev/null
else
  systemctl --user start yt-digest.service && notify-send "YouTube-дайджест" "Запущен. Прогресс в трее, отчёт придёт в Telegram" 2>/dev/null
fi
