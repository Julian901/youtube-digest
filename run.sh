#!/bin/bash
# Супервайзер: если прогон упал или часть видео не обработана, продолжает новым процессом.
# Видео независимы, готовые результаты лежат в state.json и transcripts/, поэтому повтор делает только недостающее.
cd "$(dirname "$0")"
ARGS=("$@")
for attempt in 1 2 3 4 5 6; do
  EXTRA=()
  [ "$attempt" = 6 ] && EXTRA=(--allow-incomplete)   # последняя попытка: отправить то, что есть, с пометкой о сбоях
  echo "=== запуск $attempt: $(date '+%F %T')"
  .venv/bin/python digest.py "${ARGS[@]}" "${EXTRA[@]}" && exit 0
  code=$?
  [ "$attempt" = 6 ] && break
  echo "=== прогон завершился с кодом $code, перезапуск через 20 с"; sleep 20
done
echo "=== не получилось за 6 попыток, код $code"
exit "$code"
