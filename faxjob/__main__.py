"""コマンド入口。

  python -m faxjob demo  [--settings 設定.toml] [--input フォルダ] [--master マスタ.csv] [--out 出力先]
  python -m faxjob print [--settings 設定.toml] [--printer プリンター名] [--only ファイル名] [--output-dir 出力先]
  python -m faxjob inspect --printer プリンター名 [--out 結果ファイル]
  python -m faxjob uidump [--title 画面タイトルの正規表現]

demo  は送信フォルダを読み、判定とFAX用ページ画像を作ってHTMLで表示する。FAXは送信しない。
print は同じページ画像を、ページごとに用紙・向きを指定してプリンターへ出力する（Windowsのみ）。
      Step 2 では「Microsoft Print to PDF」に出力し、PDFで用紙・向き・余白を確認する。
      FAXドライバーらしいプリンターへの出力は、mode=test かつ --allow-fax の時だけ許可する。
inspect はプリンタードライバーの対応用紙・解像度・用紙/向きの指定可否を読むだけ（印刷ジョブを作らない＝FAXは出ない）。
"""
from __future__ import annotations

import argparse
import shutil
import sys
import webbrowser
from pathlib import Path

from .config import load_settings
from .master import load_master
from .render import layout_of, render_file
from .report import FileResult, write_report
from .scanner import scan


def _render_all(settings, src: Path, master, stable_check: bool, only: str | None = None):
    """送信フォルダを判定し、送信対象をページ画像にする。FileResult を順に返す。"""
    for c in scan(src, master, stable_wait=settings.stable_wait_seconds if stable_check else 0):
        if only and c.path.name != only:
            continue
        r = FileResult(c)
        if c.will_send:
            try:
                r.pages = render_file(c.path, c.kind, layout_of(c.entry), settings.render)
            except Exception as exc:  # 壊れたファイル等。送信対象から外す
                r.error = f"画像化に失敗: {exc}"
                c.status = "読み込みエラー"
        yield r


def input_problems(src: Path | None, master_path: Path) -> list[str]:
    """送信フォルダとマスタCSVがあるかを確かめ、無ければ分かりやすい説明を返す。"""
    hint = "（サンプルで試す場合は  py samples\\make_samples.py  を先に実行して作成）"
    problems = []
    if src is not None and not src.is_dir():
        problems.append(f"送信フォルダがありません: {src}" + (hint if "samples" in str(src) else ""))
    if not master_path.is_file():
        problems.append(f"マスタCSVがありません: {master_path}")
    return problems


def cmd_demo(args: argparse.Namespace) -> int:
    settings = load_settings(Path(args.settings) if args.settings else None)
    src = Path(args.input) if args.input else settings.send_dir
    master_path = Path(args.master) if args.master else settings.master_path
    out = Path(args.out) if args.out else settings.preview_dir
    probs = input_problems(src if args.input else None, master_path)
    if probs:
        print("\n".join(probs), file=sys.stderr)
        return 2

    master = load_master(master_path)
    for p in master.problems:
        print(f"[マスタ注意] {p}")

    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)

    results: list[FileResult] = []
    for r in _render_all(settings, src, master, args.stable_check):
        c = r.candidate
        for p in r.pages:
            name = f"{len(results):02d}_{c.path.stem}_p{p.number:03d}.png"
            p.image.save(out / name, optimize=True)
            r.image_names.append(name)
        results.append(r)
        pages = f"{len(r.pages)}ページ " if r.pages else ""
        print(f"{c.status:　<10} {c.path.name}  {pages}{r.error or c.reason}")

    report = write_report(out, results, master.problems, settings.render, src, master_path)
    print(f"\nデモ結果: {report.resolve()}")
    if args.open:
        webbrowser.open(report.resolve().as_uri())
    return 0


def _print_installed_printers() -> None:
    from .printer_win import format_printer_list, list_printers

    try:
        for line in format_printer_list(list_printers()):
            print(line, file=sys.stderr)
    except Exception as exc:
        print(f"（プリンター一覧を取得できません: {exc}）", file=sys.stderr)


