<p align="center">
  <img src="docs/banner.png" alt="YouTube Digest" width="720">
</p>

<p align="center"><b>English</b> | <a href="README.ru.md">Русский</a></p>

<p align="center"><b>A weekly digest of YouTube videos, built so you never have to watch them: RSS, local Whisper, local Qwen, report in Telegram.</b></p>

<p align="center">
  <img alt="Python" src="https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square">
  <img alt="Linux" src="https://img.shields.io/badge/Linux-GNOME-orange?style=flat-square">
  <img alt="Local" src="https://img.shields.io/badge/runs-100%25_locally-green?style=flat-square">
  <img alt="License" src="https://img.shields.io/badge/License-MIT-blue?style=flat-square">
</p>

<p align="center"><a href="#how-it-works">How it works</a> · <a href="#install">Install</a> · <a href="#usage">Usage</a> · <a href="#configuration">Configuration</a> · <a href="#license">License</a></p>

---

![Tray icon with progress](docs/tray.png)

A tray icon shows progress while the digest runs; right click gives the counters and a **Stop** button.

## How it works

1. **RSS** of your channels (`channels.json`, no API keys). Every video since the last run is taken.
2. **Transcripts.** `youtube-transcript-api`, then `yt-dlp` subtitles with your Firefox cookies, then local **Whisper large-v3-turbo** on the GPU. When YouTube blocks the IP, the next path takes over; no video is skipped. Long videos are cut into 20-minute pieces.
3. **Local Qwen** (llama.cpp server) reads every transcript and returns strict JSON: relevance, topic, a plain-language summary, a glossary of the tools mentioned (what it is, free or paid, price), and a one-line verdict for you.
4. **Report** in Telegram and Markdown:
   - **Trends** on top: a topic is a trend only if 4+ videos from 3+ different channels cover it. Model-release hype is ignored.
   - Sections: clients and income, new AI income directions, free/local models against your stack, token saving against [claude-token-saver](https://github.com/Julian901/claude-token-saver).
   - Videos are merged into one point only when they are about the same tool or scheme. Links look like `Video 1`, `Video 2`.
   - Boring, advertising and irrelevant videos get no summary, only a title in the Markdown file.

## Install

Needs Linux with GNOME, Python 3.12, `ffmpeg`, an NVIDIA GPU for Whisper, and a llama.cpp server on `127.0.0.1:18742` (a running one is reused).

```sh
git clone https://github.com/Julian901/youtube-digest.git
cd youtube-digest
./install.sh
```

`install.sh` creates the venv, installs dependencies, adds a systemd timer (Monday 08:00) and an app-menu entry.

## Configuration

Copy `.env.example` to `.env` and fill it in:

```
TELEGRAM_BOT_TOKEN=...   # from @BotFather (or put the token into TXT.txt)
TELEGRAM_CHAT_ID=...
```

Edit `channels.json` (channels), `profile.md` (who you are and what matters to you) and `token_saver.md` (what you already tested).

## Usage

- **Every Monday 08:00** automatically (`Persistent=true`: runs after boot if the PC was off).
- **By hand:** open "YouTube-дайджест" from the app menu. The period is from the last successful run to now (first run: 7 days, maximum 14).
- From a terminal: `./run.sh`, or `./run.sh --days 3 --no-send` to preview without sending.

If something breaks, `run.sh` restarts the run up to 6 times; finished videos are cached, so only the missing ones are redone.

## License

[MIT](LICENSE)
