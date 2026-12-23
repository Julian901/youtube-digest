"""Ищет похожие каналы через поиск YouTube: считает, у скольких запросов канал в топе."""
import json, subprocess, sys, collections
QUERIES = [
 "find clients on Google Maps web design agency",
 "cold outreach local businesses website freelance 2026",
 "AI receptionist agency selling to local businesses",
 "freelance web developer get clients 2026",
 "Claude Code build websites for clients",
 "AI automation agency local business lead generation",
 "run local LLM on consumer GPU llama.cpp",
 "best local coding model 12GB VRAM",
 "Claude Code token usage reduce cost",
 "free AI coding models NVIDIA NIM open source",
]
known = {l.split()[1] for l in open("channels.txt")} if len(sys.argv) > 1 else set()
cnt, names, subs = collections.Counter(), {}, {}
for q in QUERIES:
    out = subprocess.run([".venv/bin/yt-dlp", f"ytsearch25:{q}", "--flat-playlist", "-J", "--no-warnings"],
                         capture_output=True, text=True).stdout
    for e in json.loads(out or '{"entries":[]}')["entries"]:
        cid = e.get("channel_id")
        if cid:
            cnt[cid] += 1; names[cid] = e.get("channel") or e.get("uploader"); subs[cid] = e.get("channel_follower_count")
for cid, n in cnt.most_common(60):
    print(n, cid, names[cid], subs[cid])
