from __future__ import annotations

import json
import sys

import pytest

from nvim_forge import __version__
from nvim_forge.cli import main
from nvim_forge.errors import (
    EXIT_ERROR,
    EXIT_OK,
    EXIT_USAGE,
    ForgeError,
    NotImplementedCommandError,
)


def _capture(capsys: pytest.CaptureFixture[str], argv: list[str]) -> tuple[int, str, str]:
    code = main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_help_exits_zero_and_documents_exit_codes(capsys) -> None:
    code, out, err = _capture(capsys, ["--help"])
    assert code == EXIT_OK
    assert "Exit codes" in out
    for command in ("new", "init", "doctor", "bootstrap", "templates", "dev", "test", "skill"):
        assert command in out
    assert err == ""


def test_version_exits_zero(capsys) -> None:
    code, out, err = _capture(capsys, ["--version"])
    assert code == EXIT_OK
    assert out.strip() == f"nvim-forge {__version__}"
    assert err == ""


def test_unknown_option_is_usage_error(capsys) -> None:
    code, _out, err = _capture(capsys, ["--definitely-unknown"])
    assert code == EXIT_USAGE
    assert "No such option" in err


def test_unknown_command_is_usage_error(capsys) -> None:
    code, _out, err = _capture(capsys, ["bogus-command"])
    assert code == EXIT_USAGE
    assert "No such command" in err


@pytest.mark.parametrize(
    "argv",
    [
        ["new", "demo"],
        ["init"],
        ["templates"],
        ["doctor"],
        ["bootstrap", "--dry-run"],
        ["dev", "--headless"],
        ["test"],
        ["check"],
        ["fmt", "--check"],
        ["docs"],
        ["build"],
        ["publish"],
        ["skill", "list"],
        ["skill", "show", "nvim-forge"],
        ["skill", "install", "--target-dir", "/tmp/x"],
        ["skill", "uninstall", "--target-dir", "/tmp/x"],
    ],
)
def test_unimplemented_commands_fail_loudly(capsys, argv: list[str]) -> None:
    code, out, err = _capture(capsys, argv)
    assert code == EXIT_ERROR
    assert out == ""
    assert "not_implemented" in err


def test_unimplemented_json_error_envelope(capsys) -> None:
    code, out, err = _capture(capsys, ["new", "demo", "--json"])
    assert code == EXIT_ERROR
    payload = json.loads(out)
    assert payload["schema_version"] == "nvim-forge/v1"
    assert payload["command"] == "new"
    assert payload["status"] == "error"
    assert payload["data"] is None
    assert payload["error"]["code"] == "not_implemented"
    assert "not_implemented" in err


def test_usage_error_json_envelope(capsys) -> None:
    code, out, err = _capture(capsys, ["new", "--json"])
    assert code == EXIT_USAGE
    payload = json.loads(out)
    assert payload["status"] == "error"
    assert payload["error"]["code"] == "usage_error"
    assert err.strip() != ""


def test_error_does_not_leak_environment_secret(capsys, monkeypatch) -> None:
    secret = "SUPER_SECRET_TOKEN_12345"
    monkeypatch.setenv("SECRET_API_TOKEN", secret)
    code, out, err = _capture(capsys, ["doctor", "--json"])
    assert code != 0
    assert secret not in out
    assert secret not in err


def test_module_entry_has_main() -> None:
    import nvim_forge.__main__ as entry

    assert entry.main is main
    assert sys.modules["nvim_forge.cli"] is not None


def test_error_to_dict_includes_hint_and_details() -> None:
    err = ForgeError("boom", code="x", exit_code=9, hint="try again", details={"k": "v"})
    assert err.to_dict() == {
        "code": "x",
        "message": "boom",
        "hint": "try again",
        "details": {"k": "v"},
    }
    assert NotImplementedCommandError("nope").exit_code == 1