def _start_dialog_process(settings, rehearsal: bool, doc_name: str, work: Path):
    """FAXドライバーの送信画面を「別プロセス」で待ち受けて操作する。

    印刷の呼び出し（StartDoc）は送信画面が閉じるまで戻らず、その間は同じプロセスの他の処理が動けない
    ことがあるため（実機で確認）、操作役は別の Python プロセスとして起動する。
    """
    import subprocess

    result = work / "dialog_result.json"
    log = work / "dialog_log.txt"
    cmd = [sys.executable, "-m", "faxjob", "dialog-operator",
           "--mode", settings.mode, "--test-number", settings.fax_test_number,
           "--group", settings.fax_group_name, "--timeout", str(settings.fax_dialog_timeout),
           "--doc-name", doc_name, "--shot", str(work / "screen.png"),
           "--result", str(result), "--log", str(log)]
    if rehearsal:
        cmd.append("--rehearsal")
    proc = subprocess.Popen(cmd)
    return proc, result, log


def _read_dialog_result(proc, result: Path, log: Path, timeout: float):
    from .sender_gui import GuiResult
    import json

    try:
        proc.wait(timeout=timeout)
    except Exception:
        proc.kill()
    if result.exists():
        return GuiResult.from_dict(json.loads(result.read_text(encoding="utf-8")))
    lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return GuiResult(log=lines, error="送信画面の操作役から結果が返りませんでした（経過は上の記録を参照）")


def _renumber(pages):
    """複数ファイルのページを1つのFAXにまとめるため、通し番号を振り直す。"""
    from dataclasses import replace

    return [replace(p, number=i + 1) for i, p in enumerate(pages)]


