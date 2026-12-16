"""送信履歴（CSV）。元のファイルは動かさず、送った記録だけを残す。Excelで開けるよう UTF-8（BOM付き）。"""
from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path

COLUMNS = ["日時", "モード", "結果", "宛先", "ファイル", "ページ数", "SHA-256", "備考"]


def append(path: Path, *, mode: str, result: str, destination: str, files: list[tuple[str, int, str]], note: str = "") -> None:
    """files: (ファイルのフルパス, ページ数, SHA-256) のリスト。1ファイル1行で書く。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(path, "a", encoding="utf-8-sig" if new else "utf-8", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(COLUMNS)
        for name, pages, sha in files:
            w.writerow([now, mode, result, destination, name, pages, sha, note])


RUN_COLUMNS = ["実行日時", "区分", "結果", "宛先", "宛先の詳細", "印刷キュー", "ファイル", "用紙・倍率の指定", "ページ数", "SHA-256", "備考"]


def write_run_csv(target_dir: Path | None, fallback_dir: Path, report: dict) -> tuple[Path, str]:
    """1回の実行結果を新しいCSVファイルに保存する（Googleドライブのフォルダなど）。

    保存できなかった時は fallback_dir（PC内のログフォルダ）に保存し、理由を返す。
    report: started(datetime), kind, outcome, destination, dest_detail, files[(path, desc, pages, sha)], note
    """
    started = report.get("started") or datetime.now()
    name = f"FAX送信結果_{started:%Y%m%d_%H%M%S}.csv"
    rows = []
    files = report.get("files") or [("", "", "", "")]
    for path, desc, pages, sha in files:
        rows.append([f"{started:%Y-%m-%d %H:%M:%S}", report.get("kind", ""), report.get("outcome", ""),
                     report.get("destination", ""), report.get("dest_detail", ""), report.get("queue", ""), path, desc, pages, sha,
                     report.get("note", "")])
    reason = ""
    for d in ([target_dir] if target_dir else []) + [fallback_dir]:
        try:
            d.mkdir(parents=True, exist_ok=True)
            out = d / name
            with open(out, "w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f)
                w.writerow(RUN_COLUMNS)
                w.writerows(rows)
            return out, reason
        except OSError as exc:
            reason = f"{d} に保存できませんでした（{exc}）。PC内のログフォルダに保存します"
    raise OSError(reason)
