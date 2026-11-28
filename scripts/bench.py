#!/usr/bin/env python3
"""dsv41 concurrent-token bench: decode c1/c8/c16 + 64k prefill. Usage: bench.py [hostport]"""
import json, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8888"
KEY = None
if len(sys.argv) > 2:
    KEY = sys.argv[2]

def call(prompt, max_tokens):
    req = urllib.request.Request(BASE + "/v1/chat/completions",
        data=json.dumps({"model": "deepseek-v4.1-flash",
                         "messages": [{"role": "user", "content": prompt}],
                         "max_tokens": max_tokens, "temperature": 0,
                         "chat_template_kwargs": {"thinking": False}}).encode(),
        headers={"Content-Type": "application/json"})
    t0 = time.time()
    r = urllib.request.urlopen(req, timeout=900)
    d = json.loads(r.read())
    wall = time.time() - t0
    u = d["usage"]
    return wall, u["completion_tokens"], u["prompt_tokens"]

PROSE = ("Write a short paragraph continuing this story. The lighthouse keeper climbed the "
         "spiral stairs slowly, counting each step out of habit, while the storm pressed "
         "against the glass like an uninvited guest. Down in the keeper's log he recorded "
         "the weather, the ships that passed, and the small mysteries of the coast. ") * 3

def run_decode(c):
    prompts = [PROSE + f" Variation {i}. Continue." for i in range(c)]
    # warm round (2 total, report 2nd)
    results = None
    for rnd in range(2):
        t0 = time.time()
        with ThreadPoolExecutor(c) as ex:
            res = list(ex.map(call, prompts, [256] * c))
        wall = time.time() - t0
        ctok = sum(r[1] for r in res)
        ttfts = None
        results = (wall, ctok)
    wall, ctok = results
    print(f"  c{c}: aggregate {ctok/wall:.1f} tok/s | per-stream {ctok/wall/c:.1f} | wall {wall:.1f}s | total {ctok} tok", flush=True)

def run_prefill(ntok, tag):
    unit = ("The expedition catalogued every shell along the tideline, numbering each find "
            "with care and noting the tide pools that sheltered small crabs. ")
    reps = max(1, int(ntok / 14.2))
    for rnd in range(2):
        prompt = f"[run {tag}-{rnd}-{time.time():.3f}] " + unit * reps + " Now reply with OK."
        wall, ctok, ptok = call(prompt, 1)
    print(f"  {ntok} prefill: {ptok/wall:.0f} tok/s (prompt {ptok} tok, wall {wall:.1f}s)", flush=True)

mode = sys.argv[3] if len(sys.argv) > 3 else "all"
print(f"== bench vs {BASE} mode={mode} ==", flush=True)
if mode in ("all", "decode"):
    print("decode (prose, greedy, 256 tok):", flush=True)
    for c in (1, 8, 16):
        run_decode(c)
if mode in ("all", "prefill"):
    print("prefill (unique filler):", flush=True)
    run_prefill(64000, "a")
