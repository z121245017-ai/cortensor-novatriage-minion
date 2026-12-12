"""Exercise the CLI with real files, stdin, pipes and non-clobbering output."""

import json
import socket
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from novatriage_minion.cli import main
from novatriage_minion.reports import save_report


def test_cli_without_network_or_runtime(tmp_path, monkeypatch, capsys):
    def unexpected(*args, **kwargs):
        pytest.fail("An offline report must not open a network connection")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(socket, "getaddrinfo", unexpected)
    monkeypatch.setattr(socket.socket, "connect", unexpected)
    monkeypatch.setenv("NOVATRIAGE_PROVIDER", "cortensor")
    for ext in ("html", "json", "md"):
        output = f"交接 文件.{ext}"
        assert main(["report", "--sample", "handoff", "-o", output]) == 0
        captured = capsys.readouterr()
        assert not captured.out and output in captured.err
        assert "QA-1842" in Path(output).read_text(encoding="utf-8")
    assert len(list(tmp_path.iterdir())) == 3
    assert main(["report", "交接 文件.json"]) == 0
    assert capsys.readouterr().out.encode() == Path("交接 文件.md").read_bytes()


def test_cli_real_scan_pipe_and_partial_result(tmp_path):
    cli = [sys.executable, "-m", "novatriage_minion.cli"]
    contract = Path(__file__).resolve().parents[1] / "samples" / "SafeTreasury.sol"
    scan = subprocess.check_output([*cli, "scan-sol", contract])
    out = tmp_path / "handoff.JSON"
    cmd = [*cli, "report", "-", "-o", out]
    subprocess.run(cmd, input=scan, capture_output=True, check=True)
    assert json.loads(out.read_bytes()) == json.loads(scan)
    assert out.read_bytes().endswith(b"\n")
    broken = subprocess.run([*cli, "report", "-"], input=b"{", capture_output=True, check=False)
    assert broken.returncode == 2 and not broken.stdout
    assert b"line 1" in broken.stderr and b"Traceback" not in broken.stderr


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["missing-file"], "No such file"),
        (["--sample", "partial", "-f", "json", "-o", "bad.md"], "conflicts"),
        (["--sample", "quiet", "-o", "no-extension"], "extension"),
        (["--sample", "handoff", "-o", "missing/target.md"], "No such file"),
        (["invalid.json", "-o", "bad.md"], "Invalid JSON"),
    ],
)
def test_export_failure_leaves_no_partial_output(args, message, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    Path("invalid.json").write_bytes(b"{{")
    assert main(["report", *args]) == 2
    captured = capsys.readouterr()
    assert message in captured.err and not captured.out and "Traceback" not in captured.err
    assert sorted(tmp_path.iterdir()) == [tmp_path / "invalid.json"]


@pytest.mark.parametrize("args", [[], ["file", "--sample", "quiet"], ["--sample", "unknown"]])
def test_input_source_is_unambiguous(args):
    with pytest.raises(SystemExit) as error:
        main(["report", *args])
    assert error.value.code == 2


def test_no_overwrite_even_for_same_input_and_output(tmp_path, capsys):
    target = str(tmp_path / "review.json")
    assert main(["report", "--sample", "handoff", "-o", target]) == 0
    original = Path(target).read_bytes()
    for source in [[target], ["--sample", "partial"]]:
        assert main(["report", *source, "-o", target]) == 2
        assert "Already exists" in capsys.readouterr().err
        assert Path(target).read_bytes() == original


def test_two_exports_to_one_name_have_exactly_one_winner(tmp_path):
    target = tmp_path / "shared.md"

    def create(text):
        try:
            save_report(target, text)
            return text
        except FileExistsError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(create, ["第一份" * 512, "second" * 512]))
    assert results.count(None) == 1
    assert target.read_text(encoding="utf-8") in results
    assert list(tmp_path.iterdir()) == [target]
