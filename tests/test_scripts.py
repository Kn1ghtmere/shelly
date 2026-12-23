import pytest

from shelly import commands  # noqa: F401  (registers commands)
from shelly.core.engine import answer, run_line
from shelly.core.errors import ParseError
from shelly.commands.scripts import run_script_file
from shelly.core.nodes import Block, Line
from shelly.core.parser import parse_script
from shelly.platform.base import CloseAppError
from shelly.ui import terminal


def allow_script_input(monkeypatch):
    class InteractiveInput:
        @staticmethod
        def isatty():
            return True

    monkeypatch.setattr(terminal.sys, "stdin", InteractiveInput())


def test_plain_lines_comments_and_blanks():
    nodes = parse_script("# a comment\nhello\n\nsay hi\n")
    assert [type(n) for n in nodes] == [Line, Line]
    assert nodes[1].intent.verb == "say"


def test_block_collects_its_body():
    nodes = parse_script("repeat 3 times\n    say hello\nend\nsay done")
    assert isinstance(nodes[0], Block)
    assert nodes[0].header.verb == "repeat"
    assert [n.intent.verb for n in nodes[0].body] == ["say"]
    assert nodes[1].intent.verb == "say"


def test_nested_blocks():
    script = "for each file in downloads\n  if file a.txt exists\n    say hi\n  end\nend"
    outer = parse_script(script)[0]
    inner = outer.body[0]
    assert isinstance(inner, Block)
    assert inner.header.verb == "if"
    assert inner.body[0].intent.verb == "say"


def test_if_else():
    block = parse_script("if file a.txt exists\n say yes\nelse\n say no\nend")[0]
    assert block.body[0].intent.text == "yes"
    assert block.else_body[0].intent.text == "no"


def test_define_block():
    block = parse_script("define morning\n open youtube\nend")[0]
    assert block.header.verb == "define"
    assert block.header.args == ["morning"]


def test_missing_end_points_at_the_opener():
    with pytest.raises(ParseError, match="Line 2.*never ends"):
        parse_script("say hi\nrepeat 3 times\n say hi")


def test_stray_end():
    with pytest.raises(ParseError, match="Line 1"):
        parse_script("end")


def test_else_outside_if():
    with pytest.raises(ParseError, match="else"):
        parse_script("repeat 2 times\nelse\nend")


def test_double_else():
    with pytest.raises(ParseError, match="already has"):
        parse_script("if x\nelse\nelse\nend")


def test_errors_inside_scripts_carry_the_line_number():
    with pytest.raises(ParseError, match="Line 3"):
        parse_script('say hi\nsay hi\nsay "oops')


def test_run_command_executes_lines_and_skips_comments_and_blanks(work, tmp_path):
    script = tmp_path / "chores.shy"
    script.write_text("# first line\n\nmake a folder called ready\nsay done\n", encoding="utf-8")

    result = run_line(f'run "{script}"')

    assert result.ok
    assert "done" in result.message
    assert (work / "ready").is_dir()


def test_script_reader_accepts_utf8_bom_on_first_line(tmp_path):
    script = tmp_path / "bom.shy"
    script.write_bytes(b"\xef\xbb\xbfsay ready\n")

    result = run_script_file(str(script))

    assert result.ok
    assert result.message == "ready"


def test_script_cannot_run_itself(tmp_path):
    script = tmp_path / "self.shy"
    script.write_text(f'run "{script}"\n', encoding="utf-8")

    result = run_script_file(str(script))

    assert not result.ok
    assert result.message == "A script can't run itself."


def test_script_cannot_run_itself_through_another_script(tmp_path):
    first = tmp_path / "first.shy"
    second = tmp_path / "second.shy"
    first.write_text(f'run "{second}"\n', encoding="utf-8")
    second.write_text(f'run "{first}"\n', encoding="utf-8")

    result = run_script_file(str(first))

    assert not result.ok
    assert result.message == "A script can't run itself."


def test_script_can_run_a_different_script(tmp_path):
    parent = tmp_path / "parent.shy"
    child = tmp_path / "child.shy"
    parent.write_text(f'run "{child}"\n', encoding="utf-8")
    child.write_text("say nested\n", encoding="utf-8")

    result = run_script_file(str(parent))

    assert result.ok
    assert result.message == "nested"


def test_script_can_set_a_variable(tmp_path):
    script = tmp_path / "set.shy"
    script.write_text('set greeting to "hello there"\n', encoding="utf-8")

    result = run_script_file(str(script))

    assert result.ok
    assert result.message == "Set greeting."


def test_script_can_expand_a_variable_with_spaces(tmp_path):
    script = tmp_path / "expand.shy"
    script.write_text(
        'set greeting to "hello there"\nsay {greeting}\n', encoding="utf-8"
    )

    result = run_script_file(str(script))

    assert result.ok
    assert result.message == "Set greeting.\nhello there"


