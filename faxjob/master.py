"""ファイル名別 設定マスタ（CSV）の読み込みと検証。

CSV列（1行目は見出し）:
  ファイル名  : 照合する名前（拡張子を除く）
  一致方法    : 完全一致 / 前方一致（省略時は完全一致）
  用紙サイズ  : A4 / A3 / 自動（自動＝PDFのページに合わせる。画像はA4）
  印刷方向    : 縦 / 横 / 自動（自動＝原稿の縦横に合わせる）
  倍率        : 自動（用紙に収まる最大）または 数値%（例 135 ＝ 元の大きさの135%）
  フォルダ    : 送るファイルがあるフォルダ（空欄＝設定の送信フォルダ）
  対象形式    : PDF / JPEG / PNG を「/」区切りで（空欄＝3種類すべて）
  有効        : 1 / 0（省略時は1）

ファイルを追加したい時は、この表に1行足すだけでよい（拡張性）。
Excelで編集できるよう UTF-8（BOM付き可）で読む。
"""
from __future__ import annotations

import csv
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from .layout import ORIENTATIONS, PAPER_MM

REQUIRED_COLUMNS = ("ファイル名", "用紙サイズ", "印刷方向")
FORBIDDEN_CHARS = set('\\/:*?"<>|')
AUTO = "自動"
MATCH_EXACT = "完全一致"
MATCH_PREFIX = "前方一致"
MIN_SCALE, MAX_SCALE = 10.0, 400.0


def normalize_name(name: str) -> str:
    """照合用の正規化。NFC のみ行い、空白の除去や大小変換はしない。"""
    return unicodedata.normalize("NFC", name)


def _norm_folder(p: Path | None) -> str | None:
    return None if p is None else unicodedata.normalize("NFC", str(p)).rstrip("\\/").lower()


@dataclass(frozen=True)
class MasterEntry:
    name: str                    # ファイル名（完全一致）または先頭部分（前方一致）
    size: str                    # "A4" / "A3" / "自動"
    orientation: str             # "縦" / "横" / "自動"
    match: str = MATCH_EXACT
    scale: float | None = None   # None=自動（用紙に合わせる）、数値=元の大きさの %
    folder: Path | None = None   # None=設定の送信フォルダ
    kinds: tuple[str, ...] | None = None  # 送る形式（None=PDF/JPEG/PNG すべて）

    def matches(self, stem: str) -> bool:
        s = normalize_name(stem)
        return s == self.name if self.match == MATCH_EXACT else s.startswith(self.name)

    def describe(self) -> str:
        scale = "倍率自動" if self.scale is None else f"倍率{self.scale:g}%"
        how = "" if self.match == MATCH_EXACT else "（前方一致）"
        kinds = "" if not self.kinds else "・" + "/".join(self.kinds) + "のみ"
        return f"{self.size} {self.orientation} {scale}{how}{kinds}"


@dataclass
class Master:
    entries: list[MasterEntry]
    problems: list[str]

    def folders(self, default: Path) -> list[Path]:
        """走査するフォルダ（重複なし、表の順）。"""
        out: list[Path] = []
        seen: set[str] = set()
        for e in self.entries:
            f = e.folder or default
            k = _norm_folder(f)
            if k not in seen:
                seen.add(k)
                out.append(f)
        return out

    def lookup(self, stem: str, folder: Path | None = None, default: Path | None = None) -> MasterEntry | None:
        """完全一致を優先し、次に最も長い前方一致の行を返す。folder を渡すとそのフォルダ用の行だけを見る。"""
        cands = self.entries
        if folder is not None:
            k = _norm_folder(folder)
            cands = [e for e in cands if _norm_folder(e.folder or default) == k]
        exact = [e for e in cands if e.match == MATCH_EXACT and e.matches(stem)]
        if exact:
            return exact[0]
        prefix = sorted((e for e in cands if e.match == MATCH_PREFIX and e.matches(stem)),
                        key=lambda e: len(e.name), reverse=True)
        return prefix[0] if prefix else None


def parse_scale(text: str) -> float | None:
    """「自動」/空欄 → None、「135」「135%」→ 135.0。不正なら ValueError。"""
    t = (text or "").strip().replace("％", "%")
    if t in ("", AUTO):
        return None
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*%?", t)
    if not m:
        raise ValueError(f"倍率「{text}」は 自動 か 数値（例 135）で指定してください")
    v = float(m.group(1))
    if not MIN_SCALE <= v <= MAX_SCALE:
        raise ValueError(f"倍率 {v:g}% は {MIN_SCALE:g}〜{MAX_SCALE:g}% の範囲外です")
    return v


def load_master(path: Path) -> Master:
    entries: list[MasterEntry] = []
    problems: list[str] = []
    seen: set[tuple] = set()
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        missing = [c for c in REQUIRED_COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            raise ValueError(f"マスタ {path} に必須列がありません: {', '.join(missing)}")
        for lineno, row in enumerate(reader, start=2):
            get = lambda k: (row.get(k) or "").strip()
            name = normalize_name(row.get("ファイル名") or "")
            size = get("用紙サイズ").upper().replace("自動", AUTO)
            orient = get("印刷方向")
            match = get("一致方法") or MATCH_EXACT
            enabled = get("有効") or "1"
            folder_text = get("フォルダ")
            where = f"{path.name} {lineno}行目"
            if not name.strip():
                problems.append(f"{where}: ファイル名が空のため無視")
                continue
            if name != name.strip():
                problems.append(f"{where}: 「{name}」の前後に空白があります（そのまま照合します）")
            if FORBIDDEN_CHARS & set(name):
                problems.append(f"{where}: 「{name}」にファイル名に使えない文字が含まれるため無視")
                continue
            if size not in (*PAPER_MM, AUTO):
                problems.append(f"{where}: 用紙サイズ「{size}」は A4/A3/自動 以外のため無視")
                continue
            if orient not in (*ORIENTATIONS, AUTO):
                problems.append(f"{where}: 印刷方向「{orient}」は 縦/横/自動 以外のため無視")
                continue
            if match not in (MATCH_EXACT, MATCH_PREFIX):
                problems.append(f"{where}: 一致方法「{match}」は 完全一致/前方一致 以外のため無視")
                continue
            try:
                scale = parse_scale(get("倍率"))
            except ValueError as exc:
                problems.append(f"{where}: {exc}のため無視")
                continue
            if enabled not in ("1", "0"):
                problems.append(f"{where}: 有効「{enabled}」は 1/0 以外のため無視")
                continue
            folder = Path(folder_text) if folder_text else None
            kinds_text = get("対象形式").upper().replace("JPG", "JPEG").replace("／", "/")
            kinds = tuple(k.strip() for k in kinds_text.split("/") if k.strip()) or None
            if kinds and not set(kinds) <= {"PDF", "JPEG", "PNG"}:
                problems.append(f"{where}: 対象形式「{get('対象形式')}」は PDF/JPEG/PNG の組み合わせで指定してください。無視")
                continue
            key = (name, match, _norm_folder(folder))
            if key in seen:
                problems.append(f"{where}: 「{name}」が重複しています。後の行は無視")
                continue
            seen.add(key)
            if enabled == "0":
                continue
            entries.append(MasterEntry(name, size, orient, match, scale, folder, kinds))
    return Master(entries, problems)
