from pathlib import Path

from faxjob.__main__ import input_problems, main


def test_input_problems(tmp_path):
    master = tmp_path / "m.csv"
    master.write_text("ファイル名,用紙サイズ,印刷方向\n", encoding="utf-8")
    assert input_problems(tmp_path, master) == []
    probs = input_problems(tmp_path / "samples" / "送信", tmp_path / "none.csv")
    assert len(probs) == 2
    assert "送信フォルダがありません" in probs[0] and "make_samples.py" in probs[0]
    assert "マスタCSVがありません" in probs[1]


def test_print_missing_folder_exits_cleanly(tmp_path, capsys):
    rc = main(["print", "--printer", "FAX", "--input", str(tmp_path / "samples" / "送信"),
               "--master", str(tmp_path / "none.csv")])
    assert rc == 2
    err = capsys.readouterr().err
    assert "送信フォルダがありません" in err and "Traceback" not in err


def _settings(tmp_path, mode, enabled):
    p = tmp_path / "s.toml"
    base = str(tmp_path / "FAX").replace("\\", "/")
    p.write_text(f"[folders]\nbase_dir = '{base}'\nmaster_file = 'm.csv'\n"
                 f"[print]\nmode = '{mode}'\nprinter_name = 'FAX'\nproduction_enabled = {str(enabled).lower()}\n",
                 encoding="utf-8")
    (tmp_path / "m.csv").write_text("ファイル名,用紙サイズ,印刷方向\nx,A4,縦\n", encoding="utf-8")
    return p


def test_run_refuses_unless_production_mode(tmp_path, capsys):
    assert main(["run", "--settings", str(_settings(tmp_path, "test", True))]) == 3
    assert "production ではありません" in capsys.readouterr().err


def test_run_refuses_when_production_disabled(tmp_path, capsys):
    assert main(["run", "--settings", str(_settings(tmp_path, "production", False))]) == 3
    assert "production_enabled" in capsys.readouterr().err


def test_production_settings_file_loads():
    from faxjob.config import load_settings
    s = load_settings(Path(__file__).parent.parent / "config" / "settings.production.toml")
    assert (s.mode, s.printer_name, s.production_enabled, s.fax_group_name) == ("production", "FAX", True, "一斉2")
    assert s.master_path.name == "master.csv"


def test_run_rehearsal_reaches_platform_check_and_writes_log(tmp_path, capsys):
    """設定・マスタが正しければ、Linux では Windows 専用の段階で止まり、ログが残る（日時表示などの不具合が無いこと）。"""
    import sys
    s = _settings(tmp_path, "production", False)
    rc = main(["run", "--settings", str(s), "--rehearsal"])
    out = capsys.readouterr()
    if sys.platform != "win32":
        assert rc == 2 and "Windows でのみ" in out.err
    logs = list((tmp_path / "FAX" / "ログ").glob("run_*.log"))
    assert logs and "FAX定期送信" in logs[0].read_text(encoding="utf-8")
    assert sys.stdout is not None and "Tee" not in type(sys.stdout).__name__   # 出力先が元に戻っている


def test_run_writes_result_csv_even_when_stopped(tmp_path):
    """本番が無効で止まった時も、結果CSVが保存先フォルダに1ファイル作られ、理由が書かれる。"""
    import csv
    s = _settings(tmp_path, "production", False)
    drive = tmp_path / "ドライブ" / "FAX送信ログ"
    s.write_text(s.read_text(encoding="utf-8") + f"[log]\nresult_csv_dir = '{str(drive).replace(chr(92), '/')}'\n",
                 encoding="utf-8")
    assert main(["run", "--settings", str(s)]) == 3
    [out] = list(drive.glob("FAX送信結果_*.csv"))
    rows = list(csv.reader(open(out, encoding="utf-8-sig")))
    assert rows[0][:3] == ["実行日時", "区分", "結果"]
    assert rows[1][1] == "本番" and "production_enabled" in rows[1][2]


def test_write_run_csv_falls_back_when_drive_unavailable(tmp_path):
    from datetime import datetime
    from faxjob.history import write_run_csv
    blocker = tmp_path / "G"
    blocker.write_text("ここはファイルなのでフォルダを作れない")
    out, reason = write_run_csv(blocker / "FAX送信ログ", tmp_path / "local",
                                {"started": datetime(2026, 12, 4, 18, 0, 5), "kind": "本番", "outcome": "投入まで完了",
                                 "destination": "一斉2", "dest_detail": "一斉2 (Group) 34 件",
                                 "files": [("G:/a/最新空室情報_1204.pdf", "A4 横 倍率100%", 2, "abc")]})
    assert out == tmp_path / "local" / "FAX送信結果_20261204_180005.csv" and "保存できませんでした" in reason
    text = out.read_text(encoding="utf-8-sig")
    assert "一斉2 (Group) 34 件" in text and "最新空室情報_1204.pdf" in text


def test_tee_skips_missing_console(tmp_path):
    """画面なし（pyw.exe）では sys.stdout が None。ログファイルだけに書けること。"""
    import io
    from faxjob.__main__ import _Tee
    log = io.StringIO()
    tee = _Tee(None, log)
    tee.write("記録\n")
    tee.flush()
    assert log.getvalue() == "記録\n"


def test_run_without_console_still_writes_log(tmp_path, monkeypatch):
    import sys
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    s = _settings(tmp_path, "production", False)
    assert main(["run", "--settings", str(s)]) == 3
    [log] = list((tmp_path / "FAX" / "ログ").glob("run_*.log"))
    assert "production_enabled" in log.read_text(encoding="utf-8")
