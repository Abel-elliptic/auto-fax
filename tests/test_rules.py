"""ファイルごとの用紙・向き・倍率、前方一致、フォルダ別の指定のテスト。"""
from pathlib import Path

import pytest
from reportlab.lib.pagesizes import A4, landscape
from reportlab.pdfgen import canvas

from faxjob import scanner
from faxjob.layout import MM_PER_INCH, Paper
from faxjob.master import MATCH_PREFIX, load_master, parse_scale
from faxjob.render import Layout, RenderOptions, render_pdf, resolve_paper

HEAD = "ファイル名,一致方法,用紙サイズ,印刷方向,倍率,フォルダ,有効\n"


def write(tmp_path: Path, body: str) -> Path:
    p = tmp_path / "master.csv"
    p.write_text(HEAD + body, encoding="utf-8-sig")
    return p


def test_parse_scale():
    assert parse_scale("") is None and parse_scale("自動") is None
    assert parse_scale("135") == 135.0 and parse_scale("135%") == 135.0 and parse_scale("135％") == 135.0
    for bad in ("abc", "5", "500"):
        with pytest.raises(ValueError):
            parse_scale(bad)


def test_master_new_columns_and_legacy(tmp_path):
    m = load_master(write(tmp_path, "自社保証会社_マイソク_,前方一致,A3,横,135,,1\n請求書,,自動,自動,,,1\n"))
    e = m.entries[0]
    assert (e.match, e.size, e.orientation, e.scale) == (MATCH_PREFIX, "A3", "横", 135.0)
    assert e.describe() == "A3 横 倍率135%（前方一致）"
    assert m.entries[1].describe() == "自動 自動 倍率自動"
    # 旧形式（一致方法・倍率・フォルダ列なし）も読める
    legacy = tmp_path / "old.csv"
    legacy.write_text("ファイル名,用紙サイズ,印刷方向,有効\n請求書,A4,縦,1\n", encoding="utf-8-sig")
    [old] = load_master(legacy).entries
    assert (old.match, old.scale, old.folder) == ("完全一致", None, None)


def test_master_bad_scale_is_reported(tmp_path):
    m = load_master(write(tmp_path, "a,完全一致,A4,縦,abc,,1\nb,あいまい,A4,縦,,,1\n"))
    assert m.entries == [] and len(m.problems) == 2


def test_lookup_exact_beats_prefix_and_longest_prefix_wins(tmp_path):
    m = load_master(write(tmp_path,
        "自社,前方一致,A4,縦,,,1\n自社保証会社_マイソク_,前方一致,A3,横,135,,1\n自社保証会社_マイソク_特別,完全一致,A4,横,,,1\n"))
    assert m.lookup("自社保証会社_マイソク_20261203").scale == 135.0
    assert m.lookup("自社保証会社_マイソク_特別").size == "A4"
    assert m.lookup("自社その他").size == "A4" and m.lookup("自社その他").orientation == "縦"
    assert m.lookup("他社") is None


def test_scan_rule_folder_lists_only_matching(tmp_path):
    default = tmp_path / "送信"; default.mkdir()
    shared = tmp_path / "共有フォルダ"; shared.mkdir()
    for n in ("自社保証会社_マイソク_A.pdf", "自社保証会社_マイソク_B.PDF", "関係ない資料.pdf", "自社保証会社_マイソク_表.xlsx"):
        (shared / n).write_bytes(b"x")
    (default / "請求書.pdf").write_bytes(b"x")
    (default / "未登録.pdf").write_bytes(b"x")
    m = load_master(write(tmp_path, f"自社保証会社_マイソク_,前方一致,A3,横,135,{shared},1\n請求書,完全一致,A4,縦,,,1\n"))
    r = {c.path.name: c for c in scanner.scan(default, m)}
    assert r["自社保証会社_マイソク_A.pdf"].will_send and r["自社保証会社_マイソク_B.PDF"].will_send
    assert "関係ない資料.pdf" not in r                        # 共有フォルダの無関係なファイルは出さない
    assert r["自社保証会社_マイソク_表.xlsx"].status == scanner.SKIP_EXT
    assert r["請求書.pdf"].will_send
    assert r["未登録.pdf"].status == scanner.SKIP_UNREGISTERED  # 既定の送信フォルダでは未登録も表示


def test_scan_missing_rule_folder(tmp_path):
    m = load_master(write(tmp_path, f"x,前方一致,A3,横,135,{tmp_path / 'ない'},1\n"))
    [c] = scanner.scan(tmp_path / "送信", m)
    assert c.status == scanner.SKIP_FOLDER


