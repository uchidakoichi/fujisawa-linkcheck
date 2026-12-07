#!/usr/bin/env python3
"""Supplementary crawl to correct the orphan-file hunt.

Problem: the original orphan hunt treated "linked" as "linked from one of
the 7,906 sitemap-listed pages". The sitemap is stale in BOTH directions:
it lists 1,281 dead URLs and omits many live pages (e.g.
/jiti-s2/kurashi/shimin/chiiki/49-matsuri.html). Files linked only from
non-sitemap pages were therefore miscounted as orphans.

This crawl BFS-fetches every city-host HTML page reachable from the
sitemap pages (seeds = non-sitemap HTML targets linked from sitemap
pages), collects every non-HTML city link it finds, and subtracts those
"rescued" files from orphans_alive.csv.

Low speed, same as before: 4 workers, 0.25 s delay per request.
Fully resumable via append-only JSONL checkpoints:
  rescue_pages.jsonl      one line per fetched page (visited set)
  rescue_discovered.jsonl newly discovered page URLs (queue source)
  rescue_files.jsonl      one line per (file link, source page) found
Run with --report to (re)build the revised outputs from checkpoints.
Env RESCUE_LIMIT=N stops after N pages this run (for slice tests).
"""
import json, os, re, sys, time, csv, collections, threading
import concurrent.futures as cf
from urllib.parse import urljoin, urlparse, unquote
from html.parser import HTMLParser

import requests

BASE = os.path.dirname(os.path.abspath(__file__))
os.chdir(BASE)

CITY_HOSTS = {"www.city.fujisawa.kanagawa.jp", "city.fujisawa.kanagawa.jp"}
UA = {"User-Agent": "Mozilla/5.0 (orphan-file research; low-speed)"}
MAX_PAGES = 40000
_lock = threading.Lock()


def log(msg):
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def norm_key(u):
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


def is_page_url(u):
    path = urlparse(u).path.lower()
    return path.endswith(".html") or path.endswith(".cgi") or path.endswith("/")


class LinkParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links = []

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        if tag == "a" and d.get("href"):
            self.links.append(d["href"])
        elif tag == "img" and d.get("src"):
            self.links.append(d["src"])
        elif tag == "script" and d.get("src"):
            self.links.append(d["src"])
        elif tag == "link" and d.get("href"):
            self.links.append(d["href"])


def append_jsonl(path, obj):
    line = json.dumps(obj, ensure_ascii=False)
    with _lock:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")


def load_jsonl(path):
    out = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except json.JSONDecodeError:
                        pass
    return out


def build_seeds():
    cache = "rescue_seeds.json"
    if os.path.exists(cache):
        with open(cache, encoding="utf-8") as f:
            return json.load(f)
    sitemap_keys = set()
    rows = []
    with open("phase1.jsonl", encoding="utf-8") as f:
        for line in f:
            d = json.loads(line)
            rows.append(d)
            sitemap_keys.add(norm_key(d["url"]))
    seeds = {}
    for d in rows:
        if d.get("status") != 200 or not d.get("links"):
            continue
        for href, kind in d["links"]:
            absu = urljoin(d["url"], href).split("#")[0]
            p = urlparse(absu)
            if p.netloc.lower() in CITY_HOSTS and is_page_url(absu):
                if norm_key(absu) not in sitemap_keys:
                    seeds[norm_key(absu)] = absu
    out = sorted(seeds.values())
    with open(cache, "w", encoding="utf-8") as f:
        json.dump(out, f)
    log(f"seeds built: {len(out)} non-sitemap pages linked from sitemap pages")
    return out


def fetch_one(url):
    time.sleep(0.25)
    rec = {"url": url, "status": None, "n_files": 0, "n_pages": 0}
    try:
        r = requests.get(url, headers=UA, timeout=30)
        rec["status"] = r.status_code
        if r.status_code == 200 and "html" in r.headers.get("Content-Type", "html"):
            parser = LinkParser()
            try:
                parser.feed(r.text)
            except Exception:
                pass
            seen_files, seen_pages = set(), set()
            for href in parser.links:
                absu = urljoin(url, href).split("#")[0]
                p = urlparse(absu)
                if p.netloc.lower() not in CITY_HOSTS:
                    continue
                if is_page_url(absu):
                    k = norm_key(absu)
                    if k not in seen_pages:
                        seen_pages.add(k)
                        append_jsonl("rescue_discovered.jsonl", {"url": absu})
                else:
                    k = norm_key(absu)
                    if k not in seen_files:
                        seen_files.add(k)
                        append_jsonl("rescue_files.jsonl",
                                     {"key": k, "url": absu, "source": url})
            rec["n_files"] = len(seen_files)
            rec["n_pages"] = len(seen_pages)
    except Exception as e:
        rec["status"] = f"error:{type(e).__name__}"
    append_jsonl("rescue_pages.jsonl", rec)
    return rec


