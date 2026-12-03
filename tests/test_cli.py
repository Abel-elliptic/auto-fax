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