def test_resolve_paper_auto_and_fixed():
    assert resolve_paper(Layout("A3", "横", 135), 297, 210)[0] == Paper("A3", "横")
    assert resolve_paper(Layout("自動", "自動"), 210, 297)[0] == Paper("A4", "縦")
    assert resolve_paper(Layout("自動", "横"), 297, 420)[0] == Paper("A3", "横")


def _black_pdf(path: Path, size):
    c = canvas.Canvas(str(path), pagesize=size)
    c.setFillGray(0)
    c.rect(0, 0, size[0], size[1], fill=1, stroke=0)   # ページ全体を黒く塗る＝描画範囲が分かる
    c.showPage()
    c.save()


def _black_mm(page, dpi):
    bbox = page.image.point(lambda v: 255 - v).getbbox()
    return ((bbox[2] - bbox[0]) / dpi * MM_PER_INCH, (bbox[3] - bbox[1]) / dpi * MM_PER_INCH)


def test_render_a4_landscape_at_135_on_a3_landscape(tmp_path):
    pdf = tmp_path / "自社保証会社_マイソク_x.pdf"
    _black_pdf(pdf, landscape(A4))
    opt = RenderOptions(dpi=100, margin_mm=5)
    [page] = render_pdf(pdf, Layout("A3", "横", 135.0), opt)
    assert page.paper == Paper("A3", "横")
    w, h = _black_mm(page, 100)
    assert abs(w - 297 * 1.35) < 2 and abs(h - 210 * 1.35) < 2   # 元の大きさの135%
    assert page.scale_desc == "原寸比 135%" and not page.notes


def test_render_scale_too_big_shrinks_with_note(tmp_path):
    pdf = tmp_path / "big.pdf"
    _black_pdf(pdf, landscape(A4))
    [page] = render_pdf(pdf, Layout("A4", "横", 200.0), RenderOptions(dpi=100, margin_mm=5))
    assert any("収まらない" in n for n in page.notes)
    w, _ = _black_mm(page, 100)
    assert w <= 297 + 1          # 倍率指定時は余白なしで用紙いっぱいまで


def test_render_a4_landscape_at_100_keeps_full_size(tmp_path):
    pdf = tmp_path / "最新空室情報_1203.pdf"
    _black_pdf(pdf, landscape(A4))
    [page] = render_pdf(pdf, Layout("A4", "横", 100.0), RenderOptions(dpi=100, margin_mm=5))
    w, h = _black_mm(page, 100)
    assert abs(w - 297) < 2 and abs(h - 210) < 2 and not page.notes   # 縮小されない


def test_kinds_column_limits_to_pdf(tmp_path):
    folder = tmp_path / "最新空室情報"; folder.mkdir()
    for n in ("最新空室情報_A.pdf", "最新空室情報_B.png", "最新空室情報まとめ.xlsx", "他の資料.pdf"):
        (folder / n).write_bytes(b"x")
    csv = tmp_path / "k.csv"
    csv.write_text("ファイル名,一致方法,用紙サイズ,印刷方向,倍率,フォルダ,有効,対象形式\n"
                   f"最新空室情報,前方一致,A4,横,100,{folder},1,PDF\n", encoding="utf-8-sig")
    m = load_master(csv)
    assert m.entries[0].kinds == ("PDF",)
    assert m.entries[0].describe() == "A4 横 倍率100%（前方一致）・PDFのみ"
    r = {c.path.name: c for c in scanner.scan(tmp_path / "送信", m)}
    assert r["最新空室情報_A.pdf"].will_send
    assert r["最新空室情報_B.png"].status == scanner.SKIP_EXT      # PDFのみの行
    assert r["最新空室情報まとめ.xlsx"].status == scanner.SKIP_EXT
    assert "他の資料.pdf" not in r


def test_kinds_column_rejects_unknown(tmp_path):
    csv = tmp_path / "k.csv"
    csv.write_text("ファイル名,用紙サイズ,印刷方向,対象形式\nx,A4,縦,DOCX\n", encoding="utf-8-sig")
    m = load_master(csv)
    assert m.entries == [] and "対象形式" in m.problems[0]


def test_real_config_master_loads_with_memo_column():
    m = load_master(Path(__file__).parent.parent / "config" / "master.csv")
    assert m.problems == []
    assert [e.describe() for e in m.entries] == ["A4 横 倍率100%（前方一致）・PDFのみ", "A3 横 倍率145%（前方一致）"]
    assert str(m.entries[0].folder).endswith("最新空室情報")
