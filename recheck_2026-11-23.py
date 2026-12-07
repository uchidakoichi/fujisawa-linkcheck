#!/usr/bin/env python3
"""Re-check orphans_alive_final.csv against ALL link evidence in stored crawl data.
Evidence: phase1.jsonl (sitemap crawl, full link lists) + rescue_files.jsonl (source->file pairs).
Outputs: orphans_alive_final_v2.csv (cleaned), orphans_falsepositives_2026-11-23.csv (removed + sources).
"""
import csv, json
from urllib.parse import urlparse, urljoin, unquote

def norm(u):
    p = urlparse(u)
    host = p.netloc.lower()
    if host.startswith("www."): host = host[4:]
    k = host + unquote(p.path)
    if p.query: k += "?" + p.query
    return k

# --- evidence: target norm -> set of source page urls ---
evidence = {}
# phase1: full link lists per page
for line in open("phase1.jsonl", encoding="utf-8"):
    try: d = json.loads(line)
    except: continue
    if d.get("status") != 200 or not d.get("links"): continue
    src = d.get("final_url") or d.get("url")
    for href, kind in d["links"]:
        absu = urljoin(d["url"], href).split("#")[0]
        if "city.fujisawa.kanagawa.jp" in urlparse(absu).netloc.lower():
            evidence.setdefault(norm(absu), set()).add(src)
# rescue: source->file pairs (key is host+path)
for line in open("rescue_files.jsonl", encoding="utf-8"):
    try: d = json.loads(line)
    except: continue
    k = d.get("key")
    if k and d.get("source"):
        host, _, path = k.partition("/")
        if host.startswith("www."): host = host[4:]
        evidence.setdefault(host + "/" + unquote(path), set()).add(d["source"])

rows = list(csv.DictReader(open("orphans_alive_final.csv", encoding="utf-8")))
false_pos, clean = [], []
for r in rows:
    srcs = evidence.get(norm(r["url"]))
    if srcs:
        false_pos.append((r, sorted(srcs)))
    else:
        clean.append(r)

def total_bytes(rs): return sum(int(r["content_length_bytes"] or 0) for r in rs)

with open("orphans_falsepositives_2026-11-23.csv", "w", newline="", encoding="utf-8") as f:
    w = csv.writer(f); w.writerow(["url","ext","content_length_bytes","note_in_final_list","linked_from"])
    for r, srcs in sorted(false_pos, key=lambda x: -int(x[0]["content_length_bytes"] or 0)):
        w.writerow([r["url"], r["ext"], r["content_length_bytes"], r.get("note",""), " | ".join(srcs)])
with open("orphans_alive_final_v2.csv", "w", newline="", encoding="utf-8") as f:
    w = csv.DictWriter(f, fieldnames=["url","ext","content_length_bytes","content_type","wayback_first_seen","wayback_status","note"])
    w.writeheader()
    for r in sorted(clean, key=lambda r: -int(r["content_length_bytes"] or 0)):
        w.writerow({k: r.get(k,"") for k in ["url","ext","content_length_bytes","content_type","wayback_first_seen","wayback_status","note"]})

from collections import Counter
note_kinds = Counter(("旧URL転送経由" if (r.get("note") or "").startswith("旧URL") else "その他") for r,_ in false_pos)
print(json.dumps({
  "final_list_rows": len(rows),
  "false_positives": len(false_pos), "false_pos_MB": round(total_bytes([r for r,_ in false_pos])/1e6,1),
  "false_pos_by_note": dict(note_kinds),
  "clean_rows": len(clean), "clean_MB": round(total_bytes(clean)/1e6,1),
}, ensure_ascii=False, indent=1))
print("--- top false positives ---")
for r, srcs in sorted(false_pos, key=lambda x: -int(x[0]["content_length_bytes"] or 0))[:10]:
    print(f'{int(r["content_length_bytes"] or 0)/1e6:.1f}MB  {r["url"]}  <- {srcs[0]}')
