#!/usr/bin/env python3
"""Orphan (unlinked) non-HTML file hunt for www.city.fujisawa.kanagawa.jp

Phase A: build the "linked" URL set from phase1.jsonl (previous crawl).
Phase B: fetch all Wayback CDX records for non-HTML extensions on the city
         domain (archive.org only; zero load on the city server).
         Checkpoint: cdx_raw/<ext>.json per extension.
Phase C: diff -> candidates.json (archived files not linked from any of the
         7,906 sitemap pages).
Phase D: liveness check of candidates against the city server, low speed
         (4 workers, 0.25s delay, HEAD with GET-header fallback).
         Checkpoint: liveness.jsonl (resumable).
Phase E: report_orphans.md + orphans_alive.csv

Fully resumable: rerunning skips completed phases/checkpoints.
"""
import json, os, re, sys, time, csv, collections
import concurrent.futures as cf
from urllib.parse import urljoin, urlparse, unquote

import requests

BASE = os.path.dirname(os.path.abspath(__file__))
os.chdir(BASE)

CITY_HOSTS = {"www.city.fujisawa.kanagawa.jp", "city.fujisawa.kanagawa.jp"}
EXTS = ["pdf", "jpg", "jpeg", "png", "gif", "xlsx", "xls", "docx", "doc",
        "mp3", "mp4", "csv", "zip", "pptx", "ppt", "txt"]
UA = {"User-Agent": "Mozilla/5.0 (orphan-file research; low-speed)"}


def log(msg):
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def norm_key(u):
    """scheme/host-insensitive comparison key."""
    p = urlparse(u)
    host = p.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    key = host + p.path
    if p.query:
        key += "?" + p.query
    return key


def ext_of(u):
    path = unquote(urlparse(u).path)
    m = re.search(r"\.([A-Za-z0-9]{1,6})$", path)
    return ("." + m.group(1).lower()) if m else "(none)"


# ---------------- Phase A: linked set ----------------
def phase_a():
    out = os.path.join(BASE, "linked_set.json")
    if os.path.exists(out):
        log("Phase A: already done, skipping")
        return
    keys, keys_unq = set(), set()
    with open("phase1.jsonl", encoding="utf-8") as f:
        for line in f:
            d = json.loads(line)
            for u in [d["url"], d.get("final_url")]:
                if u:
                    k = norm_key(u)
                    keys.add(k); keys_unq.add(unquote(k))
            if d.get("status") == 200 and d.get("links"):
                for href, kind in d["links"]:
                    absu = urljoin(d["url"], href).split("#")[0]
                    if urlparse(absu).netloc.lower() in CITY_HOSTS:
                        k = norm_key(absu)
                        keys.add(k); keys_unq.add(unquote(k))
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"keys": sorted(keys), "keys_unq": sorted(keys_unq)}, f)
    log(f"Phase A: linked set built: {len(keys)} keys")


# ---------------- Phase B: CDX extraction ----------------
def cdx_query(ext):
    pat = "".join(f"[{c.lower()}{c.upper()}]" if c.isalpha() else c for c in ext)
    params = {
        "url": "city.fujisawa.kanagawa.jp/*",
        "output": "json",
        "fl": "original,timestamp,statuscode",
        "collapse": "urlkey",
        "filter": f"original:.*\\.{pat}.*",
        "limit": "200000",
    }
    url = "https://web.archive.org/cdx/search/cdx"
    last_err = None
    for attempt in range(3):
        try:
            r = requests.get(url, params=params, headers=UA, timeout=1200)
            r.raise_for_status()
            rows = r.json()
            return rows[1:] if rows and rows[0] and rows[0][0] == "original" else rows
        except Exception as e:
            last_err = e
            log(f"  CDX {ext}: attempt {attempt+1} failed: {type(e).__name__} {e}")
            time.sleep(30 * (attempt + 1))
    raise RuntimeError(f"CDX query failed for {ext}: {last_err}")


