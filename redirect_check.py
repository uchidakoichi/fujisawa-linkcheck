#!/usr/bin/env python3
"""Re-screen the revised orphan list: HEAD every URL without following
redirects, checkpointed, low speed. Classify direct / scheme-only /
path-changing redirects so redirect aliases stop counting as files."""
import csv, json, os, sys, time, threading
import concurrent.futures as cf
import requests

BASE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(BASE, "orphans_alive_revised.csv")
OUT = os.path.join(BASE, "redirects.jsonl")
LOG = os.path.join(BASE, "redirect.log")
WORKERS = 4
DELAY = 0.25
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"}

lock = threading.Lock()
done = set()
if os.path.exists(OUT):
    for line in open(OUT, encoding="utf-8"):
        try:
            done.add(json.loads(line)["url"])
        except Exception:
            pass

def log(msg):
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    with lock:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    print(line, flush=True)

def check(url):
    time.sleep(DELAY)
    try:
        r = requests.head(url, headers=UA, timeout=25, allow_redirects=False)
        loc = r.headers.get("Location")
        clen = r.headers.get("Content-Length")
        return {"url": url, "status": r.status_code, "location": loc,
                "content_length": int(clen) if clen and clen.isdigit() else None}
    except Exception as e:
        return {"url": url, "status": None, "location": None,
                "content_length": None, "error": type(e).__name__}

def main():
    rows = list(csv.DictReader(open(SRC, encoding="utf-8")))
    todo = [r["url"] for r in rows if r["url"] not in done]
    log(f"redirect_check start: total={len(rows)} remaining={len(todo)}")
    n = 0
    with open(OUT, "a", encoding="utf-8") as out:
        with cf.ThreadPoolExecutor(max_workers=WORKERS) as ex:
            for res in ex.map(check, todo):
                with lock:
                    out.write(json.dumps(res, ensure_ascii=False) + "\n")
                    out.flush()
                n += 1
                if n % 500 == 0:
                    log(f"progress {n}/{len(todo)}")
    log(f"=== redirect_check DONE ({n} checked) ===")

if __name__ == "__main__":
    main()
