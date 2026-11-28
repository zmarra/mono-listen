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
and clean files live in `~/MonoListen-data` (outside iCloud). The Whisper model is cached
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

Output: `~/MonoListen-data/clean/<slug>.mp3`.