def phase_b():
    os.makedirs("cdx_raw", exist_ok=True)
    failed = []
    for ext in EXTS:
        out = os.path.join(BASE, "cdx_raw", f"{ext}.json")
        if os.path.exists(out):
            log(f"Phase B: {ext} already fetched, skipping")
            continue
        log(f"Phase B: fetching CDX for .{ext} ...")
        t0 = time.time()
        try:
            rows = cdx_query(ext)
        except Exception as e:
            log(f"Phase B: {ext} FAILED: {e}")
            failed.append(ext)
            continue
        with open(out, "w", encoding="utf-8") as f:
            json.dump(rows, f)
        log(f"Phase B: .{ext}: {len(rows)} unique archived URLs ({time.time()-t0:.0f}s)")
    if failed:
        log(f"Phase B: FAILED extensions: {failed}")
    return failed


# ---------------- Phase C: diff ----------------
def phase_c():
    out = os.path.join(BASE, "candidates.json")
    if os.path.exists(out):
        log("Phase C: already done, skipping")
        with open(out, encoding="utf-8") as f:
            return json.load(f)
    with open("linked_set.json", encoding="utf-8") as f:
        ls = json.load(f)
    keys, keys_unq = set(ls["keys"]), set(ls["keys_unq"])
    archived = {}  # norm_key -> {url, first_ts, last_status, ext}
    for ext in EXTS:
        p = os.path.join(BASE, "cdx_raw", f"{ext}.json")
        if not os.path.exists(p):
            continue
        with open(p, encoding="utf-8") as f:
            rows = json.load(f)
        for original, ts, status in rows:
            if urlparse(original).netloc.lower() not in CITY_HOSTS:
                continue
            k = norm_key(original)
            if k in archived:
                archived[k]["first_ts"] = min(archived[k]["first_ts"], ts)
            else:
                archived[k] = {"url": original, "first_ts": ts,
                               "cdx_status": status, "ext": ext_of(original)}
    candidates = []
    for k, v in archived.items():
        if k in keys or unquote(k) in keys_unq:
            continue
        candidates.append(v)
    candidates.sort(key=lambda v: v["url"])
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"archived_nonhtml_total": len(archived),
                   "candidates": candidates}, f, ensure_ascii=False)
    log(f"Phase C: archived non-html unique={len(archived)}, "
        f"orphan candidates={len(candidates)}")
    return {"archived_nonhtml_total": len(archived), "candidates": candidates}


# ---------------- Phase D: liveness ----------------
def check_one(url):
    try:
        r = requests.head(url, headers=UA, timeout=25, allow_redirects=True)
        if r.status_code in (400, 403, 405, 501):
            r = requests.get(url, headers=UA, timeout=25, stream=True,
                             allow_redirects=True)
            r.close()
        clen = r.headers.get("Content-Length")
        return {"url": url, "status": r.status_code,
                "content_length": int(clen) if clen and clen.isdigit() else None,
                "content_type": r.headers.get("Content-Type"),
                "final_url": r.url}
    except Exception as e:
        return {"url": url, "status": None, "error": f"{type(e).__name__}: {e}",
                "content_length": None, "content_type": None, "final_url": url}
    finally:
        time.sleep(0.25)


def phase_d(candidates):
    ckpt = os.path.join(BASE, "liveness.jsonl")
    done = {}
    if os.path.exists(ckpt):
        with open(ckpt, encoding="utf-8") as f:
            for line in f:
                d = json.loads(line)
                done[d["url"]] = d
    todo = [c for c in candidates if c["url"] not in done]
    log(f"Phase D: liveness: {len(done)} done, {len(todo)} remaining "
        f"(4 workers, 0.25s delay)")
    meta = {c["url"]: c for c in candidates}
    with open(ckpt, "a", encoding="utf-8") as out:
        with cf.ThreadPoolExecutor(max_workers=4) as ex:
            futs = {ex.submit(check_one, c["url"]): c["url"] for c in todo}
            n = 0
            for fut in cf.as_completed(futs):
                res = fut.result()
                res.update({k: meta[res["url"]][k]
                            for k in ("first_ts", "cdx_status", "ext")})
                out.write(json.dumps(res, ensure_ascii=False) + "\n")
                out.flush()
                done[res["url"]] = res
                n += 1
                if n % 200 == 0:
                    log(f"Phase D: {n}/{len(todo)} checked")
    log(f"Phase D: complete: {len(done)} results")
    return done


