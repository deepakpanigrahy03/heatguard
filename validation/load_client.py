#!/usr/bin/env python3
"""GPU load through any OpenAI-compatible server (vLLM, SGLang): standard library only.

  python3 validation/load_client.py --url http://localhost:8000 --seconds 240 --streams 8

Keeps --streams requests in flight, each asking for --max-tokens tokens, until
--seconds have passed, then exits 0. Killed early, its connections drop: whether
the server then stops generating is exactly what the stop-delay test measures.
"""

import argparse
import json
import sys
import threading
import time
import urllib.request


def model_name(url, timeout):
    """The first model the server lists."""
    with urllib.request.urlopen(url + "/v1/models", timeout=timeout) as r:
        return json.load(r)["data"][0]["id"]


def worker(url, model, max_tokens, end, timeout, counts):
    """One stream: request after request until the end time."""
    body = json.dumps({"model": model, "prompt": "Write a long, detailed story about a lighthouse keeper.",
                       "max_tokens": max_tokens, "temperature": 0.8, "ignore_eos": True}).encode()
    while time.monotonic() < end:
        req = urllib.request.Request(url + "/v1/completions", body, {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                r.read()
            counts["ok"] += 1
        except Exception as e:  # keep the load going; report at the end
            counts["errors"] += 1
            counts["last_error"] = str(e)[:200]
            time.sleep(1)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--url", default="http://localhost:8000")
    p.add_argument("--seconds", type=float, default=240.0)
    p.add_argument("--streams", type=int, default=8)
    p.add_argument("--max-tokens", type=int, default=1024)
    p.add_argument("--timeout", type=float, default=600.0)
    a = p.parse_args()
    model = model_name(a.url, 10.0)
    print("load_client: %d streams on %s (%s) for %.0f s" % (a.streams, a.url, model, a.seconds), flush=True)
    end, counts = time.monotonic() + a.seconds, {"ok": 0, "errors": 0, "last_error": ""}
    threads = [threading.Thread(target=worker, args=(a.url, model, a.max_tokens, end, a.timeout, counts),
                                daemon=True) for _ in range(a.streams)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    print("load_client: done, %d requests, %d errors %s" % (counts["ok"], counts["errors"], counts["last_error"]),
          flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