def test_script_variables_do_not_leak_into_shell_or_another_script(
    work, tmp_path
):
    first = tmp_path / "first.shy"
    second = tmp_path / "second.shy"
    first.write_text('set private to "secret"\n', encoding="utf-8")
    second.write_text("say {private}\n", encoding="utf-8")

    first_result = run_script_file(str(first))
    shell_result = run_line("say {private}")
    second_result = run_script_file(str(second))

    assert first_result.ok
    assert not shell_result.ok
    assert "Unknown variable 'private'." in shell_result.message
    assert not second_result.ok
    assert f"{second}:1:" in second_result.message
    assert "Unknown variable 'private'." in second_result.message


def test_nested_script_variables_do_not_change_parent_variables(tmp_path):
    parent = tmp_path / "parent.shy"
    child = tmp_path / "child.shy"
    parent.write_text(
        f'set name to "parent"\nrun "{child}"\nsay {{name}}\n',
        encoding="utf-8",
    )
    child.write_text('set name to "child"\n', encoding="utf-8")

    result = run_script_file(str(parent))

    assert result.ok
    assert result.message.endswith("parent")


def test_script_dry_run_shows_commands_without_changing_files(work, tmp_path):
    script = tmp_path / "plan.shy"
    script.write_text("# comment\nmake a folder called planned\n\nsay later\n", encoding="utf-8")

    result = run_line(f'run "{script}" --dry-run')

    assert result.ok
    assert "would run make a folder called planned" in result.message
    assert "would run say later" in result.message
    assert "# comment" not in result.message
    assert not (work / "planned").exists()


def test_script_dry_run_does_not_wait(work, tmp_path, monkeypatch):
    from shelly.commands import basic

    def unexpected_wait(_seconds):
        pytest.fail("dry-run must not wait")

    monkeypatch.setattr(basic.time, "sleep", unexpected_wait)
    script = tmp_path / "wait.shy"
    script.write_text("wait 5\n", encoding="utf-8")

    result = run_script_file(str(script), dry_run=True)

    assert result.ok
    assert "would run wait 5" in result.message


def test_script_stops_at_first_failure_with_source_line(work, tmp_path):
    script = tmp_path / "stop.shy"
    script.write_text("make a folder called first\nnotacommand\nmake a folder called later\n", encoding="utf-8")

    result = run_line(f'run "{script}"')

    assert not result.ok
    assert f"{script}:2:" in result.message
    assert "don't know 'notacommand'" in result.message
    assert (work / "first").is_dir()
    assert not (work / "later").exists()


def test_script_waits_for_delete_confirmation_and_no_stops(work, fake, tmp_path, monkeypatch):
    allow_script_input(monkeypatch)
    target = work / "notes.txt"
    target.write_text("keep")
    script = tmp_path / "delete.shy"
    script.write_text("delete notes.txt\nsay after\n", encoding="utf-8")

    result = run_line(f'run "{script}"')

    assert result.ask is not None
    assert f"{script}:1:" in result.ask.prompt
    assert "Move 'notes.txt' to the trash?" in result.ask.prompt
    assert target.read_text() == "keep"
    assert fake.trashed == []

    declined = answer(result.ask, "no")
    assert not declined.ok
    assert "didn't do anything" in declined.message
    assert target.read_text() == "keep"
    assert fake.trashed == []


def test_script_yes_confirms_delete_and_continues(work, fake, tmp_path, monkeypatch):
    allow_script_input(monkeypatch)
    target = work / "notes.txt"
    target.write_text("temporary test data")
    script = tmp_path / "delete.shy"
    script.write_text("delete notes.txt\nsay after\n", encoding="utf-8")

    result = run_line(f'run "{script}"')
    confirmed = answer(result.ask, "yes")

    assert confirmed.ok
    assert "after" in confirmed.message
    assert not target.exists()
    assert fake.trashed == [target.resolve()]


def test_script_uninstall_confirmation_waits_for_an_answer(fake, tmp_path, monkeypatch):
    allow_script_input(monkeypatch)
    script = tmp_path / "uninstall.shy"
    script.write_text("uninstall brave\nsay after\n", encoding="utf-8")

    result = run_line(f'run "{script}"')

    assert result.ask is not None
    assert f"{script}:1:" in result.ask.prompt
    assert "Uninstall brave" in result.ask.prompt
    assert fake.uninstalled == []
    declined = answer(result.ask, "no")
    assert not declined.ok
    assert fake.uninstalled == []


