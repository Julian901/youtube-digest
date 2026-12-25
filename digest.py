#!/usr/bin/env python3
"""Утренний отчёт по YouTube: RSS -> субтитры -> Qwen (резюме+фильтр) -> Telegram + markdown.

  digest.py --days 7          отчёт за 7 дней (по умолчанию 1)
  digest.py --no-send         только файл, без Telegram
  digest.py --check-channels  дата последнего видео по каждому каналу
"""
import glob
import argparse, datetime as dt, fcntl, html, json, os, re, signal, subprocess, sys, time, urllib.request, urllib.error
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
if "DIGEST_REEXEC" not in os.environ:  # CUDA-библиотеки из venv нужны до загрузки ctranslate2
    libs = glob.glob(str(HERE / ".venv/lib/python3*/site-packages/nvidia/*/lib"))
    os.environ["DIGEST_REEXEC"] = "1"
    os.environ["LD_LIBRARY_PATH"] = ":".join(libs + [os.environ.get("LD_LIBRARY_PATH", "")])
    os.execv(sys.executable, [sys.executable, *sys.argv])
LOCAL_AI = Path.home() / ".local/share/local-code-ai"
LLM = "http://127.0.0.1:18742"
NS = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015",
      "m": "http://search.yahoo.com/mrss/"}
CATS = {"clients": "1) Клиенты и заработок фрилансера", "directions": "1б) Новые направления заработка с ИИ",
        "local_models": "2) Бесплатные модели vs твой стек", "token_optimization": "3) Токены vs claude-token-saver", "other": "Прочее"}
VERDICT = {"already_tested_rejected": "❌ уже проверено у тебя, не работает",
           "already_used": "✅ уже применяется у тебя",
           "new_worth_testing": "🧪 новое, есть замеры — стоит проверить",
           "new_unproven": "⚠️ новое, но без замеров качества/экономии"}
TERM = {"type": "object", "additionalProperties": False, "required": ["name", "what", "price"],
        "properties": {"name": {"type": "string"}, "what": {"type": "string"}, "price": {"type": "string"}}}
SCHEMA = {"type": "object", "additionalProperties": False,
 "required": ["relevance", "category", "topic", "evidence", "summary", "key_points", "terms", "stack_comparison", "token_saver_verdict", "reader_note"],
 "properties": {
  "relevance": {"type": "integer", "minimum": 0, "maximum": 10},
  "category": {"type": "string", "enum": list(CATS)},
  "topic": {"type": "string"},
  "evidence": {"type": "string", "enum": ["measured", "claims_only", "n/a"]},
  "summary": {"type": "string"},
  "key_points": {"type": "array", "items": {"type": "string"}, "maxItems": 4},
  "terms": {"type": "array", "items": TERM, "maxItems": 6},
  "stack_comparison": {"type": "string"},
  "token_saver_verdict": {"type": "string", "enum": [*VERDICT, "n/a"]},
  "reader_note": {"type": "string"}}}

def get(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "en"})
    return urllib.request.urlopen(req, timeout=timeout).read()

def load_env():
    env = dict(os.environ)
    f = HERE / ".env"
    if f.exists():
        for l in f.read_text().splitlines():
            if "=" in l and not l.lstrip().startswith("#"):
                k, v = l.split("=", 1); env.setdefault(k.strip(), v.strip().strip('"\''))
    return env