def _send_fax_combined(args, settings, printer: str, driver: str, results, interactive: bool = True,
                       report: dict | None = None) -> int:
    """該当ファイルをすべて1つのFAX（1回の送信）にまとめる。テストは --rehearsal で送信中止まで。

    report を渡すと、結果（outcome・宛先・ファイル一覧など）をそこに書き込む（結果CSV用）。
    """
    from datetime import datetime

    report = report if report is not None else {}

    from . import history
    from .printer_win import CONFIRM_WORD, fax_request_problems, print_pages, watch_job

    summary: list[str] = [f"プリンター: {printer}（ドライバー: {driver}）", ""]
    files = [r for r in results if r.pages]
    for r in results:
        if not r.pages:
            c = r.candidate
            summary.append(f"[送らない] {c.path.name}: {r.error or c.status + ' ' + c.reason}")
    report["files"] = [(str(r.candidate.path), r.candidate.entry.describe(), len(r.pages), r.candidate.sha256)
                       for r in files]
    skipped = [f"{r.candidate.path.name}: {r.error or r.candidate.reason}" for r in results if not r.pages]
    if skipped:
        report["note"] = "送らなかったもの: " + " / ".join(skipped)
    if not files:
        summary.append("送るファイルがありません")
        report["outcome"] = "送信していません: 送るファイルがありません"
        print("\n".join(summary))
        return 1

    pages = _renumber([p for r in files for p in r.pages])
    if not args.rehearsal:
        if settings.mode == "test":
            probs = fax_request_problems(args.only, len(pages), args.max_pages)
        elif len(pages) > settings.production_max_pages:
            probs = [f"ページ数 {len(pages)} が本番の上限 {settings.production_max_pages} を超えています（設定 print.production_max_pages）"]
        else:
            probs = []
        if probs:
            report["outcome"] = "送信していません: " + " / ".join(probs)
            print("\n".join(summary + probs), file=sys.stderr)
            return 3

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    work = settings.preview_dir.parent / "fax_gui" / stamp
    work.mkdir(parents=True, exist_ok=True)
    # 送る予定のページ画像を保存（共有・確認用）
    for p in pages:
        p.image.save(work / f"page{p.number:02d}.png", optimize=True)

    first = files[0].candidate.path.name
    key = f"FAX{stamp}"   # 送信画面のタイトルからこの実行の画面を見分けるための識別子
    doc_name = f"{key} {first}" + (f" ほか{len(files) - 1}件" if len(files) > 1 else "")
    dest = settings.fax_test_number if settings.mode == "test" else settings.fax_group_name
    report["destination"] = dest
    print("\n=== FAX送信の確認 ===")
    print(f"プリンター: {printer}")
    print(f"宛先      : {'テスト番号 ' if settings.mode == 'test' else '宛先表の '}{dest}")
    print(f"まとめて1回で送るファイル（{len(files)}件・合計{len(pages)}ページ）:")
    n = 0
    for r in files:
        c = r.candidate
        print(f"  {c.path.name}  ［{c.entry.describe()}］")
        for p in r.pages:
            n += 1
            note = f"  ※{'／'.join(p.notes)}" if p.notes else ""
            print(f"    {n}ページ: {p.paper.label()}・{p.scale_desc}{note}")
    print(f"送る予定のページ画像: {work.resolve()}")
    if args.rehearsal:
        print("リハーサル：宛先の設定まで行い、最後は「送信中止」を押します（送信しません）。")
    elif interactive and input(f"送信してよければ「{CONFIRM_WORD}」と入力して Enter: ").strip() != CONFIRM_WORD:
        print("確認の入力が一致しなかったため送信しませんでした。")
        report["outcome"] = "送信していません: 確認の入力が一致しませんでした"
        return 1

    delay = int(getattr(args, "delay", 0) or 0)
    if delay > 0:
        import time

        print(f"{delay}秒待ってから送信します（この間に Win+L でロックし、席を離れた状態を再現できます）")
        time.sleep(delay)
    proc, result_path, log_path = _start_dialog_process(settings, args.rehearsal, key, work)
    print("送信画面が出たら自動で操作します（画面には触らないでください）。"
          f"{settings.fax_dialog_timeout:.0f}秒たっても操作されない場合は「送信中止」を押してください。")
    job: dict = {}
    try:
        print_pages(printer, pages, doc_name, settings.render.margin_mm, None, job=job)
        print_error = ""
    except Exception as exc:  # 送信中止を押した場合もここに来る
        print_error = str(exc)
    gui = _read_dialog_result(proc, result_path, log_path, settings.fax_dialog_timeout + 120)
    summary += [f"    {line}" for line in gui.log]

    # 送信開始のあと、PCの印刷キューから複合機へ渡し終わるまで見守る（スリープ防止中に行う）
    queue_state, queue_detail = "", ""
    if gui.sent and not gui.error and not print_error and not args.rehearsal:
        if job.get("id"):
            print(f"印刷キューのジョブ {job['id']} が複合機へ渡し終わるのを待ちます（最大{settings.fax_queue_timeout:.0f}秒）…")
            try:
                queue_state, queue_detail = watch_job(printer, int(job["id"]), settings.fax_queue_timeout)
            except Exception as exc:
                queue_state, queue_detail = "unknown", f"印刷キューを確認できません: {exc}"
        else:
            queue_state, queue_detail = "unknown", "印刷キューのジョブ番号が取れませんでした"
        summary.append(f"    印刷キュー: {queue_detail}")
        report["queue"] = queue_detail

    hist_files = [(str(r.candidate.path), len(r.pages), r.candidate.sha256) for r in files]
    hist_path = settings.preview_dir.parent / "送信履歴.csv"
    if gui.error:
        outcome, rc = f"送信していません: {gui.error}", 1
    elif args.rehearsal:
        outcome, rc = "リハーサル完了（宛先の設定まで成功し、送信中止。送信していません）", 0
    elif not gui.sent:
        outcome, rc = "送信していません: 送信画面が出ませんでした", 1
    elif print_error:
        outcome, rc = f"送信開始は押したが、印刷処理でエラー: {print_error}", 1
    elif queue_state == "done":
        outcome, rc = "複合機へ渡し終えた（PCの印刷キューから消えた）。各宛先に届いたかは複合機のジョブ履歴で確認", 0
    elif queue_state in ("bad", "timeout"):
        outcome, rc = f"未完了: 送信開始は押したが、複合機へ渡せていない可能性（{queue_detail}）", 1
    else:
        outcome, rc = f"要確認: 送信開始は押したが、複合機へ渡したか確認できない（{queue_detail}）", 1
    report["outcome"] = outcome
    report["dest_detail"] = gui.dest_detail
    summary += ["", f"結果: {outcome}", f"送る予定のページ画像と画面の画像: {work.resolve()}"]
    try:
        history.append(hist_path, mode=settings.mode + ("(リハーサル)" if args.rehearsal else ""),
                       result=outcome, destination=dest, files=hist_files)
        summary.append(f"送信履歴: {hist_path.resolve()}")
    except OSError as exc:
        summary.append(f"送信履歴を書けませんでした: {exc}")
    text = "\n".join(summary)
    print(text)
    (work / "result.txt").write_text(text + "\n", encoding="utf-8")
    return rc


