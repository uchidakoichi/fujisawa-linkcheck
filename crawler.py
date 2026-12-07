#!/usr/bin/env python3
"""Fujisawa City website link checker (resumable).

Phase 1: fetch every URL in sitemap.xml, record status, extract links.
Phase 2: check every unique link target not already fetched.
Progress is appended to phase1.jsonl / phase2.jsonl as it completes, so a
restarted run skips finished work. Run with --report-only to rebuild
results.json / report.md from the checkpoint files.
"""
import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from html.parser import HTMLParser
from urllib.parse import urljoin, urldefrag, urlparse

import requests

BASE_HOST = "www.city.fujisawa.kanagawa.jp"
SITEMAP = "https://www.city.fujisawa.kanagawa.jp/sitemap.xml"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36")
WORKERS = 4
SOFT404_MARK = "ご指定のページは見つかりませんでした"
P1_FILE = "phase1.jsonl"
P2_FILE = "phase2.jsonl"

_local = threading.local()
_write_lock = threading.Lock()


def session():
    s = getattr(_local, "s", None)
    if s is None:
        s = requests.Session()
        s.headers.update({"User-Agent": UA, "Accept": "*/*"})
        _local.s = s
    return s


class LinkParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        if tag == "a" and d.get("href"):
            self.links.append((d["href"], "a"))
        elif tag == "img" and d.get("src"):
            self.links.append((d["src"], "img"))
        elif tag == "script" and d.get("src"):
            self.links.append((d["src"], "script"))
        elif tag == "link" and d.get("href"):
            self.links.append((d["href"], "css"))


def append_jsonl(path, obj):
    line = json.dumps(obj, ensure_ascii=False)
    with _write_lock:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")


def load_jsonl(path):
    out = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    obj = json.loads(line)
                    out[obj["url"]] = obj
    return out


def fetch(url, timeout=20):
    out = {"url": url, "status": None, "final_url": url, "ctype": "",
           "soft404": False, "links": [], "error": None, "redirects": 0}
    for attempt in range(2):
        try:
            with session().get(url, timeout=timeout, stream=True,
                               allow_redirects=True) as r:
                out["status"] = r.status_code
                out["final_url"] = r.url
                out["redirects"] = len(r.history)
                out["ctype"] = r.headers.get("Content-Type", "")
                if "text/html" in out["ctype"]:
                    chunks, size = [], 0
                    for chunk in r.iter_content(65536):
                        chunks.append(chunk)
                        size += len(chunk)
                        if size > 1024 * 1024:
                            break
                    text = b"".join(chunks).decode("utf-8", errors="replace")
                    if SOFT404_MARK in text:
                        out["soft404"] = True
                    p = LinkParser()
                    try:
                        p.feed(text)
                    except Exception:
                        pass
                    out["links"] = p.links
                else:
                    r.close()
            return out
        except requests.exceptions.RequestException as e:
            out["error"] = type(e).__name__ + ": " + str(e)[:120]
            if attempt == 0:
                time.sleep(0.5)
    return out


def slim(r):
    return {"url": r["url"], "status": r["status"],
            "final_url": r["final_url"], "ctype": r.get("ctype", ""),
            "soft404": r["soft404"], "error": r["error"],
            "redirects": r["redirects"]}


def check_only(url):
    """HEAD first, fall back to GET for status-hostile servers."""
    time.sleep(0.25)  # low-speed mode: smooth out request bursts
    for attempt in range(2):
        try:
            r = session().head(url, timeout=12, allow_redirects=True)
            status = r.status_code
            if status in (400, 403, 405, 501):
                res = fetch(url, timeout=12)
                return slim(res)
            return {"url": url, "status": status, "final_url": r.url,
                    "ctype": r.headers.get("Content-Type", ""),
                    "soft404": False, "error": None,
                    "redirects": len(r.history)}
        except requests.exceptions.RequestException as e:
            if attempt == 0:
                time.sleep(0.5)
                continue
            return {"url": url, "status": None, "final_url": url,
                    "ctype": "", "soft404": False,
                    "error": type(e).__name__ + ": " + str(e)[:120],
                    "redirects": 0}


def norm(base, raw):
    if raw is None:
        return None
    raw = raw.strip()
    if not raw or raw.startswith(("#", "mailto:", "tel:", "javascript:",
                                   "data:", "ftp:")):
        return None
    u = urldefrag(urljoin(base, raw))[0]
    if not u.startswith(("http://", "https://")):
        return None
    return u


def is_broken(r):
    if r["error"]:
        return True
    if r["soft404"]:
        return True
    return r["status"] is not None and r["status"] >= 400


