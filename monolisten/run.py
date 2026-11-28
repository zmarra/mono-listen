"""Run every step for one episode: fetch, transcribe, classify, plan, cut.

Usage: python -m monolisten.run <rss_url> [--index N]
"""
import argparse

from .classify import classify
from .cut import cut
from .fetch import fetch
from .plan import print_plan
from .transcribe import transcribe

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("rss_url")
    ap.add_argument("--index", type=int, default=0)
    a = ap.parse_args()
    slug = fetch(a.rss_url, a.index)
    transcribe(slug)
    classify(slug)
    print_plan(slug)
    cut(slug)