def cmd_print(args: argparse.Namespace) -> int:
    settings = load_settings(Path(args.settings) if args.settings else None)
    printer = args.printer or settings.printer_name
    if not printer:
        print("出力先プリンターを --printer か settings.toml の print.printer_name で指定してください", file=sys.stderr)
        return 2
    src = Path(args.input) if args.input else settings.send_dir
    master_path = Path(args.master) if args.master else settings.master_path
    probs = input_problems(src if args.input else None, master_path)
    if probs:
        print("\n".join(probs), file=sys.stderr)
        return 2
    if sys.platform != "win32":
        print("print コマンドは Windows でのみ動きます", file=sys.stderr)
        return 2
    from .printer_win import looks_like_fax, print_pages, printer_driver_name

    try:
        driver = printer_driver_name(printer)
    except Exception as exc:
        print(f"プリンター「{printer}」が見つかりません: {exc}", file=sys.stderr)
        _print_installed_printers()
        return 2
    is_fax = looks_like_fax(printer, driver)
    if is_fax:
        allowed = args.allow_fax and (settings.mode == "test" or (
            settings.mode == "production" and (args.rehearsal or settings.production_enabled)))
        if not allowed:
            if settings.mode == "production" and not args.rehearsal:
                reason = ("本番（一斉2）への送信は、設定ファイルで print.production_enabled = true の時だけ可能です。"
                          "宛先選択の確認だけなら --rehearsal を付けてください（送信中止で終わります）。")
            else:
                reason = "settings.toml の print.mode を test にしたうえで --allow-fax を付けた時だけ出力します。"
            print(f"「{printer}」（ドライバー: {driver}）はFAXドライバーのため出力しません。\n{reason}\n"
                  "（宛先グループ「一斉2」は社外の複数社に届くため、テストでは使わないでください）", file=sys.stderr)
            return 3
        print(f"[注意] FAXドライバー「{printer}」へ出力します（mode={settings.mode}{'、リハーサル＝送信しない' if args.rehearsal else ''}）。")

    master = load_master(master_path)
    for p in master.problems:
        print(f"[マスタ注意] {p}")
    results = list(_render_all(settings, src, master, args.stable_check, args.only))
    if is_fax:
        # 定期実行と同じく、送信が終わるまでスリープさせない（画面は点けない）
        _keep_awake(True)
        try:
            return _send_fax_combined(args, settings, printer, driver, results)
        finally:
            _keep_awake(False)

    is_pdf_printer = printer.lower() == "microsoft print to pdf"
    out_dir = Path(args.output_dir) if args.output_dir else settings.preview_dir.parent / "print_test"
    if is_pdf_printer:
        out_dir.mkdir(parents=True, exist_ok=True)
    summary: list[str] = [f"プリンター: {printer}（ドライバー: {driver}）", ""]
    printed = problems = 0
    for r in results:
        c = r.candidate
        if not r.pages:
            summary.append(f"[出力しない] {c.path.name}: {r.error or c.status + ' ' + c.reason}")
            continue
        output_file = (out_dir / f"{c.path.stem}.pdf").resolve() if is_pdf_printer else None
        try:
            res = print_pages(printer, r.pages, f"PRINT {c.path.name}", settings.render.margin_mm, output_file)
        except Exception as exc:
            summary.append(f"[失敗] {c.path.name}: {exc}")
            problems += 1
            continue
        printed += 1
        summary.append(f"[出力] {c.path.name}" + (f" → {output_file}" if output_file else ""))
        for pr in res:
            w, h = pr.device_mm
            ux, uy = pr.unprintable_mm
            line = f"    {pr.number}ページ: 要求 {pr.paper.label()} / プリンターの用紙 {w:.0f}×{h:.0f}mm / 印刷できない端 {ux:.1f}×{uy:.1f}mm"
            summary.append(line + ("  ← 問題: " + "、".join(pr.problems) if pr.problems else "  OK"))
            problems += bool(pr.problems)
    summary += ["", f"出力 {printed} ファイル、問題 {problems} 件"]
    text = "\n".join(summary)
    print(text)
    if out_dir.exists():
        (out_dir / "print_result.txt").write_text(text + "\n", encoding="utf-8")
        print(f"\n結果: {(out_dir / 'print_result.txt').resolve()}")
    return 1 if problems else 0