def build_report(pages, results2, link_sources, elapsed=None):
    allres = dict(pages)
    allres.update(results2)
    broken_pages = {u: r for u, r in pages.items() if is_broken(r)}
    broken_links = {}
    for t, r in allres.items():
        if t in pages:
            continue
        if is_broken(r):
            broken_links[t] = {
                "result": r,
                "sources": sorted(link_sources.get(t, []))[:10],
                "internal": urlparse(t).netloc == BASE_HOST,
            }
    summary = {
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S %Z"),
        "sitemap_pages": len(pages),
        "sitemap_broken": len(broken_pages),
        "unique_targets": len(link_sources),
        "extra_targets_checked": len(results2),
        "broken_link_targets": len(broken_links),
        "broken_internal": sum(1 for v in broken_links.values()
                               if v["internal"]),
        "broken_external": sum(1 for v in broken_links.values()
                               if not v["internal"]),
    }
    if elapsed is not None:
        summary["elapsed_sec"] = elapsed
    data = {
        "summary": summary,
        "broken_pages": {u: slim(r) for u, r in broken_pages.items()},
        "broken_links": {
            t: {"result": slim(v["result"]), "internal": v["internal"],
                "sources": v["sources"]}
            for t, v in broken_links.items()},
    }
    with open("results.json", "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)

    def desc(r):
        if r["error"]:
            return "接続エラー (" + r["error"].split(":")[0] + ")"
        if r["soft404"]:
            return "ソフト404（「ページは見つかりませんでした」表示）"
        return f"HTTP {r['status']}"

    lines = []
    lines.append("# 藤沢市ウェブサイト リンクチェック結果")
    lines.append("")
    lines.append(f"- チェック日時: {summary['checked_at']}")
    lines.append(f"- 対象: sitemap.xml 掲載ページ {len(pages)} 件")
    lines.append(f"- ページ内リンクのユニーク遷移先: {len(link_sources)} 件"
                 f"（うち sitemap 外 {len(results2)} 件を追加チェック）")
    lines.append("")
    lines.append("## サマリー")
    lines.append("")
    lines.append(f"- sitemap掲載ページ自体の異常: {len(broken_pages)} 件")
    lines.append(f"- リンク切れ遷移先: {len(broken_links)} 件"
                 f"（市サイト内 {summary['broken_internal']} 件 / "
                 f"外部 {summary['broken_external']} 件）")
    lines.append("")
    lines.append("## 1. sitemap掲載ページ自体が開けないもの")
    lines.append("")
    if broken_pages:
        for u, r in sorted(broken_pages.items()):
            lines.append(f"- [{desc(r)}] {u}")
    else:
        lines.append("（なし）")
    lines.append("")
    lines.append("## 2. 市サイト内へのリンク切れ（リンク元ページ付き）")
    lines.append("")
    internal = {t: v for t, v in broken_links.items() if v["internal"]}
    if internal:
        for t, v in sorted(internal.items()):
            lines.append(f"### [{desc(v['result'])}] {t}")
            for src, kind in v["sources"]:
                lines.append(f"- リンク元: {src} （{kind}）")
            lines.append("")
    else:
        lines.append("（なし）")
        lines.append("")
    lines.append("## 3. 外部サイトへのリンク切れ（リンク元ページ付き）")
    lines.append("")
    external = {t: v for t, v in broken_links.items() if not v["internal"]}
    if external:
        for t, v in sorted(external.items()):
            lines.append(f"### [{desc(v['result'])}] {t}")
            for src, kind in v["sources"]:
                lines.append(f"- リンク元: {src} （{kind}）")
            lines.append("")
    else:
        lines.append("（なし）")
        lines.append("")
    with open("report.md", "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    return summary


def collect_sources(pages):
    link_sources = {}
    for u, res in pages.items():
        for raw, kind in res.get("links", []):
            t = norm(u, raw)
            if t:
                link_sources.setdefault(t, set()).add((u, kind))
    return link_sources


def main():
    t0 = time.time()
    if "--report-only" in sys.argv:
        pages = load_jsonl(P1_FILE)
        results2 = load_jsonl(P2_FILE)
        summary = build_report(pages, results2, collect_sources(pages))
        print(json.dumps(summary, ensure_ascii=False), flush=True)
        return

    sm = session().get(SITEMAP, timeout=30).text
    urls = re.findall(r"<loc>([^<]+)</loc>", sm)
    print(f"sitemap URLs: {len(urls)}", flush=True)

    pages = load_jsonl(P1_FILE)
    todo1 = [u for u in urls if u not in pages]
    print(f"phase1: {len(pages)} already done, {len(todo1)} to fetch",
          flush=True)
    done = 0
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = {ex.submit(fetch, u): u for u in todo1}
        for f in as_completed(futs):
            u = futs[f]
            res = f.result()
            pages[u] = res
            append_jsonl(P1_FILE, res)
            done += 1
            if done % 500 == 0:
                print(f"phase1 {done}/{len(todo1)} "
                      f"({time.time()-t0:.0f}s)", flush=True)
    link_sources = collect_sources(pages)
    print(f"phase1 done ({time.time()-t0:.0f}s); "
          f"unique link targets: {len(link_sources)}", flush=True)

    results2 = load_jsonl(P2_FILE)
    # Entries that ended in a network error may include checks blocked
    # while domain approvals were pending; drop them so they are
    # re-checked in this run (fresh results are appended later in the
    # file and win when the file is reloaded).
    errored = [u for u, r in results2.items() if r.get("error")]
    for u in errored:
        del results2[u]
    if errored:
        print(f"phase2: re-checking {len(errored)} errored entries",
              flush=True)
    targets = [t for t in link_sources if t not in pages and t not in results2]
    print(f"phase2: {len(results2)} already done, {len(targets)} to check",
          flush=True)
    done = 0
    with ThreadPoolExecutor(max_workers=WORKERS) as ex:
        futs = {ex.submit(check_only, t): t for t in targets}
        for f in as_completed(futs):
            t = futs[f]
            res = f.result()
            results2[t] = res
            append_jsonl(P2_FILE, res)
            done += 1
            if done % 1000 == 0:
                print(f"phase2 {done}/{len(targets)} "
                      f"({time.time()-t0:.0f}s)", flush=True)
    print(f"phase2 done ({time.time()-t0:.0f}s)", flush=True)

    summary = build_report(pages, results2, link_sources,
                           elapsed=round(time.time() - t0))
    print(json.dumps(summary, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
