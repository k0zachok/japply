import pytest

from jobman import cli


def test_unknown_source_is_rejected(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        cli.main(["ingest", "--source", "workday", "--board", "x"])
    assert caught.value.code == 2
    assert "invalid choice" in capsys.readouterr().err


def test_board_is_required(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        cli.main(["ingest", "--source", "greenhouse"])
    assert "--board" in capsys.readouterr().err