class _Tee:
    """画面とログファイルの両方に書く（タスクスケジューラから動いた時も記録が残るように）。"""

    def __init__(self, *streams):
        # 画面なし（pyw.exe）で動くと sys.stdout / sys.stderr が None になるため、None は除いてログだけに書く
        self.streams = [s for s in streams if s is not None]

    def write(self, s):
        for st in self.streams:
            st.write(s)
            st.flush()
        return len(s)

    def flush(self):
        for st in self.streams:
            st.flush()


def cmd_run(args: argparse.Namespace) -> int:
    """定期実行用：マスタに一致するファイルをまとめて、本番宛先（一斉2）へ無人で送る。--rehearsal なら送信中止で終える。"""
    import os
    import time
    from datetime import datetime

    settings = load_settings(Path(args.settings) if args.settings else None)
    log_dir = settings.preview_dir.parent
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = open(log_dir / f"run_{datetime.now():%Y%m%d_%H%M%S}.log", "w", encoding="utf-8")
    orig_out, orig_err = sys.stdout, sys.stderr
    sys.stdout = _Tee(orig_out, log_file)
    sys.stderr = _Tee(orig_err, log_file)
    report = {"started": datetime.now(), "kind": "リハーサル（送信しない）" if args.rehearsal else "本番",
              "outcome": "途中で終了（ログを確認）", "destination": settings.fax_group_name}
    try:
        return _run_body(args, settings, log_dir, report)
    except Exception as exc:
        import traceback

        report["outcome"] = f"エラーで終了: {type(exc).__name__}: {exc}"
        traceback.print_exc()   # 画面なしで動いている時もログファイルに詳細を残す
        return 1
    finally:
        _save_run_csv(settings, log_dir, report)
        sys.stdout, sys.stderr = orig_out, orig_err
        log_file.close()


def _save_run_csv(settings, log_dir: Path, report: dict) -> None:
    """実行ごとの結果CSVを、Googleドライブのフォルダ（設定 log.result_csv_dir）に新規保存する。"""
    from . import history

    try:
        out, reason = history.write_run_csv(settings.result_csv_dir, log_dir / "結果CSV", report)
        if reason:
            print(reason)
        print(f"結果CSV: {out}")
    except OSError as exc:
        print(f"結果CSVを保存できませんでした: {exc}")


def _run_body(args, settings, log_dir: Path, report: dict) -> int:
    import os
    import time
    from datetime import datetime

    print(f"=== FAX定期送信 {datetime.now():%Y-%m-%d %H:%M:%S}（{'リハーサル＝送信しない' if args.rehearsal else '本番送信'}） ===")
    if getattr(args, "delay", 0):
        print(f"{args.delay}秒待ってから開始します（この間に Win+L でロックしてロック中の動作を確認できます）")
        time.sleep(args.delay)
    _keep_awake(True)
    try:
        return _run_steps(args, settings, log_dir, report)
    finally:
        _keep_awake(False)


