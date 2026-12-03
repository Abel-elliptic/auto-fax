"""PDF・画像を、FAX用のモノクロページ画像（A4/A3・縦横）に変換する。

送信はしない。ここで作った画像を、後の工程でFAXドライバーへ出力する想定。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageOps

from .layout import MM_PER_INCH, PT_PER_INCH, Paper, paper_for_pdf_page, pt_to_mm


@dataclass
class RenderOptions:
    dpi: int = 200
    margin_mm: float = 5.0
    mono_mode: str = "text"       # "text"=しきい値で二値化 / "photo"=誤差拡散ディザ
    threshold: int = 160          # text モードのしきい値 (0-255)
    pdf_layout: str = "auto"      # 廃止（マスタの用紙サイズ・印刷方向の「自動」を使う）。古い設定ファイル互換のため残す


@dataclass
class RenderedPage:
    number: int
    paper: Paper
    image: Image.Image            # mode "1"（白黒）
    source_desc: str              # 元ページの寸法など
    scale_desc: str               # 拡大縮小率
    notes: list[str] = field(default_factory=list)


def _margin_mm(layout: "Layout | None", opt: RenderOptions) -> float:
    """倍率を数値で指定した行は余白を取らず用紙全体を使う（100%指定のA4原稿をA4で原寸のまま送れるように）。"""
    return 0.0 if layout is not None and layout.scale is not None else opt.margin_mm


def _box_px(paper: Paper, opt: RenderOptions, margin_mm: float | None = None) -> tuple[int, int, int, int]:
    pw, ph = paper.px(opt.dpi)
    m = round((opt.margin_mm if margin_mm is None else margin_mm) / MM_PER_INCH * opt.dpi)
    return pw, ph, pw - 2 * m, ph - 2 * m


def _to_mono(img: Image.Image, opt: RenderOptions) -> Image.Image:
    gray = img.convert("L")
    if opt.mono_mode == "photo":
        return gray.convert("1")  # Pillow 既定は Floyd–Steinberg ディザ
    t = opt.threshold
    return gray.point(lambda v: 255 if v >= t else 0, mode="1")


def _compose(content: Image.Image, paper: Paper, opt: RenderOptions, x: int, y: int,
             margin_mm: float | None = None) -> Image.Image:
    pw, ph, bw, _ = _box_px(paper, opt, margin_mm)
    m = (pw - bw) // 2
    canvas = Image.new("L", (pw, ph), 255)
    canvas.paste(content.convert("L"), (m + x, m + y))
    return _to_mono(canvas, opt)


@dataclass(frozen=True)
class Layout:
    """1ファイル分の出力指定（マスタの1行から作る）。"""
    size: str = "自動"            # "A4" / "A3" / "自動"
    orientation: str = "自動"     # "縦" / "横" / "自動"
    scale: float | None = None    # None=用紙に収まる最大、数値=元の大きさの %


def resolve_paper(layout: Layout, src_w_mm: float | None, src_h_mm: float | None) -> tuple[Paper, list[str]]:
    """用紙サイズ・向きを決める。「自動」は原稿の大きさ・縦横から決める（寸法不明ならA4）。"""
    notes: list[str] = []
    if src_w_mm and src_h_mm:
        auto, warn = paper_for_pdf_page(src_w_mm / MM_PER_INCH * PT_PER_INCH, src_h_mm / MM_PER_INCH * PT_PER_INCH)
    else:
        auto, warn = Paper("A4", "横" if (src_w_mm or 0) > (src_h_mm or 0) else "縦"), None
    size = auto.size if layout.size == "自動" else layout.size
    orient = auto.orientation if layout.orientation == "自動" else layout.orientation
    if warn and layout.size == "自動" and layout.scale is None:
        notes.append(warn)
    return Paper(size, orient), notes


def _placement(src_w_px: float, src_h_px: float, natural_px_per_unit: float, layout: Layout,
               box_w: int, box_h: int) -> tuple[float, list[str]]:
    """元の大きさ（単位あたりの出力ピクセル natural_px_per_unit）と倍率から、実際の倍率（単位→ピクセル）を決める。"""
    notes: list[str] = []
    fit = min(box_w / src_w_px, box_h / src_h_px)
    if layout.scale is None:
        return fit, notes
    want = natural_px_per_unit * layout.scale / 100.0
    if want <= fit * 1.005:          # 0.5%以内のはみ出しは寸法の端数とみなし、用紙ぴったりに合わせる
        return min(want, fit), notes
    if want > fit:
        notes.append(f"倍率{layout.scale:g}%では用紙に収まらないため、{fit / natural_px_per_unit * 100:.0f}% に縮小")
        return fit, notes
    return want, notes


def render_pdf(path: Path, layout: Layout, opt: RenderOptions) -> list[RenderedPage]:
    import pypdfium2 as pdfium

    pages: list[RenderedPage] = []
    doc = pdfium.PdfDocument(str(path))
    try:
        for i in range(len(doc)):
            page = doc[i]
            w_pt, h_pt = page.get_size()  # /Rotate 反映後の見た目の寸法
            rotation = page.get_rotation()
            paper, notes = resolve_paper(layout, pt_to_mm(w_pt), pt_to_mm(h_pt))
            if (w_pt > h_pt) != (paper.orientation == "横") and abs(w_pt - h_pt) > 1:
                notes.append(f"原稿は{'横長' if w_pt > h_pt else '縦長'}だが {paper.label()} で出力（回転しない）")
            margin = _margin_mm(layout, opt)
            _, _, bw, bh = _box_px(paper, opt, margin)
            # 1pt あたりのピクセル数を直接決めて描画する（再サンプリングを避ける）
            scale, more = _placement(w_pt, h_pt, opt.dpi / PT_PER_INCH, layout, bw, bh)
            notes += more
            bitmap = page.render(scale=scale, grayscale=True, fill_color=(255, 255, 255, 255))
            img = bitmap.to_pil()
            page.close()
            x, y = (bw - img.width) // 2, (bh - img.height) // 2
            real_ratio = scale / (opt.dpi / PT_PER_INCH)
            pages.append(RenderedPage(
                number=i + 1,
                paper=paper,
                image=_compose(img, paper, opt, x, y, margin),
                source_desc=f"{pt_to_mm(w_pt):.0f}×{pt_to_mm(h_pt):.0f}mm" + (f"（回転{rotation}°）" if rotation else ""),
                scale_desc=f"原寸比 {real_ratio * 100:.0f}%",
                notes=notes,
            ))
    finally:
        doc.close()
    return pages


DEFAULT_IMAGE_DPI = 96.0


def render_image(path: Path, layout: Layout, opt: RenderOptions) -> list[RenderedPage]:
    notes: list[str] = []
    with Image.open(path) as src:
        dpi_info = src.info.get("dpi")
        img = ImageOps.exif_transpose(src)
        if img.mode in ("RGBA", "LA", "P"):
            rgba = img.convert("RGBA")
            bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
            img = Image.alpha_composite(bg, rgba)
            if src.mode != "P" or "transparency" in src.info:
                notes.append("透過部分は白として扱った")
        img = img.convert("L")
    try:
        img_dpi = float(dpi_info[0]) if dpi_info and float(dpi_info[0]) > 1 else None
    except (TypeError, ValueError):
        img_dpi = None
    if layout.scale is not None and img_dpi is None:
        notes.append(f"画像に解像度情報が無いため {DEFAULT_IMAGE_DPI:g}dpi とみなして倍率を計算")
    dpi_used = img_dpi or DEFAULT_IMAGE_DPI
    w_mm, h_mm = img.width / dpi_used * MM_PER_INCH, img.height / dpi_used * MM_PER_INCH
    paper, more = resolve_paper(Layout("A4" if layout.size == "自動" else layout.size, layout.orientation, layout.scale),
                                w_mm, h_mm)
    notes += more
    src_landscape = img.width > img.height
    if src_landscape != (paper.orientation == "横") and img.width != img.height:
        notes.append(f"画像は{'横長' if src_landscape else '縦長'}だが {paper.label()} で出力（回転しない）")
    margin = _margin_mm(layout, opt)
    _, _, bw, bh = _box_px(paper, opt, margin)
    k, more = _placement(img.width, img.height, opt.dpi / dpi_used, layout, bw, bh)
    notes += more
    w, h = max(1, round(img.width * k)), max(1, round(img.height * k))
    resized = img.resize((w, h), Image.LANCZOS)
    ratio = k / (opt.dpi / dpi_used) * 100
    return [RenderedPage(
        number=1,
        paper=paper,
        image=_compose(resized, paper, opt, (bw - w) // 2, (bh - h) // 2, margin),
        source_desc=f"{img.width}×{img.height}px",
        scale_desc=f"原寸比 {ratio:.0f}%" + ("" if img_dpi else "（96dpi換算）"),
        notes=notes,
    )]


def layout_of(entry) -> Layout:
    return Layout(entry.size, entry.orientation, entry.scale)


def render_file(path: Path, kind: str, layout: Layout, opt: RenderOptions) -> list[RenderedPage]:
    if kind == "PDF":
        return render_pdf(path, layout, opt)
    return render_image(path, layout, opt)
