"""The common frame of the operator commands (docs/CONTRACT.md section 5, epic E17 H9)."""

import io
import json

import pytest

from src.app.filling import __main__ as filling
from src.core import cli
from src.core.database import build_engine
from src.core.operating import __main__ as operating
from src.modules.auth import __main__ as auth
from src.modules.files import __main__ as files_commands
from src.modules.property import __main__ as property_commands
from tests.smtp_server import free_port


def test_text_is_for_a_person_and_json_is_one_line() -> None:
    text, machine = io.StringIO(), io.StringIO()
    for out, json_output in ((text, False), (machine, True)):
        report = cli.Report("create-building", json_output=json_output, out=out)
        report.say("building 1 created")
        report.warn("something to know")
        assert report.done({"building_id": "1"}) == 0

    assert text.getvalue() == "building 1 created\nwarning: something to know\n"
    [line] = machine.getvalue().splitlines()
    assert json.loads(line) == {
        "schema": "operator-command/1",
        "command": "create-building",
        "ok": True,
        "exit_code": 0,
        "result": {"building_id": "1"},
        "warnings": ["something to know"],
        "error": None,
    }


@pytest.mark.parametrize(
    ("exit_code", "code"),
    [(1, "REFUSED"), (2, "INVALID_INPUT"), (3, "UNAVAILABLE"), (4, "NOT_CONFIGURED")],
)
def test_an_error_names_its_class(exit_code: int, code: str) -> None:
    text, machine = io.StringIO(), io.StringIO()
    for out, json_output in ((text, False), (machine, True)):
        report = cli.Report("import-building", json_output=json_output, out=out)
        assert report.fail(exit_code, "2 problems", ["row 2: a", "row 3: b"]) == exit_code

    assert text.getvalue() == "row 2: a\nrow 3: b\nerror: 2 problems\n"
    line = json.loads(machine.getvalue())
    assert (line["ok"], line["exit_code"], line["result"]) == (False, exit_code, None)
    details = ["row 2: a", "row 3: b"]
    assert line["error"] == {"code": code, "message": "2 problems", "details": details}


def test_an_unexpected_error_is_5_with_the_traceback_on_standard_error(capsys) -> None:
    async def broken() -> int:
        raise RuntimeError("a bug")

    out = io.StringIO()

    assert cli.run("test-mail", broken, json_output=True, out=out) == cli.EXIT_FAILED

    assert json.loads(out.getvalue())["error"]["code"] == "FAILED"
    assert "RuntimeError: a bug" in capsys.readouterr().err


def test_a_database_that_is_down_is_12(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "DATABASE_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(cli, "DATABASE_RETRY_SECONDS", 0.1)
    engine = build_engine(f"postgresql+asyncpg://app:x@127.0.0.1:{free_port()}/app")
    ran = []

    async def work() -> int:
        ran.append(True)
        return 0

    out = io.StringIO()
    code = cli.run("create-building", work, json_output=True, database=engine, out=out)

    assert code == 12 and not ran
    assert json.loads(out.getvalue())["error"]["code"] == "DATABASE_UNREACHABLE"


COMMANDS = [
    (property_commands, ["create-building", "--name", "N", "--address", "A"]),
    (property_commands, ["find-building", "--address", "Näide tn 5"]),
    (auth, ["create-chairman", "--email", "chair@example.com"]),
    (auth, ["test-mail"]),
    (filling, ["building-template", "--out", "t.csv", "--apartments", "2"]),
    (filling, ["import-building", "--file", "t.csv"]),
    (operating, ["status"]),
    (operating, ["read-only-on"]),
    (operating, ["read-only-off"]),
    (
        operating,
        ["maintenance-set", "--starts-at", "2027-01-05T00:00Z", "--ends-at", "2027-01-05T03:00Z"],
    ),
    (operating, ["maintenance-clear"]),
    (files_commands, ["erase-deleted"]),
]


def test_the_list_below_names_every_operator_command(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each parser's subcommands, read from its --help: a new command must join COMMANDS."""
    import contextlib

    for module in {module for module, _ in COMMANDS}:
        help_text = io.StringIO()
        with contextlib.redirect_stdout(help_text), pytest.raises(SystemExit):
            module.main(["--help"], lambda: None)
        listed = help_text.getvalue().split("{", 1)[1].split("}", 1)[0].split(",")
        assert sorted(listed) == sorted(argv[0] for m, argv in COMMANDS if m is module)


@pytest.mark.parametrize(("module", "argv"), COMMANDS)
def test_every_operator_command_takes_json(
    module, argv: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """docs/CONTRACT.md section 5: a new command that forgets --json fails here."""
    calls: list[dict] = []

    def fake_run(command, work, **options) -> int:
        calls.append({"command": command, **options})
        return 0

    monkeypatch.setattr(module, "run", fake_run)

    assert module.main([*argv, "--json"], lambda: None) == 0

    [call] = calls
    assert (call["command"], call["json_output"]) == (argv[0], True)
