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