def cmd_queue(args) -> int:
    """FAXプリンターの印刷キューにたまっているジョブを表示する（読み取りのみ）。"""
    from .printer_win import job_status_text, list_queue

    settings = load_settings(Path(args.settings) if args.settings else None)
    printer = args.printer or settings.printer_name
    try:
        jobs = list_queue(printer)
    except Exception as exc:
        print(f"プリンター「{printer}」の印刷キューを読めません: {exc}", file=sys.stderr)
        return 1
    print(f"プリンター「{printer}」の印刷キュー（読み取りのみ）")
    if not jobs:
        print("  ジョブはありません（たまっている送信はありません）")
        return 0
    for j in jobs:
        sub = j.get("Submitted")
        print(f"  ジョブ{j.get('JobId')}: {j.get('pDocument')}  受付 {sub}  "
              f"{j.get('PagesPrinted', '?')}/{j.get('TotalPages', '?')}ページ  "
              f"状態: {job_status_text(int(j.get('Status') or 0), str(j.get('pStatus') or ''))}")
    print(f"{len(jobs)}件のジョブが残っています。複合機へ渡せていない可能性があります。")
    return 2


def _keep_awake(on: bool) -> None:
    """送信処理の間だけ、Windows がスリープに戻らないようにする（画面は点けない）。

    スリープ解除タイマーで起きた直後は、画面を点けないまま短時間で再びスリープすることがあるため。
    SetThreadExecutionState: ES_CONTINUOUS(0x80000000) | ES_SYSTEM_REQUIRED(0x1)。ES_DISPLAY_REQUIRED は付けない。
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes

        flags = 0x80000000 | (0x00000001 if on else 0)
        ctypes.windll.kernel32.SetThreadExecutionState(flags)
        print("スリープ防止: " + ("開始（画面は点けません）" if on else "解除"))
    except Exception as exc:
        print(f"スリープ防止を設定できませんでした: {exc}")


def _run_steps(args, settings, log_dir: Path, report: dict) -> int:
    import os
    import time
    from datetime import datetime

    if settings.mode != "production":
        print(f"設定ファイルの print.mode が production ではありません（{settings.mode}）。送信しません。", file=sys.stderr)
        report["outcome"] = "送信していません: 設定が本番モードではありません"
        return 3
    if not args.rehearsal and not settings.production_enabled:
        print("設定ファイルで print.production_enabled = true になっていないため送信しません。", file=sys.stderr)
        report["outcome"] = "送信していません: 本番送信が無効（production_enabled = false）"
        return 3
    master_path = settings.master_path
    probs = input_problems(None, master_path)
    if probs:
        print("\n".join(probs), file=sys.stderr)
        report["outcome"] = "送信していません: " + " / ".join(probs)
        return 2
    if sys.platform != "win32":
        print("run コマンドは Windows でのみ動きます", file=sys.stderr)
        report["outcome"] = "送信していません: Windows 以外では動きません"
        return 2

    # 二重起動防止（前回が異常終了して残った古いロックは2時間で無視）
    lock = log_dir / "run.lock"
    try:
        if lock.exists() and time.time() - lock.stat().st_mtime > 2 * 3600:
            lock.unlink()
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
    except FileExistsError:
        print(f"別の送信処理が実行中のため終了します（{lock}）", file=sys.stderr)
        report["outcome"] = "送信していません: 別の送信処理が実行中"
        return 4
    try:
        from .printer_win import looks_like_fax, printer_driver_name

        printer = settings.printer_name
        try:
            driver = printer_driver_name(printer)
        except Exception as exc:
            print(f"プリンター「{printer}」が見つかりません: {exc}", file=sys.stderr)
            _print_installed_printers()
            report["outcome"] = f"送信していません: プリンター「{printer}」が見つかりません"
            return 2
        if not looks_like_fax(printer, driver):
            print(f"「{printer}」（{driver}）はFAXドライバーではないため送信しません。", file=sys.stderr)
            report["outcome"] = f"送信していません: 「{printer}」はFAXドライバーではありません"
            return 3
        master = load_master(master_path)
        for p in master.problems:
            print(f"[マスタ注意] {p}")
        results = list(_render_all(settings, settings.send_dir, master, True))
        ns = argparse.Namespace(rehearsal=args.rehearsal, only=None, max_pages=settings.production_max_pages)
        return _send_fax_combined(ns, settings, printer, driver, results, interactive=False, report=report)
    finally:
        try:
            lock.unlink()
        except OSError:
            pass
        print(f"=== 終了 {datetime.now():%Y-%m-%d %H:%M:%S} ===")


def cmd_dialog_operator(args: argparse.Namespace) -> int:
    """（内部用）FAX送信画面を操作する別プロセス。結果を JSON で書いて終わる。"""
    import json

    from .sender_gui import GuiResult, operate_dialog

    log = Path(args.log) if args.log else None
    try:
        res = operate_dialog(mode=args.mode, test_number=args.test_number, group_name=args.group,
                             rehearsal=args.rehearsal, timeout=args.timeout, doc_name=args.doc_name,
                             shot=Path(args.shot) if args.shot else None, log_path=log)
    except Exception as exc:  # pywinauto が無い等
        res = GuiResult(error=f"操作役でエラー: {type(exc).__name__}: {exc}", log_path=log)
        res.add(res.error)
    Path(args.result).write_text(json.dumps(res.to_dict(), ensure_ascii=False), encoding="utf-8")
    return 0 if not res.error else 1


def cmd_inspect(args: argparse.Namespace) -> int:
    if sys.platform != "win32":
        print("inspect コマンドは Windows でのみ動きます", file=sys.stderr)
        return 2
    from .printer_win import format_inspection, inspect_printer

    try:
        ins = inspect_printer(args.printer)
    except Exception as exc:
        import traceback
        print(f"プリンター「{args.printer}」を調べられません: {type(exc).__name__}: {exc}", file=sys.stderr)
        traceback.print_exc()
        _print_installed_printers()
        return 2
    text = "\n".join(["（読み取りのみ。印刷ジョブは作っていません＝FAXは送信されていません）", ""] + format_inspection(ins))
    print(text)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text + "\n", encoding="utf-8")
    print(f"\n結果: {out.resolve()}")
    return 0


def cmd_uidump(args: argparse.Namespace) -> int:
    if sys.platform != "win32":
        print("uidump コマンドは Windows でのみ動きます", file=sys.stderr)
        return 2
    from datetime import datetime

    from .uidump_win import dump

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    try:
        lines = dump(args.title, out_dir / f"uidump_{stamp}.png")
    except ImportError:
        print("pywinauto が入っていません。 py -m pip install -r requirements.txt を実行してください。", file=sys.stderr)
        return 2
    text = "\n".join(["（読み取りのみ。クリック・入力はしていません＝FAXは送信されていません）", ""] + lines)
    out = out_dir / f"uidump_{stamp}.txt"
    out.write_text(text + "\n", encoding="utf-8")
    print(text)
    print(f"\n結果: {out.resolve()}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="faxjob", description="FAX定期自動送信（開発中：demo / print / inspect / uidump のみ。定期送信は未実装）")
    sub = parser.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("demo", help="送信せずに判定とページ画像を確認する")
    d.add_argument("--settings", help="settings.toml のパス")
    d.add_argument("--input", help="送信フォルダ（既定: 設定の base_dir\\送信）")
    d.add_argument("--master", help="マスタCSV（既定: 設定の base_dir\\設定\\master.csv）")
    d.add_argument("--out", help="結果の出力先（既定: 設定の base_dir\\ログ\\preview）")
    d.add_argument("--stable-check", action="store_true", help="書き込み中チェックも行う（数秒待つ）")
    d.add_argument("--open", action="store_true", help="終わったらブラウザで開く")
    d.set_defaults(func=cmd_demo)

    pr = sub.add_parser("print", help="ページ画像をプリンターへ出力する（Windowsのみ。Step 2 は Microsoft Print to PDF）")
    pr.add_argument("--settings", help="settings.toml のパス")
    pr.add_argument("--printer", help="出力先プリンター名（既定: 設定の print.printer_name）")
    pr.add_argument("--input", help="送信フォルダ（既定: 設定の base_dir\\送信）")
    pr.add_argument("--master", help="マスタCSV（既定: 設定の base_dir\\設定\\master.csv）")
    pr.add_argument("--only", help="このファイル名だけ出力する（例: 請求書.pdf）")
    pr.add_argument("--output-dir", help="Microsoft Print to PDF の保存先（既定: 設定の base_dir\\ログ\\print_test）")
    pr.add_argument("--stable-check", action="store_true", help="書き込み中チェックも行う（数秒待つ）")
    pr.add_argument("--rehearsal", action="store_true",
                    help="FAXの送信画面で宛先の設定まで自動で行い、最後は「送信中止」を押す（送信しない）")
    pr.add_argument("--max-pages", type=int, default=3, help="FAXへ出力するときのページ数上限（既定: 3）")
    pr.add_argument("--delay", type=int, default=0, help="「送信」と入力したあと、この秒数待ってから送る（ロック中の動作確認用）")
    pr.add_argument("--allow-fax", action="store_true", help="FAXドライバーへの出力を許可する（settings.toml の print.mode が test の時のみ有効）")
    pr.set_defaults(func=cmd_print)

    ins = sub.add_parser("inspect", help="プリンタードライバーの対応状況を読む（Windowsのみ。印刷・送信はしない）")
    ins.add_argument("--printer", required=True, help='例: "FUJIFILM Apeos C2360 FAX"')
    ins.add_argument("--out", default="out/inspect.txt", help="結果の保存先（既定: out/inspect.txt）")
    ins.set_defaults(func=cmd_inspect)

    qu = sub.add_parser("queue", help="FAXプリンターの印刷キューにたまっているジョブを表示する（読み取りのみ）")
    qu.add_argument("--settings", default=None)
    qu.add_argument("--printer", default=None)
    qu.set_defaults(func=cmd_queue)

    rn = sub.add_parser("run", help="定期実行用：一斉2へまとめて無人送信（--rehearsal で送信中止まで）")
    rn.add_argument("--settings", required=True, help="本番用設定（例 config\\settings.production.toml）")
    rn.add_argument("--rehearsal", action="store_true", help="宛先の設定まで行い「送信中止」で終える（送信しない）")
    rn.add_argument("--delay", type=int, default=0, help="開始までの待ち秒数（ロック中の動作確認用。例 60）")
    rn.set_defaults(func=cmd_run)

    do = sub.add_parser("dialog-operator", help="（内部用）FAX送信画面を操作する別プロセス")
    do.add_argument("--mode", required=True)
    do.add_argument("--test-number", required=True)
    do.add_argument("--group", required=True)
    do.add_argument("--timeout", type=float, default=120)
    do.add_argument("--doc-name", required=True)
    do.add_argument("--shot")
    do.add_argument("--result", required=True)
    do.add_argument("--log")
    do.add_argument("--rehearsal", action="store_true")
    do.set_defaults(func=cmd_dialog_operator)

    ud = sub.add_parser("uidump", help="送信時のFAX宛先画面の構造を読む（Windowsのみ。クリック・入力はしない）")
    ud.add_argument("--title", default=r"fax|ファクス|ファックス|宛先|apeos",
                    help="対象画面のタイトルに含まれる文字（正規表現。既定: FAX/ファクス/宛先/Apeos）")
    ud.add_argument("--out-dir", default="out", help="結果の保存先フォルダ（既定: out）")
    ud.set_defaults(func=cmd_uidump)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
