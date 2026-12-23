#!/usr/bin/python3
"""Иконка в трее: прогресс дайджеста (читает status.json) и кнопка «Завершить»."""
import gi, json, os, signal, sys, time
from pathlib import Path
gi.require_version("Gtk", "3.0"); gi.require_version("AyatanaAppIndicator3", "0.1")
from gi.repository import Gtk, GLib, AyatanaAppIndicator3 as AI

HERE = Path(__file__).resolve().parent
STATUS = HERE / "status.json"
ind = AI.Indicator.new("youtube-digest", str(HERE / "icon.svg"), AI.IndicatorCategory.APPLICATION_STATUS)
ind.set_status(AI.IndicatorStatus.ACTIVE); ind.set_title("YouTube-дайджест")
menu = Gtk.Menu()
def item(text, cb=None):
    i = Gtk.MenuItem(label=text)
    if cb: i.connect("activate", cb)
    else: i.set_sensitive(False)
    menu.append(i); return i
l_title = item("YouTube-дайджест"); l_texts = item("…"); l_an = item("…"); l_phase = item("…"); menu.append(Gtk.SeparatorMenuItem())
def alive(pid):
    try: os.kill(pid, 0); return True
    except OSError: return False
def stop(_):
    try:
        pid = json.loads(STATUS.read_text())["pid"]
        os.killpg(os.getpgid(pid), signal.SIGTERM)   # сам дайджест + llama-server + yt-dlp
    except Exception: pass
    l_phase.set_label("Завершаю…")
item("Завершить", stop)
menu.show_all(); ind.set_menu(menu)
gone_since = [None]
def refresh():
    try: s = json.loads(STATUS.read_text())
    except Exception: return True
    if alive(s["pid"]):
        gone_since[0] = None
        l_texts.set_label(f"Тексты получены: {s['texts']}/{s['total']}")
        l_an.set_label(f"Проанализировано: {s['analysed']}/{s['total']}")
        l_phase.set_label(s["phase"])
        ind.set_label(f"{s['analysed'] if s['phase'].startswith('Этап 2') else s['texts']}/{s['total']}", "000/000")
    else:
        gone_since[0] = gone_since[0] or time.time()
        l_texts.set_label(f"Тексты получены: {s['texts']}/{s['total']}"); l_an.set_label(f"Проанализировано: {s['analysed']}/{s['total']}"); l_phase.set_label("Программа не работает")
        if time.time() - gone_since[0] > 20: Gtk.main_quit()
    return True
GLib.timeout_add_seconds(2, refresh); refresh()
signal.signal(signal.SIGINT, signal.SIG_DFL)
Gtk.main()