# ---------------- Phase E: report ----------------
def fmt_size(n):
    if n is None:
        return "不明"
    for unit in ["B", "KB", "MB", "GB"]:
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def phase_e(meta, results):
    alive = [r for r in results.values() if r["status"] == 200]
    dead = [r for r in results.values() if r["status"] != 200]
    alive.sort(key=lambda r: -(r["content_length"] or 0))
    total_bytes = sum(r["content_length"] or 0 for r in alive)
    known = sum(1 for r in alive if r["content_length"] is not None)
    by_ext = collections.Counter(r["ext"] for r in alive)
    by_ext_bytes = collections.Counter()
    for r in alive:
        by_ext_bytes[r["ext"]] += r["content_length"] or 0

    with open("orphans_alive.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["url", "ext", "content_length_bytes", "content_type",
                    "wayback_first_seen", "wayback_status"])
        for r in alive:
            w.writerow([r["url"], r["ext"], r["content_length"],
                        r["content_type"], r["first_ts"], r["cdx_status"]])

    lines = []
    lines.append("# 藤沢市ウェブサイト 未リンクファイル調査結果")
    lines.append("")
    lines.append(f"- チェック日時: {time.strftime('%Y-%m-%d %H:%M:%S')} JST")
    lines.append(f"- 方法: Wayback Machine CDX の記録URL（非html拡張子 {len(EXTS)} 種）と、"
                 f"リンクチェック時のリンク済み集合を差し引きし、候補を低速で生存確認")
    lines.append(f"- Wayback に記録のある非htmlファイル（市ドメイン、ユニーク）: "
                 f"{meta['archived_nonhtml_total']} 件")
    lines.append(f"- 未リンク候補: {len(meta['candidates'])} 件")
    lines.append(f"- 生存確認結果: **200で現存 {len(alive)} 件** ／ "
                 f"消滅・到達不可 {len(dead)} 件")
    lines.append(f"- 現存する未リンクファイルの合計サイズ: "
                 f"**{fmt_size(total_bytes)}**（Content-Length が取れた {known}/{len(alive)} 件の合計。"
                 f"残りはサイズ不明のため実総量はこれ以上）")
    lines.append("")
    lines.append("## 拡張子別の内訳（現存分）")
    lines.append("")
    for e, c in by_ext.most_common():
        lines.append(f"- {e}: {c} 件 ／ {fmt_size(by_ext_bytes[e])}")
    lines.append("")
    lines.append("## サイズの大きい未リンクファイル 上位50件")
    lines.append("")
    for r in alive[:50]:
        ts = r["first_ts"]
        ts_fmt = f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}" if len(ts) >= 8 else ts
        lines.append(f"- {fmt_size(r['content_length'])} ／ Wayback初回記録 {ts_fmt} ／ {r['url']}")
    lines.append("")
    lines.append("## 注意点")
    lines.append("")
    lines.append("- 「未リンク」は「sitemap掲載の7,906ページからリンクされていない」という意味。"
                 "PDF内部リンク、sitemap外ページからのリンク、外部サイトからの直リンクは判定対象外")
    lines.append("- Wayback に一度も記録されなかったファイルは検出できない。"
                 "完全な棚卸しはサーバー側のファイル一覧でのみ可能")
    lines.append("- URLの表記ゆれ（エンコーディング等）で候補に混ざった可能性は残る。"
                 "削除判断は各ファイルの内容と担当課で確認すること")
    lines.append("- 全件リストは orphans_alive.csv を参照")
    with open("report_orphans.md", "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    log(f"Phase E: report written. alive={len(alive)} total={fmt_size(total_bytes)}")


def main():
    log("=== orphan_hunt start ===")
    phase_a()
    failed = phase_b()
    meta = phase_c()
    results = phase_d(meta["candidates"])
    phase_e(meta, results)
    if failed:
        log(f"WARNING: CDX failed extensions (not covered): {failed}")
    log("=== orphan_hunt DONE ===")


if __name__ == "__main__":
    main()