def crawl():
    seeds = build_seeds()
    limit = int(os.environ.get("RESCUE_LIMIT", "0"))
    done_this_run = 0
    while True:
        pages = load_jsonl("rescue_pages.jsonl")
        visited = {norm_key(r["url"]) for r in pages}
        url_by_key = {}
        for u in seeds:
            url_by_key.setdefault(norm_key(u), u)
        for r in load_jsonl("rescue_discovered.jsonl"):
            url_by_key.setdefault(norm_key(r["url"]), r["url"])
        pending = [url_by_key[k] for k in sorted(set(url_by_key) - visited)]
        log(f"crawl state: visited={len(visited)} known={len(url_by_key)} pending={len(pending)}")
        if not pending:
            log("=== rescue_crawl DONE ===")
            return
        if len(visited) >= MAX_PAGES:
            log(f"MAX_PAGES {MAX_PAGES} reached; stopping")
            return
        batch = pending[:200]
        if limit:
            batch = batch[: max(0, limit - done_this_run)]
            if not batch:
                log(f"RESCUE_LIMIT {limit} reached for this run; exiting (resumable)")
                return
        with cf.ThreadPoolExecutor(max_workers=4) as ex:
            list(ex.map(fetch_one, batch))
        done_this_run += len(batch)
        log(f"batch done: +{len(batch)} pages (visited total ~{len(visited) + len(batch)})")


def fmt_size(n):
    if n is None:
        return "不明"
    if n >= 1e9:
        return f"{n/1e9:.1f} GB"
    if n >= 1e6:
        return f"{n/1e6:.1f} MB"
    if n >= 1e3:
        return f"{n/1e3:.1f} KB"
    return f"{n} B"


