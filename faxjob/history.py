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
