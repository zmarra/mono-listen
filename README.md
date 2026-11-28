# Mono-Listen

Personal tool that removes ads from podcast episodes. Private, not for publishing.

Phase 1, session one: one script pipeline for one episode.

    fetch -> transcribe (mlx-whisper, local) -> classify (Claude Haiku 5.5; set MONOLISTEN_MODEL or --model to change) -> plan (review) -> cut (ffmpeg)

## Setup

    brew install ffmpeg uv
    export UV_PROJECT_ENVIRONMENT=.venv.nosync   # .venv is a symlink to this
    uv sync
    cp .env.example .env    # then put your Claude API key in .env

The Python environment lives in `.venv.nosync` so iCloud skips it. Audio, transcripts
and clean files live in `the folder set by MONOLISTEN_DATA in .env (default ~/MonoListen-data)` (outside iCloud). The Whisper model is cached
by Hugging Face in `~/.cache/huggingface`.

## Run one episode

    .venv/bin/python -m monolisten.run "<rss url>"            # newest episode
    .venv/bin/python -m monolisten.run "<rss url>" --index 2  # two episodes back

Or step by step (each step skips work already on disk; pass `--force` to redo):

    .venv/bin/python -m monolisten.fetch "<rss url>"      # prints the slug
    .venv/bin/python -m monolisten.transcribe <slug>
    .venv/bin/python -m monolisten.classify <slug>
    .venv/bin/python -m monolisten.plan <slug>            # read the cuts before cutting
    .venv/bin/python -m monolisten.cut <slug>

`plan` and `cut` take `--min-confidence` (default 0.8) and `--kinds`
(default `sponsor,promo`; add `self_promo` to also cut Patreon and "rate us" plugs).

Output: `the folder set by MONOLISTEN_DATA in .env (default ~/MonoListen-data)/clean/<slug>.mp3`.

## YouTube

Pass a YouTube video, channel or playlist URL anywhere an RSS URL goes:

    .venv/bin/python -m monolisten.run "https://www.youtube.com/@SomeChannel"   # newest video
    .venv/bin/python -m monolisten.run "https://www.youtube.com/watch?v=..."

yt-dlp downloads the audio as MP3 (it uses `deno`, installed with Homebrew). The free
SponsorBlock API is checked first; its crowd-sourced segments are cut alongside whatever
Claude finds. Expect yt-dlp to need an update now and then (`uv lock --upgrade-package yt-dlp`).