def report():
    rescued_src = collections.defaultdict(set)
    for r in load_jsonl("rescue_files.jsonl"):
        rescued_src[r["key"]].add(r["source"])
        rescued_src[unquote(r["key"])].add(r["source"])
    visited = load_jsonl("rescue_pages.jsonl")
    ok_pages = sum(1 for r in visited if r.get("status") == 200)

    with open("orphans_alive.csv", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    rescued, corrected = [], []
    for row in rows:
        k = norm_key(row["url"])
        srcs = rescued_src.get(k) or rescued_src.get(unquote(k))
        if srcs:
            row = dict(row)
            row["rescued_by"] = " | ".join(sorted(srcs))
            rescued.append(row)
        else:
            corrected.append(row)

    def total_size(rs):
        return sum(int(r["content_length_bytes"]) for r in rs if r.get("content_length_bytes"))

    def by_ext(rs):
        c = collections.defaultdict(lambda: [0, 0])
        for r in rs:
            c[r["ext"]][0] += 1
            if r.get("content_length_bytes"):
                c[r["ext"]][1] += int(r["content_length_bytes"])
        return sorted(c.items(), key=lambda kv: -kv[1][0])

    with open("orphans_alive_revised.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["url", "ext", "content_length_bytes",
                                          "content_type", "wayback_first_seen", "wayback_status"])
        w.writeheader()
        for r in corrected:
            w.writerow({k: r.get(k, "") for k in w.fieldnames})
    with open("orphans_rescued.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["url", "ext", "content_length_bytes", "rescued_by"])
        w.writeheader()
        for r in rescued:
            w.writerow({k: r.get(k, "") for k in w.fieldnames})

    top = sorted(corrected, key=lambda r: -(int(r["content_length_bytes"] or 0)))[:50]
    lines = []
    lines.append("# 藤沢市ウェブサイト 未リンクファイル調査結果【追加報告・修正版】")
    lines.append("")
    lines.append(f"- 修正版作成日時: {time.strftime('%Y-%m-%d %H:%M JST')}")
    lines.append("- 修正理由: 初版の「未リンク」は「sitemap.xml掲載の7,906ページからリンクされていない」という定義だったが、sitemap自体が現行サイトの内容を反映しておらず、現役ページが多数未掲載だった（例：自治会セクションの「第49回藤沢市民まつり」ページ）。そのページからリンクされるファイルが未リンクに誤って算入されていた。")
    lines.append(f"- 修正方法: sitemap掲載ページからリンクされる非掲載ページを起点に、サイト内リンクをたどって {len(visited)} ページ（うち200応答 {ok_pages} ページ）を追加クロールし、そこからリンクされるファイルを差し引いた。")
    lines.append("")
    lines.append("## 経緯と説明（なぜ再調査になったか）")
    lines.append("")
    lines.append("- 初版の調査では、サイトのページ一覧として公式サイトの sitemap.xml（検索エンジン向けのページ一覧ファイル）を使用した。")
    lines.append("- しかし報告後に、この sitemap.xml が現在のサイト内容を反映していないことが判明した。既に削除されたページが多数残っている一方、現在公開中のページ（自治会セクションなど）が多数含まれていなかった。サイトのCMSが sitemap を正しく生成・更新できていないためと考えられる。")
    lines.append("- そのため、sitemap に載っていない現役ページからリンクされているファイルまで「未リンク」と誤って数えてしまった。")
    lines.append("- 本追加報告では、sitemap に依存せず、サイト内のリンクを実際にたどる方法で再調査し、数値を訂正する。")
    lines.append("- なお、sitemap の不備そのものは、先のリンクチェック報告（sitemap掲載URLの16%が404だった件）と同根であり、CMSベンダーへの確認事項である。")
    lines.append("")
    lines.append("## 数値の訂正")
    lines.append("")
    lines.append(f"- 初版: 現存する未リンクファイル {len(rows)} 件 ／ 合計 {fmt_size(total_size(rows))}")
    lines.append(f"- 実際はリンクされていた（誤算入）: {len(rescued)} 件 ／ {fmt_size(total_size(rescued))}")
    lines.append(f"- **修正版: 現存する未リンクファイル {len(corrected)} 件 ／ 合計 {fmt_size(total_size(corrected))}**（Content-Lengthが取れた分の合計。サイズ不明分があるため実総量はこれ以上）")
    lines.append("")
    lines.append("## 拡張子別の内訳（修正版・現存分）")
    lines.append("")
    for ext, (n, sz) in by_ext(corrected):
        lines.append(f"- {ext}: {n} 件 ／ {fmt_size(sz)}")
    lines.append("")
    lines.append("## サイズの大きい未リンクファイル 上位50件（修正版）")
    lines.append("")
    for r in top:
        sz = int(r["content_length_bytes"]) if r.get("content_length_bytes") else None
        lines.append(f"- {fmt_size(sz)} ／ {r['url']}")
    lines.append("")
    lines.append("## sitemap.xmlそのものへの対応（根本原因への選択肢）")
    lines.append("")
    lines.append("今回の誤算入の根本原因は、sitemap.xmlが現在のサイト内容どおりに生成・更新されていないことにある。今後の対応として次の選択肢がある。")
    lines.append("")
    lines.append("- 選択肢A（本命）：CMSにsitemap.xmlを正しく生成させる。削除済み・非公開ページを除外し、現行ページのみで再生成できるか、ベンダー（CMS-8341／グローバルデザイン社）に確認する。あわせて、先のリンクチェックで判明した「sitemap掲載URLの16%（1,281件）が404」という問題も同じ対応で解消する。")
    lines.append("- 選択肢B（暫定）：正しく生成できない間は、sitemap.xmlをいったん削除する方が、間違った目次を置き続けるよりまだ良い。検索エンジンは目次が無くてもページ同士のリンクをたどってページを発見でき（Google公式の案内）、市民の閲覧にも影響はない。一方、現状の目次は存在しないページを1,281件も案内し続けており、検索エンジンの巡回の空振りという点では「無い」状態より不利である。")
    lines.append("- 選択肢Bを取る場合の作業：(1) 削除前に現在のsitemap.xmlのコピーを保管する（過去のページ構成の記録として棚卸し資料になる）。(2) Google Search Consoleでsitemapを送信している場合は、その登録もあわせて削除する（ファイルだけ消すと取得エラーが表示され続ける）。(3) robots.txtは本市サイトに存在しない（2026-11-20確認で404）ため、そちらの後始末は不要である。")
    lines.append("- なお本市のサイトはページ数が多いため、正しいsitemapがあること自体のメリットは本来大きい。選択肢Bは「正しく作れるようになるまでの間」の暫定対応と位置づける。")
    lines.append("")
    lines.append("## 注意点")
    lines.append("")
    lines.append("- 「未リンク」は「サイト内のHTMLページ（sitemap掲載＋リンクで辿れる範囲）からリンクされていない」という意味。PDF内部リンクと外部サイトからの直リンクは判定対象外")
    lines.append("- Wayback Machineに一度も記録されなかったファイルは検出できない。完全な棚卸しはサーバー側のファイル一覧でのみ可能")
    lines.append("- 削除判断は各ファイルの内容と担当課で確認すること")
    lines.append("- 誤算入だったファイルの全件は orphans_rescued.csv、修正後の未リンク全件は orphans_alive_revised.csv を参照")
    with open("report_orphans_revised.md", "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    log(f"report written: corrected={len(corrected)} rescued={len(rescued)} corrected_total={fmt_size(total_size(corrected))}")


if __name__ == "__main__":
    if "--report" in sys.argv:
        report()
    else:
        crawl()