def write_json(path, data):
    """Запись через временный файл: кнопка «Завершить» может прервать процесс посреди записи, а битый state.json ломает все следующие запуски."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False))
    tmp.replace(path)

# ---------- статус для иконки в трее ----------
STATUS = HERE / "status.json"
def set_status(phase, texts, analysed, total):
    write_json(STATUS, {"pid": os.getpid(), "phase": phase, "texts": texts, "analysed": analysed, "total": total})

def start_tray():
    if subprocess.run(["pgrep", "-f", str(HERE / "tray.py")], capture_output=True).returncode == 0: return
    env = dict(os.environ); env.setdefault("DISPLAY", ":0")
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path=/run/user/{os.getuid()}/bus")
    subprocess.Popen(["/usr/bin/python3", str(HERE / "tray.py")], env=env, start_new_session=True,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

# ---------- RSS ----------
def fetch_feed(ch):
    for attempt in range(3):   # RSS YouTube иногда отдаёт разовые 404/500
        try:
            root = ET.fromstring(get(f"https://www.youtube.com/feeds/videos.xml?channel_id={ch['id']}")); break
        except Exception as e:
            err = e
            if attempt < 2: time.sleep(3 * (attempt + 1))
    else:
        print(f"  RSS fail {ch['handle']}: {err}", file=sys.stderr); return None
    name = root.findtext("a:title", namespaces=NS)
    vids = []
    for e in root.findall("a:entry", NS):
        vids.append({"id": e.findtext("yt:videoId", namespaces=NS), "title": e.findtext("a:title", namespaces=NS),
                     "published": dt.datetime.fromisoformat(e.findtext("a:published", namespaces=NS)),
                     "channel": name, "handle": ch["handle"], "extra": ch.get("extra", False),
                     "url": e.find("a:link", NS).get("href"),
                     "description": (e.findtext("m:group/m:description", namespaces=NS) or "")[:1500]})
    return vids

# ---------- субтитры ----------
def transcript(vid):
    from youtube_transcript_api import YouTubeTranscriptApi
    api = YouTubeTranscriptApi()
    tl = api.list(vid)
    cands = list(tl)
    cands.sort(key=lambda t: (t.is_generated, t.language_code not in ("en", "ru")))
    t = cands[0].fetch()
    return " ".join(s.text.replace("\n", " ") for s in t.snippets), cands[0].language_code

API_BLOCKED = YT_BLOCKED = False  # после первого IP-блока этот путь больше не дёргаем
NODE = LOCAL_AI / "node/bin/node"
_whisper = None

def _die_with_parent():
    import ctypes; ctypes.CDLL("libc.so.6").prctl(1, signal.SIGTERM)   # PR_SET_PDEATHSIG: дочерний процесс не переживёт родителя

def run(cmd, timeout):
    """Любой внешний процесс: с таймаутом и смертью вместе с родителем, чтобы ничего не висело."""
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, preexec_fn=_die_with_parent)

def transcript_ytdlp(vid):
    """Субтитры через yt-dlp с cookies из Firefox пользователя."""
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        r = run([str(HERE / ".venv/bin/yt-dlp"), "--skip-download", "--write-subs", "--write-auto-subs",
            "--sub-langs", "en.*,ru.*,en,ru", "--sub-format", "json3", "--cookies-from-browser", "firefox",
            "--no-warnings", "--ignore-no-formats-error", "-o", f"{d}/%(id)s", f"https://www.youtube.com/watch?v={vid}"], 180)
        files = sorted(Path(d).glob("*.json3"), key=lambda f: (".en" not in f.name, f.name))
        if not files: raise RuntimeError("yt-dlp subs: " + (r.stderr or r.stdout)[-200:].replace("\n", " "))
        ev = json.loads(files[0].read_text())["events"]
        text = " ".join("".join(x.get("utf8", "") for x in e.get("segs", [])).replace("\n", " ") for e in ev if e.get("segs"))
        return re.sub(r"\s+", " ", text).strip(), files[0].name.split(".")[-2]

def transcript_whisper(vid):
    """Звук через yt-dlp (cookies Firefox) -> локальный Whisper large-v3-turbo на GPU."""
    global _whisper
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        r = run([str(HERE / ".venv/bin/yt-dlp"), "--js-runtimes", f"node:{NODE}", "--remote-components", "ejs:github",
            "--cookies-from-browser", "firefox", "-f", "bestaudio", "--no-warnings", "--no-progress",
            "-o", f"{d}/a.%(ext)s", f"https://www.youtube.com/watch?v={vid}"], 900)
        files = list(Path(d).glob("a.*"))
        if not files: raise RuntimeError("yt-dlp audio: " + (r.stderr or r.stdout)[-200:].replace("\n", " "))
        if _whisper is None:
            from faster_whisper import WhisperModel
            _whisper = WhisperModel("large-v3-turbo", device="cuda", compute_type="float16")
        # длинные ролики режем на куски по 20 мин: целиком 7-часовая запись раздувает RAM до OOM
        run(["ffmpeg", "-v", "error", "-i", str(files[0]), "-f", "segment", "-segment_time", "1200", "-c", "copy", f"{d}/s%04d{files[0].suffix}"], 900)
        parts = sorted(Path(d).glob("s*" + files[0].suffix)) or [files[0]]
        out, lang = [], None
        for part in parts:
            segs, info = _whisper.transcribe(str(part), vad_filter=True, condition_on_previous_text=False)
            out.append(" ".join(x.text.strip() for x in segs)); lang = lang or info.language
        return " ".join(out), lang

def release_whisper():
    global _whisper
    _whisper = None
    import gc; gc.collect()

def get_text(vid):
    """Возвращает (текст, язык, источник). API -> yt-dlp субтитры -> Whisper."""
    global API_BLOCKED, YT_BLOCKED
    if not API_BLOCKED:
        time.sleep(2)
        try: return (*transcript(vid), "api")
        except Exception as e:
            if type(e).__name__ in ("IpBlocked", "RequestBlocked"):
                API_BLOCKED = True; print("  API субтитров заблокирован по IP -> yt-dlp + cookies Firefox", flush=True)
            elif type(e).__name__ not in ("TranscriptsDisabled", "NoTranscriptFound"):
                print(f"  API субтитров: {type(e).__name__} -> пробую yt-dlp", flush=True)
    if not YT_BLOCKED:
        try: return (*transcript_ytdlp(vid), "ytdlp")
        except Exception as e:   # нет субтитров, таймаут, битый json3: остаётся Whisper
            if "429" in str(e): YT_BLOCKED = True; print("  субтитры yt-dlp: 429 -> дальше только Whisper", flush=True)
    return (*transcript_whisper(vid), "whisper")

# ---------- Qwen ----------
def llm_up():
    try: return json.loads(get(LLM + "/health", 3)).get("status") == "ok"
    except Exception: return False

MIN_CTX = 60_000   # промпт с куском CHUNK рассчитан на контекст 64k
def llm_ctx():
    try: return json.loads(get(LLM + "/props", 5))["default_generation_settings"]["n_ctx"]
    except Exception: return None   # старый сервер без /props: считаем, что контекста хватает

class Server:
    """Использует уже работающий llama-server, иначе поднимает свой тем же профилем qwen4 и гасит в конце."""
    proc = lock = None
    def __enter__(self):
        for _ in range(40):   # на том же порту может висеть облегчённый Qwen от prompt_gate (16k): он сам гаснет через 10 минут простоя
            if not llm_up(): break
            if (llm_ctx() or MIN_CTX) >= MIN_CTX: return self
            st = json.loads(STATUS.read_text()); set_status("Жду: запущен Qwen с малым контекстом", st["texts"], st["analysed"], st["total"]); time.sleep(30)
        else: sys.exit(f"Порт {LLM} занят моделью с контекстом меньше {MIN_CTX}: останови её и запусти снова.")
        sys.path.insert(0, str(LOCAL_AI)); import launch
        self.lock = open(LOCAL_AI / "agent.lock", "a+")
        for _ in range(240):   # другой локальный агент (например окно Glimmer) держит модель: ждём до 2 часов, а не падаем
            try: fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB); break
            except BlockingIOError:
                st = json.loads(STATUS.read_text()); set_status("Жду: закрой окно локального агента", st["texts"], st["analysed"], st["total"]); time.sleep(30)
        else: sys.exit("Модель всё ещё занята другим агентом 2 часа.")
        log = open(HERE / "llama.log", "ab")
        self.proc = subprocess.Popen(launch.server_command("qwen4"), env=launch.environment(), stdout=log, stderr=log, preexec_fn=_die_with_parent)
        for _ in range(240):
            if llm_up(): return self
            if self.proc.poll() is not None: sys.exit("llama-server упал, см. llama.log")
            time.sleep(2)
        sys.exit("llama-server не поднялся за 8 минут")
    def __exit__(self, *a):
        if self.proc:
            self.proc.terminate()
            try: self.proc.wait(60)
            except subprocess.TimeoutExpired: self.proc.kill(); self.proc.wait()
        if self.lock: self.lock.close()

def chat(messages, schema=None, max_tokens=1500, temperature=0.3):
    body = {"messages": messages, "temperature": temperature, "max_tokens": max_tokens,
            "chat_template_kwargs": {"reasoning_effort": "low", "preserve_thinking": False}}
    if schema: body["response_format"] = {"type": "json_schema", "json_schema": {"name": "r", "strict": True, "schema": schema}}
    req = urllib.request.Request(LLM + "/v1/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=1200).read())["choices"][0]["message"]["content"]

def chat_json(messages, schema, budgets, temperature=0.3):
    """Ответ мог оборваться по лимиту токенов: повторяем с большим лимитом, пока JSON не станет целым."""
    for b in budgets:
        try: return json.loads(chat(messages, schema, max_tokens=b, temperature=temperature))
        except json.JSONDecodeError: print(f"  JSON оборван при лимите {b}, повтор с большим", flush=True)
    raise ValueError("JSON не получен даже с максимальным лимитом")

CHUNK = 70_000
def condense(text, title):
    """Длинные видео: конспект кусками, чтобы влезть в контекст 64k."""
    if len(text) <= CHUNK * 1.3: return text
    notes = []
    for i in range(0, len(text), CHUNK):
        notes.append(chat([{"role": "user", "content":
            f"Видео: {title}\nЧасть расшифровки. Выпиши конспектом на русском ВСЕ конкретные факты: названия инструментов и моделей, "
            f"цифры, шаги, схемы заработка, найденные ограничения, наличие замеров. Без воды.\n\n{text[i:i+CHUNK]}"}], max_tokens=1800))
    return "КОНСПЕКТ ПО ЧАСТЯМ ДЛИННОГО ВИДЕО:\n" + "\n\n".join(notes)

def analyse(v, text):
    body = condense(text, v["title"])
    prompt = (f"{(HERE/'profile.md').read_text()}\n{(HERE/'token_saver.md').read_text()}\n"
      "Задача: вытащить из видео всю пользу, чтобы читателю НЕ ПРИХОДИЛОСЬ его смотреть. Пиши по-русски, ПРОСТЫМИ короткими словами, как объяснял бы другу. "
      "Никакого жаргона без пояснения, никаких канцелярских оборотов.\n"
      "relevance 0-10: 9-10 прямо применимо и конкретно, 6-8 полезно, 3-5 слабо, 0-2 мимо/реклама/кликбейт. "
      "Кликбейт и обещания без показанных схем/цифр — не выше 4; но если в видео реально разобрана схема заработка с цифрами и шагами, оценивай по содержанию, а не по тону.\n"
      "category: clients (поиск клиентов, продажа сайтов/ИИ-услуг местному бизнесу, фриланс-биржи, агентства); directions (новые способы зарабатывать с ИИ: ИИ-инфлюенсеры и аватары, безлицевые каналы и соцстраницы, ИИ-контент, продукты и ниши); "
      "local_models (локальные/бесплатные модели и способы запуска); token_optimization (экономия токенов Claude Code); other.\n"
      "topic: 3-6 слов, узкая тема видео (например «ИИ-ресепшн для малого бизнеса», «безлицевые Instagram-страницы», «Muse Glimmer 1.5 против Qwen4»).\n"
      "evidence: measured только если в видео показаны реальные замеры/результаты; иначе claims_only; n/a если тема не про результаты.\n"
      "summary: 2 коротких предложения: о чём видео и что в нём главное. НЕ пиши «автор показывает/обсуждает» без сути — пиши саму суть (какая схема, сколько денег, какой результат).\n"
      "key_points: до 3 конкретных фактов/шагов/цифр, каждый одна короткая фраза.\n"
      "terms: ВСЕ инструменты, сервисы и модели, названные в видео и которые читатель мог не знать (например GoHighLevel, Retell). Для каждого: name; what — что это такое одной простой фразой; "
      "price — бесплатно / платно с ценой / есть бесплатный тариф, ТОЛЬКО если цена или условия названы в видео, иначе «цена в видео не названа». Не выдумывай. Если инструментов нет — пустой список.\n"
      "stack_comparison: только для категории local_models — влезет ли в 12 GB VRAM + 32 GB RAM (число ГБ из видео), быстрее/умнее ли Qwen4-35B-A3B IQ3 по замерам из видео, и стоит ли пробовать (да/нет и почему). Для остальных — пустая строка.\n"
      "token_saver_verdict: только для темы токенов/лимитов/контекста Claude Code, иначе n/a.\n"
      "reader_note: ОДНО предложение до 20 слов — применимо ли это читателю и что с этим делать (попробовать / не стоит, потому что…). Без воды.\n\n"
      f"Канал: {v['channel']}\nНазвание: {v['title']}\nОписание: {v['description'][:600]}\n\nРАСШИФРОВКА:\n{body}")
    return chat_json([{"role": "user", "content": prompt}], SCHEMA, (3500, 6000, 12000, 16000))

# ---------- отчёт ----------
def esc(s): return html.escape(s or "", quote=False)

TREND_MIN_VIDEOS, TREND_MIN_CHANNELS = 4, 3
TREND_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["trends"], "properties": {"trends": {
    "type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["name", "video_numbers"],
    "properties": {"name": {"type": "string"}, "video_numbers": {"type": "array", "items": {"type": "integer"}}}}}}}
DIGEST_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["title", "text", "terms", "comparison", "note"], "properties": {
    "title": {"type": "string"}, "text": {"type": "string"}, "terms": {"type": "array", "items": TERM, "maxItems": 3},
    "comparison": {"type": "string"}, "note": {"type": "string"}}}
PLAIN = ("Пиши по-русски ПРОСТЫМИ короткими словами, как объяснял бы другу. Без жаргона и канцелярита. Коротко: text не больше 3 коротких предложений (до 350 знаков), "
         "в них суть: что это, как работает, цифры. terms: только инструменты/сервисы/модели, которые читатель мог не знать, максимум 3, только самые важные для схемы и вряд ли знакомые читателю (не перечисляй известное: Slack, Stripe, Google Maps, Claude Code, Grok и т.п.): name, what (что это, одной простой фразой), "
         "price (бесплатно / платно с ценой / бесплатный тариф — только если названо в данных, иначе «цена в видео не названа»). "
         "note: одно предложение до 20 слов — применимо ли это читателю и что с этим делать. Ничего не выдумывай, бери только из данных.\n")

def term_line(t):
    what = t["what"].strip().rstrip(".")
    price = t["price"].strip().rstrip(".")
    if not price or price.lower() in ("n/a", "нет") or "не назван" in price.lower(): price = ""
    return what + (f". {price[0].upper()}{price[1:]}" if price else "")

def vline(v, r):
    s = f"[{v['channel']}] {v['title']}\n   тема: {r['topic']}\n   суть: {r['summary']}\n   факты: {'; '.join(r['key_points'])}"
    if r["terms"]: s += "\n   инструменты: " + "; ".join(f"{t['name']} — {t['what']} ({t['price']})" for t in r["terms"])
    if r.get("stack_comparison"): s += f"\n   против стека: {r['stack_comparison']}"
    if r["token_saver_verdict"] != "n/a": s += f"\n   против claude-token-saver: {VERDICT[r['token_saver_verdict']]}"
    return s + f"\n   вывод для читателя: {r['reader_note']}"

def find_trends(items):
    """Qwen группирует видео по теме; тренд засчитывается только если тема у >=4 видео от >=3 разных каналов (проверяет код, не модель).
    Потом по каждому тренду делается полноценная выжимка из всех его видео (в том числе «слабых»)."""
    if len(items) < TREND_MIN_VIDEOS: return []
    order = sorted(range(1, len(items) + 1), key=lambda n: (items[n - 1][1]["category"], items[n - 1][1]["topic"].lower()))   # похожие темы рядом
    lines = "\n".join(f"{n}. [{items[n-1][0]['channel']}] {items[n-1][0]['title']} — тема: {items[n-1][1]['topic']}" for n in order)
    prompt = ("Ниже список видео за период (номер. [канал] название — тема). Найди ТЕМЫ, которые одновременно подняли много разных авторов "
              f"(не меньше {TREND_MIN_VIDEOS} видео от {TREND_MIN_CHANNELS}+ разных каналов), например «ИИ-инфлюенсеры и безлицевые страницы», «поиск клиентов на Google Maps», «ИИ-ресепшн для бизнеса». "
              "Тема должна быть узкой и конкретной (одна идея, ниша, метод заработка или приём), а не общей вроде «ИИ» или «Claude Code». Видео вне общих тем игнорируй. "
              "НЕ считай трендом выход/обзор новой модели, версии или нового продукта большой компании (Claude, ChatGPT/GPT, Gemini, Grok, DeepSeek, Qwen, OpenAI-приложения и т.п.) и «я протестировал X»: читателя это не интересует, это реклама. "
              "Перечисли ВСЕ такие темы, не только самую заметную. Если общей тенденции нет — верни пустой список. name: короткое название темы по-русски простыми словами; video_numbers: номера ВСЕХ видео этой темы.\n\n" + lines)
    res = chat_json([{"role": "user", "content": prompt}], TREND_SCHEMA, (6000, 12000, 24000), temperature=0)["trends"]
    out, taken = [], set()
    for t in sorted(res, key=lambda t: -len(t["video_numbers"])):   # видео — только в одном тренде, большие темы первыми
        vs = [items[n - 1] for n in dict.fromkeys(t["video_numbers"]) if 1 <= n <= len(items) and items[n - 1][0]["id"] not in taken]
        ch = {v["channel"] for v, _ in vs}
        if len(vs) < TREND_MIN_VIDEOS or len(ch) < TREND_MIN_CHANNELS: continue
        d = chat_json([{"role": "user", "content": f"{(HERE/'profile.md').read_text()}\nТема-тренд: «{t['name']}». Ниже данные по {len(vs)} видео на эту тему. "
            "Собери ОДНУ выжимку по теме целиком, чтобы читателю не нужно было смотреть ролики: что за идея, как на этом зарабатывают или что предлагают, конкретные цифры и шаги, какие инструменты нужны. "
            "title: название темы. comparison: пустая строка.\n" + PLAIN + "\nВИДЕО:\n" + "\n".join(f"{i}. {vline(v, r)}" for i, (v, r) in enumerate(vs, 1))}],
            DIGEST_SCHEMA, (4000, 8000, 16000))
        taken.update(v["id"] for v, _ in vs)
        out.append({**d, "title": d["title"] or t["name"], "videos": vs, "channels": len(ch)})
    return sorted(out, key=lambda t: -len(t["videos"]))

GROUP_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["groups"], "properties": {"groups": {
    "type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["common", "video_numbers"],
    "properties": {"common": {"type": "string"}, "video_numbers": {"type": "array", "items": {"type": "integer"}}}}}}}
MAX_GROUP = 4

def group_points(good):
    """По категориям: объединяет в один пункт ТОЛЬКО видео про одно и то же (один инструмент/модель/схема); остальные остаются отдельными пунктами."""
    out = {}
    for cat in CATS:
        sel = [(v, r) for v, r in good if r["category"] == cat]
        if not sel: continue
        groups = []
        if len(sel) > 1:
            lines = "\n".join(f"{n}. {v['title']} — тема: {r['topic']}" for n, (v, r) in enumerate(sel, 1))
            res = chat_json([{"role": "user", "content":
                "Ниже видео. Объедини в группу ТОЛЬКО те, что про ОДНО И ТО ЖЕ: один и тот же инструмент, одну модель, одну схему или один приём. "
                "Похожая общая область НЕ считается: разные инструменты, разные модели, разные схемы — это разные группы, даже если обе про «локальные модели» или обе про «клиентов». "
                "Пример: видео про движок Magnitude и видео про модель Muse Glimmer НЕ связаны, их нельзя объединять. Если сомневаешься — не объединяй. "
                "Верни только группы из 2+ видео. common: что именно общего (конкретное название инструмента/модели/схемы). Каждое видео максимум в одной группе.\n\n" + lines}],
                GROUP_SCHEMA, (3000, 6000, 12000))["groups"]
            used = set()
            for g in res:
                nums = [n for n in dict.fromkeys(g["video_numbers"]) if 1 <= n <= len(sel) and n not in used][:MAX_GROUP]
                if len(nums) >= 2 and g["common"].strip(): used.update(nums); groups.append(nums)
        grouped = {n for g in groups for n in g}
        pts = []
        for nums in groups:
            vs = [sel[n - 1] for n in nums]
            d = chat_json([{"role": "user", "content": f"{(HERE/'profile.md').read_text()}\nЭти видео про одно и то же. Собери ОДИН пункт отчёта. title: короткое название пункта. "
                "comparison: для моделей и токенов — как это соотносится со стеком читателя / с claude-token-saver (1 предложение), иначе пустая строка.\n" + PLAIN +
                "\nВИДЕО:\n" + "\n".join(f"{i}. {vline(v, r)}" for i, (v, r) in enumerate(vs, 1))}], DIGEST_SCHEMA, (3000, 6000, 12000))
            pts.append({**d, "videos": vs})
        for n, (v, r) in enumerate(sel, 1):
            if n in grouped: continue
            pts.append({"title": r["topic"] or v["title"], "text": r["summary"], "terms": r["terms"], "note": r["reader_note"],
                        "comparison": r.get("stack_comparison") or (VERDICT.get(r["token_saver_verdict"], "") if r["token_saver_verdict"] != "n/a" else ""), "videos": [(v, r)]})
        out[cat] = sorted(pts, key=lambda p: -max(r["relevance"] for _, r in p["videos"]))
    return out

def vlinks(vs, md):
    parts = []
    for i, (v, _) in enumerate(vs, 1):
        tag = f" ({v['channel']})" if v["extra"] else ""
        parts.append(f"[Видео {i}]({v['url']}){tag}" if md else f"<a href=\"{v['url']}\">Видео {i}</a>{esc(tag)}")
    return " · ".join(parts)

def point_html(p, head=""):
    s = f"<b>{esc(p['title'])}</b>{head}\n{esc(p['text'])}"
    if p["terms"]: s += "\n" + "\n".join(f"• <b>{esc(t['name'])}</b> — {esc(term_line(t))}" for t in p["terms"][:3])
    if p["comparison"]: s += f"\n<i>Сравнение:</i> {esc(p['comparison'])}"
    if p["note"]: s += f"\n<i>Тебе:</i> {esc(p['note'])}"
    return s + "\n" + vlinks(p["videos"], False)

def point_md(p, head=""):
    s = f"### {p['title']}{head}\n{p['text']}\n"
    if p["terms"]: s += "\n" + "".join(f"- **{t['name']}** — {term_line(t)}\n" for t in p["terms"][:3])
    if p["comparison"]: s += f"\nСравнение: {p['comparison']}\n"
    if p["note"]: s += f"\nТебе: {p['note']}\n"
    return s + "\n" + vlinks(p["videos"], True) + "\n"

def build(items, skipped, title, threshold, trends=(), points=None, failed=()):
    """В Telegram и отчёт попадают тренды и важные видео; остальные — одним списком названий в md-файле, без резюме."""
    in_trend = {v["id"] for t in trends for v, _ in t["videos"]}
    good = [(v, r) for v, r in items if r["relevance"] >= threshold]
    low = [(v, r) for v, r in items if r["relevance"] < threshold and v["id"] not in in_trend]
    msgs_html, md = [], f"# {title}\n\nВидео проанализировано: {len(items)}, в трендах: {len(in_trend)}, важных отдельно: {sum(len(p['videos']) for ps in (points or {}).values() for p in ps)}, без текста/шортсы: {len(skipped)}\n"
    msgs_html.append(f"<b>{esc(title)}</b>\nПроанализировано {len(items)}." + (f"\n⚠️ Не удалось обработать: {len(failed)}" if failed else ""))
    if failed: md += "\n⚠️ Не удалось обработать:\n" + "".join(f"- [{v['title']}]({v['url']})\n" for v in failed)
    if trends:
        md += "\n## 🔥 Текущие тренды\n\n"; msgs_html.append("<b>━━ 🔥 Текущие тренды ━━</b>")
        for t in trends:
            head = f" — {len(t['videos'])} видео от {t['channels']} каналов"
            md += point_md(t, head) + "\n"; msgs_html.append(point_html(t, esc(head)))
    for cat, cname in CATS.items():
        pts = (points or {}).get(cat)
        if not pts: continue
        md += f"\n## {cname}\n\n"; msgs_html.append(f"<b>━━ {cname} ━━</b>")
        for p in pts:
            md += point_md(p) + "\n"; msgs_html.append(point_html(p))
    if low:
        md += "\n## Отфильтровано (скучное, реклама, нерелевантное) — без резюме\n\n" + "".join(f"- [{v['title']}]({v['url']}) — {v['channel']}\n" for v, r in sorted(low, key=lambda x: -x[1]['relevance']))
    return msgs_html, md

def send(token, chat_id, blocks):
    out, cur = [], ""
    for b in blocks:
        if len(cur) + len(b) + 2 > 3900: out.append(cur); cur = ""
        cur += ("\n\n" if cur else "") + b
    if cur: out.append(cur)
    for m in out:
        body = {"chat_id": chat_id, "text": m, "parse_mode": "HTML", "disable_web_page_preview": True}
        if len(m) > 4096: body["text"] = plain(m)[:4096]; del body["parse_mode"]   # обрезка по живому рвёт теги, и Telegram отвечает 400
        send_one(token, body); time.sleep(1)

def plain(m): return html.unescape(re.sub(r"</?(?:b|i|a)\b[^>]*>", "", m))

def send_one(token, body):
    """Повторяет при 429, 5xx и обрыве сети: иначе run.sh перезапустит прогон и уже отправленные части придут второй раз."""
    for attempt in range(6):
        req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", json.dumps(body).encode(), {"Content-Type": "application/json"})
        try: urllib.request.urlopen(req, timeout=30); return
        except urllib.error.HTTPError as e:
            txt = e.read().decode(errors="replace")
            if e.code == 400 and "parse entities" in txt and "parse_mode" in body:
                body = {**body, "text": plain(body["text"])}; del body["parse_mode"]; continue
            if e.code != 429 and e.code < 500: sys.exit(f"Telegram отказал: {txt[:300]}")
            try: wait = json.loads(txt)["parameters"]["retry_after"]
            except Exception: wait = 5 * (attempt + 1)
        except OSError: wait = 5 * (attempt + 1)
        time.sleep(wait + 1)
    sys.exit("Telegram недоступен после 6 попыток, отчёт сохранён в файл.")

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=float, default=None, help="период в днях; по умолчанию — с момента последнего успешного запуска (первый раз 7 дней, максимум 14)"); ap.add_argument("--no-send", action="store_true")
    ap.add_argument("--check-channels", action="store_true"); ap.add_argument("--threshold", type=int, default=6)
    ap.add_argument("--allow-incomplete", action="store_true", help="отправить отчёт, даже если часть видео не обработалась")
    ap.add_argument("--limit", type=int, default=0, help="макс. видео (для пробы)")
    a = ap.parse_args()
    channels = json.loads((HERE / "channels.json").read_text())
    now = dt.datetime.now(dt.timezone.utc)
    feeds = {c["handle"]: fetch_feed(c) for c in channels}
    if a.check_channels:
        for c in channels:
            f = feeds[c["handle"]]
            print(f"{c['handle']:22} {max(v['published'] for v in f):%Y-%m-%d}  {len([v for v in f if (now-v['published']).days<=7])} за 7д" if f else f"{c['handle']:22} НЕТ RSS")
        return
    dead = [c["handle"] for c in channels if feeds[c["handle"]] is None]
    if len(dead) == len(channels): sys.exit("RSS не отдал ни одного канала (нет сети или YouTube недоступен): период не закрываю.")
    last_f = HERE / "last_run.json"
    if a.days is None:
        try: a.days = (now - dt.datetime.fromisoformat(json.loads(last_f.read_text())["at"])).total_seconds() / 86400
        except Exception: a.days = 7
        a.days = min(max(a.days, 0.1), 14)
    vids = [v for f in feeds.values() if f for v in f if (now - v["published"]).total_seconds() <= a.days * 86400]
    vids.sort(key=lambda v: v["published"])
    if a.limit: vids = vids[-a.limit:]
    print(f"Видео за {a.days} дн.: {len(vids)}")
    if not vids and not dead: print("Новых роликов нет."); return
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))   # кнопка «Завершить» в трее
    total = len(vids); set_status("Старт", 0, 0, total); start_tray()
    cache_f = HERE / "state.json"
    cache = json.loads(cache_f.read_text()) if cache_f.exists() else {}
    tdir = HERE / "transcripts"; tdir.mkdir(exist_ok=True)
    def save(): write_json(cache_f, cache)
    todo = [v for v in vids if not cache.get(v["id"], {}).get("result") and not cache.get(v["id"], {}).get("skip")]
    print(f"К обработке: {len(todo)}")
    # Фаза 1: тексты роликов (Whisper занимает GPU, поэтому Qwen позже)
    def finished(): return sum(1 for v in vids if cache.get(v["id"], {}).get("result") or cache.get(v["id"], {}).get("skip"))
    def texts_done(): return sum(1 for v in vids if (tdir / f"{v['id']}.json").exists() or cache.get(v["id"], {}).get("result") or cache.get(v["id"], {}).get("skip"))
    for i, v in enumerate(todo, 1):
        set_status("Этап 1/2 · получаю тексты роликов", texts_done(), finished(), total)
        f = tdir / f"{v['id']}.json"
        if f.exists(): continue
        t0 = time.time()
        try: text, lang, src = get_text(v["id"])
        except Exception as e:
            print(f"[{i}/{len(todo)}] БЕЗ ТЕКСТА: {v['title'][:50]} ({type(e).__name__}: {str(e)[:120]})", flush=True); continue
        write_json(f, {"text": text, "lang": lang, "src": src})
        print(f"[{i}/{len(todo)}] текст {src} {len(text.split())} слов {int(time.time()-t0)}с: {v['title'][:50]}", flush=True)
    if _whisper is not None:      # Whisper держит гигабайты RAM даже после release: перезапуск процесса освобождает всё до старта Qwen (иначе OOM)
        print("Whisper отработал, перезапуск процесса для освобождения памяти", flush=True)
        os.execv(sys.executable, [sys.executable] + sys.argv)
    release_whisper()
    # Фаза 2: Qwen
    items, skipped, failed = [], [], []
    with Server():
        for i, v in enumerate(vids, 1):
            set_status("Этап 2/2 · анализ Qwen", texts_done(), finished(), total)
            c = cache.get(v["id"], {})
            if c.get("result"): items.append((v, c["result"])); continue
            if c.get("skip"): skipped.append(v); continue
            f = tdir / f"{v['id']}.json"
            if not f.exists(): failed.append(v); print(f"[{i}/{len(vids)}] нет текста, повторю в новом процессе: {v['title'][:50]}", flush=True); continue
            text = json.loads(f.read_text())["text"]
            if len(text.split()) < 250:
                print(f"[{i}/{len(vids)}] шортс/коротко: {v['title'][:50]}"); skipped.append(v); cache[v["id"]] = {"skip": "short"}; save(); continue
            t0 = time.time()
            try: r = analyse(v, text)
            except Exception as e:
                failed.append(v); print(f"[{i}/{len(vids)}] сбой анализа ({type(e).__name__}), повторю в новом процессе: {v['title'][:50]}", flush=True); continue
            print(f"[{i}/{len(vids)}] {r['relevance']}/10 {int(time.time()-t0)}с  {v['channel']}: {v['title'][:60]}", flush=True)
            cache[v["id"]] = {"result": r}; items.append((v, r)); save()
        if failed and not a.allow_incomplete:
            print(f"Не обработано: {len(failed)} — нужен перезапуск"); sys.exit(3)
        trends = find_trends(items)
        tv = {v["id"] for t in trends for v, _ in t["videos"]}
        points = group_points([(v, r) for v, r in items if r["relevance"] >= a.threshold and v["id"] not in tv])
    set_status("Готово", total, finished(), total)
    title = f"YouTube-дайджест {now.astimezone():%d.%m.%Y}" + (f" (за {round(a.days)} дн.)" if a.days >= 1.5 else "")
    print("Тренды:", [(t["title"], len(t["videos"])) for t in trends] or "нет")
    blocks, md = build(items, skipped, title, a.threshold, trends, points, failed)
    if dead:
        blocks[0] += f"\n⚠️ RSS не ответил: {esc(', '.join(dead))}"; md += "\n⚠️ RSS не ответил, ролики этих каналов не учтены: " + ", ".join(dead) + "\n"
    out = HERE / "reports" / f"{now.astimezone():%Y-%m-%d_%H%M}_{round(a.days)}d.md"
    out.parent.mkdir(exist_ok=True); out.write_text(md); print("Файл:", out)
    env = load_env()
    if a.no_send: return
    txt = HERE / "TXT.txt"
    token = env.get("TELEGRAM_BOT_TOKEN") or (txt.read_text().strip() if txt.exists() else "")
    if not token: sys.exit("Нет TELEGRAM_BOT_TOKEN в .env — в Telegram не отправлено, отчёт сохранён в файл.")
    if not env.get("TELEGRAM_CHAT_ID"): sys.exit("Нет TELEGRAM_CHAT_ID в .env — в Telegram не отправлено, отчёт сохранён в файл.")
    send(token, env["TELEGRAM_CHAT_ID"], blocks); print("Отправлено в Telegram")
    last_f.write_text(json.dumps({"at": now.isoformat()}))   # следующий запуск возьмёт период от этого момента

if __name__ == "__main__": main()
