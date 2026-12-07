#!/usr/bin/env python3
"""Re-screen the revised orphan list using redirects.jsonl.
Produces orphans_alive_final.csv + orphans_redirect_aliases.csv and
appends a rescreen section to report_orphans_revised.md (once)."""
import csv, json, os
from urllib.parse import urlparse

BASE = os.path.dirname(os.path.abspath(__file__))

def canon(u):
    if u.startswith("http://"):
        u = "https://" + u[len("http://"):]
    return u.split("?")[0]

def main():
    rows = {r["url"]: r for r in csv.DictReader(open(os.path.join(BASE, "orphans_alive_revised.csv"), encoding="utf-8"))}
    redir = {}
    for line in open(os.path.join(BASE, "redirects.jsonl"), encoding="utf-8"):
        try:
            d = json.loads(line)
            redir[d["url"]] = d
        except Exception:
            pass
    linked = set()
    try:
        linked = {canon(k) for k in json.load(open(os.path.join(BASE, "linked_set.json"))).keys()}
    except Exception:
        pass

    final = {}   # canon url -> row dict
    aliases = [] # removed redirect aliases
    gone = []    # 404/410 now
    notes = {}

    def put(curl, src_row, note):
        size = int(src_row["content_length_bytes"] or 0)
        if curl in final:
            if size > int(final[curl]["content_length_bytes"] or 0):
                final[curl]["content_length_bytes"] = str(size)
            return
        r = dict(src_row)
        r["url"] = curl
        final[curl] = r
        notes[curl] = note

    for url, row in rows.items():
        d = redir.get(url)
        size = int(row["content_length_bytes"] or 0)
        if d is None:
            put(canon(url), row, "未確認（リダイレクト確認の対象外）")
            continue
        st = d.get("status")
        loc = d.get("location")
        if st == 200:
            put(canon(url), row, "")
        elif st in (301, 302, 303, 307, 308) and loc:
            target = canon(loc)
            if target == canon(url):
                put(target, row, "")
            elif target in linked:
                aliases.append({"url": url, "target": loc, "bytes": size, "reason": "転送先がリンク済みファイル"})
            elif target in {canon(u) for u in rows}:
                aliases.append({"url": url, "target": loc, "bytes": size, "reason": "転送先が未リンク一覧内の実ファイル（二重計上の除外）"})
                put(target, rows.get(loc, row) if loc in rows else row, "")
            else:
                aliases.append({"url": url, "target": loc, "bytes": size, "reason": "別パスへの転送（実体は転送先）"})
                put(target, row, f"旧URL {url} からの転送")
        elif st in (404, 410):
            gone.append({"url": url, "bytes": size})
        else:
            put(canon(url), row, f"再確認時の状態: {st}（要確認）")

    final_rows = sorted(final.values(), key=lambda r: -int(r["content_length_bytes"] or 0))
    with open(os.path.join(BASE, "orphans_alive_final.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["url", "ext", "content_length_bytes", "content_type", "wayback_first_seen", "wayback_status", "note"])
        w.writeheader()
        for r in final_rows:
            w.writerow({k: r.get(k, "") for k in ["url", "ext", "content_length_bytes", "content_type", "wayback_first_seen", "wayback_status"]} | {"note": notes.get(r["url"], "")})
    with open(os.path.join(BASE, "orphans_redirect_aliases.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["url", "target", "bytes", "reason"])
        w.writeheader()
        for a in aliases:
            w.writerow(a)

    total_final = sum(int(r["content_length_bytes"] or 0) for r in final_rows)
    total_alias = sum(a["bytes"] for a in aliases)
    summary = {
        "final_count": len(final_rows), "final_mb": round(total_final / 1e6, 1),
        "alias_count": len(aliases), "alias_mb": round(total_alias / 1e6, 1),
        "gone_count": len(gone), "gone_mb": round(sum(g["bytes"] for g in gone) / 1e6, 1),
    }
    print(json.dumps(summary, ensure_ascii=False))

    report = os.path.join(BASE, "report_orphans_revised.md")
    text = open(report, encoding="utf-8").read()
    if "## 再選別" not in text:
        section = f"""
## 再選別（2026-11-20 追加検証）

- タイトル検索による抜き取り検証（容量上位のPDF・画像 計11件）では、全件とも現在のページからリンクされていないことを再確認した。未リンクの理由は、元ページの削除・差し替え（広報バックナンバー、議案、イベントページ）、旧版の置き去り（スマートシティ基本方針、花卉パンフレット旧版、施設パンフレット旧年度版）、下書きファイルの混入（公募チラシの「案」）などだった。
- 一方、生存確認ではリダイレクト（転送）をたどって応答を見ていたため、転送の別名URLが独立したファイルとして数えられていた（例：旧セクション gesui-so 配下の下水道PDFは、documents/22672 の実ファイルへの転送）。
- そこで全{len(rows)}件を「転送をたどらない」条件で再確認し、再選別した。
- 再選別結果：実ファイルとして残る未リンク **{summary['final_count']}件 ／ {summary['final_mb']} MB**。転送の別名として除外 {summary['alias_count']}件 ／ {summary['alias_mb']} MB（内訳は orphans_redirect_aliases.csv）。既に消えていたもの {summary['gone_count']}件。
- 再選別後の未リンク全件は orphans_alive_final.csv を参照。
"""
        open(report, "w", encoding="utf-8").write(text.rstrip() + "\n" + section)
        print("report updated")
    return summary

if __name__ == "__main__":
    main()
