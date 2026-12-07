# fujisawa-linkcheck

藤沢市公式サイト（https://www.city.fujisawa.kanagawa.jp/）のリンク切れチェックと未リンク（孤児）ファイル調査のスクリプト一式。2026年11月に実施して検証済みのもので、2026年12月の再調査用にそのまま使える。

## 重要な制約（最優先）

- 市のサーバーに負荷をかけないこと。**同時接続は最大4件、リクエスト間隔は0.25秒以上**。スクリプトはすべてこの低速設定で書かれているので、並列数や間隔を上げないこと。
- 作業は数時間〜一晩かかる想定。すべてのスクリプトはチェックポイント（JSONL追記）付きで、中断しても同じコマンドで再開できる。
- スクリプトは検証済みのものをそのまま使うこと。変更が必要な場合は理由を添えて提案し、勝手に書き換えないこと。

## 必要なもの

- Python 3 と `requests`（`pip install requests`）
- 作業は空のディレクトリから始めること。チェックポイント（phase1.jsonl 等）は最初は存在しない状態で実行する。2026年11月のチェックポイントを流用してはいけない。

## 手順

### 1. リンク切れチェック

```sh
python3 crawler.py
```

- サイトマップ（https://www.city.fujisawa.kanagawa.jp/sitemap.xml）の全ページを取得し、ページ内のリンクを抽出して、未取得のリンク先をすべてチェックする。
- 本文に「ご指定のページは見つかりませんでした」を含むページはソフト404として扱う。
- 成果物: `report.md`、`results.json`（チェックポイント: `phase1.jsonl`、`phase2.jsonl`）
- `--report-only` でチェックポイントからレポートだけ再生成できる。

### 2. 未リンク（孤児）ファイル調査

```sh
python3 orphan_hunt.py
```

- フェーズA: フェーズ1の結果から「リンク済みURL集合」を作る。
- フェーズB: Wayback Machine の CDX API（archive.org 相手。市サーバーへの負荷はゼロ）で、市ドメインの非HTMLファイルの記録を拡張子ごとに取得する。
- フェーズC: CDXの記録URLからリンク済み集合を差し引いて未リンク候補を作る。
- フェーズD: 候補を市サーバーに低速で生存確認する。HTTP 200 のものだけが「現存する未リンクファイル」。
- 成果物: `orphans_alive.csv`（列: url, ext, content_length_bytes, content_type, wayback_first_seen, wayback_status）、`report_orphans.md`

### 3. サイトマップ外ページの救済クロール

```sh
python3 rescue_crawl.py
python3 rescue_crawl.py --report
```

- サイトマップは古い方向に偏っている（404を1,281件含む一方で、存在するページを多数載せていない）。サイトマップ外のページからのみリンクされているファイルは、フェーズ2では孤児と誤判定される。
- このスクリプトはサイトマップ掲載ページから到達できる市サイトのHTMLページを幅優先でたどり、見つけた非HTMLファイルを「救済」して孤児リストから差し引く。
- 成果物: `orphans_alive_revised.csv`（`--report` で再生成可）

### 4. リダイレクト別名の除外

```sh
python3 redirect_check.py
python3 rescreen.py
```

- `redirect_check.py` は修正版リストを「転送をたどらない」HEADで再確認し、`redirects.jsonl` に記録する。
- `rescreen.py` はその結果を適用し、転送の別名URLを実ファイルと分離する。
- 成果物: `orphans_alive_final.csv`、`orphans_redirect_aliases.csv`（転送の別名＝削除対象外。必ず残すこと）

### 5. 全リンク証拠での再確認

```sh
python3 recheck_2026-11-23.py
```

- `orphans_alive_final.csv` を、保存済みの全リンク証拠（`phase1.jsonl` と `rescue_files.jsonl`）と突き合わせて再確認し、誤検出を除外する。
- 成果物: `orphans_alive_final_v2.csv`、`orphans_falsepositives_2026-11-23.csv`
- 注意: 出力ファイル名の `2026-11-23` は初回実行時の日付。新しい実行では日付を付け替えること。

## 参考: 前回（2026年11月）の結果

- sitemap 7,906ページ中 1,281件が404（16.2%）、リンク切れは市内169件・外部77件、リダイレクトループ45件、判定不能12,795件。
- 未リンクファイルは最終 **4,165件 / 634.9 MB**。再確認で誤り4件を除外し、転送の別名150件を削除対象から外した。
- 「未リンク」は「sitemap掲載ページからリンクされていない」という意味。PDF内部リンク、sitemap外ページからのリンク、外部サイトからの直リンクは判定対象外。Wayback に一度も記録されなかったファイルは検出できない。
- 削除の判断は各ファイルの内容確認と担当課への確認が必要。