def test_noninteractive_script_never_confirms_elevated_close(fake, tmp_path, monkeypatch):
    fake.key = "windows"
    script = tmp_path / "close.shy"
    script.write_text("close brave\n", encoding="utf-8")
    calls = []

    def denied(_name, _process=None):
        raise CloseAppError("access-denied", "Windows denied permission.")

    monkeypatch.setattr(fake, "close_app", denied)
    monkeypatch.setattr(
        fake, "close_app_with_options",
        lambda *_args, **_kwargs: calls.append("elevated"),
    )

    result = run_script_file(str(script), interactive=False)

    assert not result.ok
    assert f"{script}:1:" in result.message
    assert "confirmation needed" in result.message
    assert calls == []


def test_noninteractive_script_does_not_act_on_confirmation(work, fake, tmp_path):
    target = work / "notes.txt"
    target.write_text("keep")
    script = tmp_path / "delete.shy"
    script.write_text("delete notes.txt\nsay after\n", encoding="utf-8")

    result = run_script_file(str(script), interactive=False)

    assert not result.ok
    assert f"{script}:1:" in result.message
    assert "confirmation needed" in result.message
    assert target.read_text() == "keep"
    assert fake.trashed == []


def test_run_command_without_tty_keeps_confirmation_safe(work, fake, tmp_path, monkeypatch):
    target = work / "notes.txt"
    target.write_text("keep")
    script = tmp_path / "delete.shy"
    script.write_text("delete notes.txt\n", encoding="utf-8")

    class NonInteractiveInput:
        @staticmethod
        def isatty():
            return False

    monkeypatch.setattr(terminal.sys, "stdin", NonInteractiveInput())

    result = run_line(f'run "{script}"')

    assert not result.ok
    assert result.ask is None
    assert "confirmation needed" in result.message
    assert target.read_text() == "keep"
    assert fake.trashed == []


def test_terminal_runs_script_file_without_starting_interactive_shell(tmp_path, capsys):
    script = tmp_path / "terminal.shy"
    script.write_text('say "from terminal"\n', encoding="utf-8")

    exit_code = terminal.main([str(script)])

    assert exit_code == 0
    assert "from terminal" in capsys.readouterr().out


def test_terminal_dry_run_does_not_execute_script(tmp_path, work, capsys):
    script = tmp_path / "terminal.shy"
    script.write_text("make a folder called terminal-created\n", encoding="utf-8")

    exit_code = terminal.main([str(script), "--dry-run"])

    assert exit_code == 0
    assert "would run make a folder called terminal-created" in capsys.readouterr().out
    assert not (work / "terminal-created").exists()


def test_terminal_script_confirmation_shows_location_and_waits_for_yes(
    work, fake, tmp_path, monkeypatch, capsys
):
    target = work / "notes.txt"
    target.write_text("temporary test data")
    script = tmp_path / "terminal-delete.shy"
    script.write_text("delete notes.txt\nsay continued\n", encoding="utf-8")
    prompts = []

    class InteractiveInput:
        @staticmethod
        def isatty():
            return True

    monkeypatch.setattr(terminal.sys, "stdin", InteractiveInput())
    monkeypatch.setattr(
        "builtins.input", lambda prompt="": prompts.append(prompt) or "yes"
    )

    exit_code = terminal.main([str(script)])

    assert exit_code == 0
    assert prompts and f"{script}:1:" in prompts[0]
    assert "Move 'notes.txt' to the trash?" in prompts[0]
    assert "continued" in capsys.readouterr().out
    assert not target.exists()
    assert fake.trashed == [target.resolve()]


def test_terminal_without_interactive_input_keeps_confirmation_safe(
    work, fake, tmp_path, monkeypatch, capsys
):
    target = work / "notes.txt"
    target.write_text("keep")
    script = tmp_path / "terminal-delete.shy"
    script.write_text("delete notes.txt\n", encoding="utf-8")

    class NonInteractiveInput:
        @staticmethod
        def isatty():
            return False

    monkeypatch.setattr(terminal.sys, "stdin", NonInteractiveInput())

    exit_code = terminal.main([str(script)])

    assert exit_code == 1
    assert "confirmation needed" in capsys.readouterr().out
    assert target.read_text() == "keep"
    assert fake.trashed == []


def test_scripts_reject_control_flow_for_now(work, tmp_path):
    script = tmp_path / "control.shy"
    script.write_text("repeat 2 times\nsay no loops yet\nend\n", encoding="utf-8")

    result = run_line(f'run "{script}"')

    assert not result.ok
    assert f"{script}:1:" in result.message


def test_run_has_a_script_help_topic():
    result = run_line("help run")

    assert result.ok
    assert "run chores.shy --dry-run" in result.message


def test_wait_has_a_help_topic():
    result = run_line("help wait")

    assert result.ok
    assert "wait 5" in result.message
    assert "--dry-run" in result.message
