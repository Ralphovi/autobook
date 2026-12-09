"""``autobook export``, run through the console script ``pyproject.toml`` declares.

The entry point is looked up in ``[project.scripts]`` and called in this process,
so what runs is the function the installed ``autobook`` command would run; the tests
of what happens as that command's process ends, when it starts with standard error
closed, or when it is interrupted, run it in a process of its own. Every ledger is
invented, renames the root accounts and is written to a temporary directory.
"""

from __future__ import annotations

import importlib
import io
import os
import re
import signal
import subprocess
import sys
import time
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from autobook import contracts
from autobook.book import reader
from autobook.pipeline import trial

if TYPE_CHECKING:
    from typing_extensions import Buffer

PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"
SOURCE = "Aktiva:Girokonto"
SOURCES = (("Aktiva", "Girokonto"),)

# What the installed ``autobook`` command runs: the function ``[project.scripts]``
# names (the first argument is the pyproject.toml to read it from), whose return
# value is the exit status.
CONSOLE_SCRIPT = """\
import importlib, sys, tomllib
with open(sys.argv.pop(1), "rb") as file:
    module, function = tomllib.load(file)["project"]["scripts"]["autobook"].split(":")
sys.argv[0] = "autobook"
sys.exit(getattr(importlib.import_module(module), function)())
"""

# Python makes SIGINT a KeyboardInterrupt only in a process that did not start with
# it ignored, as a background job does. Ctrl-C in a terminal goes to the command in
# front, which did not, and so does the signal to a command run with this first.
CTRL_C_HANDLED = "import signal\nsignal.signal(signal.SIGINT, signal.default_int_handler)\n"

# Runs the command it is given with standard error closed, as `2>&-` does, and as cron
# or a supervisor can start a command: Python then starts with sys.stderr None.
STDERR_CLOSED = "import os, sys\nos.close(2)\nos.execv(sys.argv[1], sys.argv[1:])\n"

# A stack frame, as Python's traceback module prints it. A syntax error's own
# location, `File "…", line N` above the source line, is no frame.
FRAME = re.compile(r'File ".*", line \d+, in ')

ROOT_OPTIONS = """\
option "name_assets" "Aktiva"
option "name_liabilities" "Passiva"
option "name_equity" "Eigenkapital"
option "name_income" "Einnahmen"
option "name_expenses" "Ausgaben"
"""

OPENS = """\
2020-01-01 open Aktiva:Girokonto
2020-01-01 open Ausgaben:Lebensmittel
"""

# Two months, so that the rolling-origin backtest has a month to test.
ENTRIES = """\
2026-02-03 * "BEISPIELMARKT"
  Aktiva:Girokonto       -12.00 EUR
  Ausgaben:Lebensmittel   12.00 EUR

2026-03-02 * "BEISPIELMARKT MÜNCHEN"
  Aktiva:Girokonto       -10.00 EUR
  Ausgaben:Lebensmittel   10.00 EUR
"""


def write(directory: Path, name: str, text: str) -> Path:
    path = directory / name
    path.write_text(text, encoding="utf-8")
    return path


def ledger(tmp_path: Path, extra: str = "") -> Path:
    return write(tmp_path, "main.beancount", ROOT_OPTIONS + OPENS + ENTRIES + extra)


def autobook(*argv: str) -> int:
    """The exit code of ``autobook ARGV``, returned or raised as ``SystemExit``."""
    scripts = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]["scripts"]
    module, function = scripts["autobook"].split(":")
    entry = getattr(importlib.import_module(module), function)
    try:
        code = entry(list(argv))
    except SystemExit as exit_:
        code = exit_.code
    assert type(code) is int
    return code


def export(main: Path | str, *more: str) -> int:
    return autobook("export", "--ledger", str(main), "--source-account", SOURCE, *more)


def documents(output: str) -> list[str]:
    """The lines of standard output, each of them ended by a newline."""
    assert output.endswith("\n")
    return output[:-1].split("\n")


def command(tmp_path: Path, *argv: str, script: str = CONSOLE_SCRIPT) -> list[str]:
    """``autobook export ARGV`` on ``tmp_path``'s ledger, as a process of its own."""
    main = tmp_path / "main.beancount"
    export_argv = ("export", "--ledger", str(main), "--source-account", SOURCE, *argv)
    return [sys.executable, "-c", script, str(PYPROJECT), *export_argv]


def environment(tmp_path: Path) -> dict[str, str]:
    """This process's environment, with the plugins in ``tmp_path`` importable."""
    path = os.pathsep.join(filter(None, (str(tmp_path), os.environ.get("PYTHONPATH"))))
    return dict(os.environ, PYTHONPATH=path)


def quiet_corpus(tmp_path: Path) -> str:
    """The corpus line of the ledger without a plugin, which this process must not run."""
    (tmp_path / "quiet").mkdir()
    reading = reader.read(ledger(tmp_path / "quiet"), SOURCES)
    return contracts.corpus_to_json(reading.corpus()) + "\n"


@pytest.fixture(autouse=True)
def descriptor_1_restored() -> Iterator[None]:
    """Put descriptor 1 back after each test.

    The command leaves it on standard error for the rest of the process it runs in,
    which here is the test process.
    """
    saved = os.dup(1)
    try:
        yield
    finally:
        os.dup2(saved, 1)
        os.close(saved)


# --- success -------------------------------------------------------------------------


@pytest.mark.parametrize("flags", [(), ("--json",)])
def test_export_prints_the_readers_coa_and_corpus(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], flags: tuple[str, ...]
) -> None:
    main = ledger(tmp_path)

    assert export(main, *flags) == 0

    out, err = capsys.readouterr()
    coa_text, corpus_text = documents(out)
    reading = reader.read(main, SOURCES)
    assert contracts.coa_from_json(coa_text) == reading.coa()
    assert contracts.corpus_from_json(corpus_text) == reading.corpus()
    assert coa_text == contracts.coa_to_json(reading.coa())
    assert corpus_text == contracts.corpus_to_json(reading.corpus())
    assert reading.corpus().rows
    assert ("Ausgaben", "Lebensmittel") in [a.path for a in reading.coa().accounts]
    assert err == ""


@pytest.mark.parametrize("name", ["coa", "corpus"])
def test_contract_selects_one_document(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    main = ledger(tmp_path)

    assert export(main, "--contract", name) == 0

    reading = reader.read(main, SOURCES)
    expected = {
        "coa": contracts.coa_to_json(reading.coa()),
        "corpus": contracts.corpus_to_json(reading.corpus()),
    }
    assert capsys.readouterr().out == expected[name] + "\n"


def test_every_source_account_reaches_the_reader(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cash = """\
2020-01-01 open Aktiva:Bargeld
2026-03-05 * "BEISPIELKIOSK"
  Aktiva:Bargeld          -3.00 EUR
  Ausgaben:Lebensmittel    3.00 EUR
"""
    main = ledger(tmp_path, cash)

    code = export(main, "--source-account", "Aktiva:Bargeld", "--contract", "corpus")

    assert code == 0
    corpus = contracts.corpus_from_json(capsys.readouterr().out)
    assert {row.source_account for row in corpus.rows} == {*SOURCES, ("Aktiva", "Bargeld")}


def test_the_exported_corpus_is_a_backtest_input(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert export(ledger(tmp_path), "--contract", "corpus") == 0
    (line,) = documents(capsys.readouterr().out)
    corpus = write(tmp_path, "corpus.json", line + "\n")
    assert export(ledger(tmp_path), "--contract", "coa") == 0
    (coa_line,) = documents(capsys.readouterr().out)
    coa = write(tmp_path, "coa.json", coa_line + "\n")
    report = tmp_path / "report.json"
    normaliser_dir = tmp_path / "normaliser"
    normaliser_dir.mkdir()

    code = trial.main(
        [
            "backtest",
            "--corpus",
            str(corpus),
            "--coa",
            str(coa),
            "--out",
            str(report),
            "--max-distance",
            "0.5",
            "--min-margin",
            "0.5",
            "--normaliser-dir",
            str(normaliser_dir),
        ]
    )

    assert code == 0
    assert report.is_file()


def test_output_is_utf8_and_leaves_the_stream_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main = ledger(tmp_path)
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="ascii", errors="backslashreplace")
    stream.write("written before\n")
    monkeypatch.setattr(sys, "stdout", stream)

    assert export(main, "--contract", "corpus") == 0

    # UTF-8 under the stream's text layer, which keeps its encoding and error handler.
    assert (stream.encoding, stream.errors) == ("ascii", "backslashreplace")
    corpus = contracts.corpus_to_json(reader.read(main, SOURCES).corpus())
    assert "Ü" in corpus
    assert raw.getvalue().decode("utf-8") == f"written before\n{corpus}\n"


class _Trickle(io.RawIOBase):
    """A raw stream, as standard output's is under ``python -u``: a write may take part."""

    name = "<stdout>"

    def __init__(self) -> None:
        super().__init__()
        self.taken = bytearray()

    def writable(self) -> bool:
        return True

    def write(self, data: Buffer, /) -> int:
        part = bytes(memoryview(data)[:7])
        self.taken += part
        return len(part)


def test_output_is_written_whole_to_a_stream_that_takes_part_of_each_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main = ledger(tmp_path)
    raw = _Trickle()
    stream = io.TextIOWrapper(raw, encoding="utf-8", write_through=True)
    monkeypatch.setattr(sys, "stdout", stream)

    assert export(main, "--contract", "corpus") == 0

    corpus = contracts.corpus_to_json(reader.read(main, SOURCES).corpus())
    assert raw.taken.decode("utf-8") == corpus + "\n"


def test_what_a_plugin_prints_stays_off_standard_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    write(
        tmp_path,
        "autobook_test_export_noisy.py",
        "__plugins__ = ['run']\n"
        "print('said at import')\n"
        "def run(entries, options_map):\n"
        "    print('said while loading')\n"
        "    return entries, []\n",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "autobook_test_export_noisy", raising=False)
    main = ledger(tmp_path, 'plugin "autobook_test_export_noisy"\n')

    assert export(main, "--contract", "coa") == 0

    out, err = capsys.readouterr()
    (line,) = documents(out)
    contracts.coa_from_json(line)
    assert "said at import" in err
    assert "said while loading" in err


def test_what_a_plugin_writes_to_descriptor_1_stays_off_standard_output(
    tmp_path: Path, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Past sys.stdout: straight to the file descriptor, and through sys.__stdout__,
    # whose buffer is not flushed until later.
    write(
        tmp_path,
        "autobook_test_export_descriptor.py",
        "import os, sys\n"
        "__plugins__ = ['run']\n"
        "os.write(1, b'written at import\\n')\n"
        "def run(entries, options_map):\n"
        "    os.write(1, b'written while loading\\n')\n"
        "    sys.__stdout__.write('left in the buffer\\n')\n"
        "    return entries, []\n",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "autobook_test_export_descriptor", raising=False)
    main = ledger(tmp_path, 'plugin "autobook_test_export_descriptor"\n')

    assert export(main, "--contract", "coa") == 0

    out, err = capfd.readouterr()
    # The same ledger without the plugin, which a second load would run again.
    (tmp_path / "quiet").mkdir()
    quiet = reader.read(ledger(tmp_path / "quiet"), SOURCES)
    assert out == contracts.coa_to_json(quiet.coa()) + "\n"
    for said in ("written at import", "written while loading", "left in the buffer"):
        assert said in err


@pytest.mark.parametrize(
    ("plugin", "said"),
    [
        (
            # C's stdio holds what is written to a pipe or a file in a buffer of its
            # own, and writes it out as the process exits.
            "import ctypes\n"
            "__plugins__ = ['run']\n"
            "libc = ctypes.CDLL(None)\n"
            "libc.printf(b'printed at import\\n')\n"
            "def run(entries, options_map):\n"
            "    libc.puts(b'put while loading')\n"
            "    return entries, []\n",
            [b"printed at import", b"put while loading"],
        ),
        (
            # A writer of the plugin's own on the descriptor, whose buffer is written
            # out as the process exits.
            "__plugins__ = ['run']\n"
            "out = open(1, 'w', closefd=False)\n"
            "def run(entries, options_map):\n"
            "    out.write('held in its own buffer\\n')\n"
            "    return entries, []\n",
            [b"held in its own buffer"],
        ),
        (
            # A write as the process exits.
            "import atexit, os\n"
            "__plugins__ = ['run']\n"
            "def run(entries, options_map):\n"
            "    atexit.register(os.write, 1, b'said at exit\\n')\n"
            "    return entries, []\n",
            [b"said at exit"],
        ),
    ],
    ids=["c-stdio", "own-writer", "at-exit"],
)
def test_what_a_plugin_writes_out_as_the_process_ends_stays_off_standard_output(
    tmp_path: Path, plugin: str, said: list[bytes]
) -> None:
    # Written after the command has returned, so the command runs as a process of its
    # own: its standard output a pipe, the corpus going where `> corpus.json` sends it.
    write(tmp_path, "autobook_test_export_late.py", plugin)
    ledger(tmp_path, 'plugin "autobook_test_export_late"\n')

    child = subprocess.run(  # noqa: S603 - the interpreter running this test
        command(tmp_path, "--contract", "corpus"),
        env=environment(tmp_path),
        capture_output=True,
        check=False,
        timeout=120,
    )

    assert child.returncode == 0, child.stderr.decode("utf-8", "replace")
    assert child.stdout.decode("utf-8") == quiet_corpus(tmp_path)
    for text in said:
        assert text in child.stderr


@pytest.mark.parametrize(
    ("argv", "code"),
    [(("--contract", "corpus"), 0), (("--source-account", "Aktiva:Sparkonto"), 2)],
    ids=["exported", "usage-error"],
)
def test_with_standard_error_closed_what_a_plugin_writes_stays_off_standard_output(
    tmp_path: Path, argv: tuple[str, ...], code: int
) -> None:
    # Descriptor 2 is then the lowest free one, where a plain copy of descriptor 1
    # would go, and there is no standard error to point descriptor 1 at; sys.stderr is
    # None, and no plugin's sys.stdout may be.
    write(
        tmp_path,
        "autobook_test_export_unheard.py",
        "import os, sys\n"
        "__plugins__ = ['run']\n"
        "os.write(1, b'written at import\\n')\n"
        "sys.stdout.write('written through sys.stdout at import\\n')\n"
        "sys.stdout.flush()\n"
        "def run(entries, options_map):\n"
        "    os.write(1, b'written while loading\\n')\n"
        "    sys.stdout.write('written through sys.stdout while loading\\n')\n"
        "    sys.stdout.flush()\n"
        "    return entries, []\n",
    )
    ledger(tmp_path, 'plugin "autobook_test_export_unheard"\n')

    child = subprocess.run(  # noqa: S603 - the interpreter running this test
        [sys.executable, "-c", STDERR_CLOSED, *command(tmp_path, *argv)],
        env=environment(tmp_path),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=False,
        timeout=120,
    )

    assert child.returncode == code
    assert child.stdout.decode("utf-8") == (quiet_corpus(tmp_path) if code == 0 else "")
    assert child.stderr == b""  # closed: nothing reached it, the reason included


def test_with_no_sys_stderr_a_plugin_writes_to_the_null_device_while_loading(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # None is what Python makes of a standard error that was closed at start. The
    # plugin keeps the sys.stdout it wrote to, and writes what sys.stderr would take
    # but UTF-8 cannot encode as it is (a byte Python decoded to a lone surrogate).
    write(
        tmp_path,
        "autobook_test_export_aside.py",
        "import sys\n"
        "__plugins__ = ['run']\n"
        "streams = []\n"
        "def run(entries, options_map):\n"
        "    streams.append(sys.stdout)\n"
        "    sys.stdout.write('written through sys.stdout while loading: \\udcff\\n')\n"
        "    sys.stdout.flush()\n"
        "    return entries, []\n",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "autobook_test_export_aside", raising=False)
    monkeypatch.setattr(sys, "stderr", None)
    main = ledger(tmp_path, 'plugin "autobook_test_export_aside"\n')

    assert export(main, "--contract", "corpus") == 0

    (stream,) = importlib.import_module("autobook_test_export_aside").streams
    assert stream.name == os.devnull
    assert stream.closed  # once the ledger has loaded
    assert capsys.readouterr().out == quiet_corpus(tmp_path)


# --- failures: nothing on standard output, a reason on standard error ----------------


def assert_reported(capsys: pytest.CaptureFixture[str], *reasons: str) -> None:
    out, err = capsys.readouterr()
    assert out == ""
    assert "Traceback" not in err
    assert FRAME.search(err) is None
    for reason in reasons:
        assert reason in err


@pytest.mark.parametrize("flags", [(), ("--contract", "coa"), ("--contract", "corpus")])
def test_a_ledger_with_load_errors_prints_no_contract(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], flags: tuple[str, ...]
) -> None:
    main = ledger(tmp_path, "2019-12-31 close Ausgaben:Lebensmittel\n")
    errors = reader.read(main, SOURCES).errors
    assert errors
    assert errors[0].startswith(f"{main}:")

    assert export(main, *flags) != 0

    assert_reported(capsys, *errors)


def test_a_refused_ledger_prints_no_contract(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "shared").mkdir()
    write(tmp_path / "shared", "extra.beancount", 'option "insert_pythonpath" "TRUE"\n')
    main = ledger(tmp_path, 'include "shared/extra.beancount"\n')

    assert export(main) != 0

    assert_reported(capsys, "insert_pythonpath")


@pytest.mark.parametrize(
    ("plugin", "reported"),
    [
        (
            "__plugins__ = ['run']\n"
            "def run(entries, options_map):\n"
            "    raise RuntimeError('the plugin broke')\n",
            [
                'Error applying plugin "autobook_test_export_failing": '
                "RuntimeError: the plugin broke"
            ],
        ),
        (
            "__plugins__ = ['run']\n"
            "def run(entries, options_map):\n"
            "    try:\n"
            "        raise ValueError('the first fault')\n"
            "    except ValueError as exc:\n"
            "        raise RuntimeError('the plugin broke') from exc\n",
            [
                'Error applying plugin "autobook_test_export_failing": '
                "ValueError: the first fault",
                "The above exception was the direct cause of the following exception:",
                "RuntimeError: the plugin broke",
            ],
        ),
        (
            # The second sub-exception was raised, so it has a traceback of its own.
            "__plugins__ = ['run']\n"
            "def fail():\n"
            "    raise KeyError('the second fault')\n"
            "def run(entries, options_map):\n"
            "    try:\n"
            "        fail()\n"
            "    except KeyError as exc:\n"
            "        second = exc\n"
            "    first = ValueError('the first fault')\n"
            "    raise ExceptionGroup('the plugin broke', [first, second])\n",
            [
                'Error applying plugin "autobook_test_export_failing": '
                "ExceptionGroup: the plugin broke (2 sub-exceptions)",
                "| ValueError: the first fault",
                "| KeyError: 'the second fault'",
            ],
        ),
        (
            None,
            [
                'Error importing "autobook_test_export_failing": '
                "ModuleNotFoundError: No module named 'autobook_test_export_failing'"
            ],
        ),
    ],
    ids=["raises", "raises-chained", "raises-group", "missing"],
)
def test_a_plugin_beancount_reports_with_a_traceback_is_reported_without_frames(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    plugin: str | None,
    reported: list[str],
) -> None:
    # Beancount makes these load errors whose message is the whole traceback.
    if plugin is not None:
        write(tmp_path, "autobook_test_export_failing.py", plugin)
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "autobook_test_export_failing", raising=False)
    main = ledger(tmp_path, 'plugin "autobook_test_export_failing"\n')
    (error,) = reader.read(main, SOURCES).errors
    assert "Traceback" in error

    assert export(main) != 0

    out, err = capsys.readouterr()
    assert out == ""
    # The reader's location and Beancount's words, then every exception, in order.
    lines = [line.strip() for line in err.splitlines()]
    first, *rest = reported
    after = lines[lines.index(f"<load>:0: {first}") + 1 :]
    assert [line for line in after if line in rest] == rest
    # No stack frames: no header, no frame, no source line, no markers.
    assert "Traceback" not in err
    assert FRAME.search(err) is None
    assert not [line for line in lines if line.startswith(("raise ", "fail()", "~", "^"))]


@pytest.mark.parametrize(
    ("plugin", "reasons"),
    [
        # Beancount turns none of these into a load error.
        (
            "raise RuntimeError('the plugin broke')\n",
            ["cannot read the ledger: RuntimeError: the plugin broke"],
        ),
        (
            "raise ExceptionGroup('the plugin broke', [ValueError('the inner fault')])\n",
            [
                "cannot read the ledger: ExceptionGroup: the plugin broke (1 sub-exception)",
                "| ValueError: the inner fault",
            ],
        ),
        ("raise SystemExit(0)\n", ["cannot read the ledger: SystemExit: 0"]),
        (
            "__plugins__ = ['run']\ndef run(entries, options_map):\n    raise SystemExit(0)\n",
            ["cannot read the ledger: SystemExit: 0"],
        ),
        # Neither an Exception nor an exit: a task of the plugin's own, cancelled.
        (
            "import asyncio\nraise asyncio.CancelledError('the plugin was cancelled')\n",
            [
                "cannot read the ledger: asyncio.exceptions.CancelledError: "
                "the plugin was cancelled"
            ],
        ),
        # An OSError is about the plugin's files, not about --ledger, even when it is a
        # FileNotFoundError worded as the reader words a --ledger that is not a file.
        (
            "open(__file__ + '.absent')\n",
            [
                "cannot read the ledger: FileNotFoundError: [Errno 2] "
                "No such file or directory: '",
                ".absent'",
            ],
        ),
        (
            "raise FileNotFoundError('rules.txt is not a file')\n",
            ["cannot read the ledger: FileNotFoundError: rules.txt is not a file"],
        ),
        (
            "raise PermissionError(13, 'Permission denied', 'rules.txt')\n",
            [
                "cannot read the ledger: PermissionError: [Errno 13] "
                "Permission denied: 'rules.txt'"
            ],
        ),
    ],
    ids=[
        "raises-on-import",
        "raises-group-on-import",
        "exits-0-on-import",
        "exits-0-while-loading",
        "cancelled-on-import",
        "opens-a-missing-file-on-import",
        "raises-not-a-file-on-import",
        "raises-oserror-on-import",
    ],
)
def test_a_plugin_that_ends_the_load_prints_no_contract(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    plugin: str,
    reasons: list[str],
) -> None:
    write(tmp_path, "autobook_test_export_broken.py", plugin)
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "autobook_test_export_broken", raising=False)
    main = ledger(tmp_path, 'plugin "autobook_test_export_broken"\n')

    assert export(main) != 0

    assert_reported(capsys, *reasons)


def ledger_with_a_plugin_raising(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, raised: str, when: str
) -> Path:
    """A ledger in ``tmp_path/name``, whose plugin raises ``raised`` ``when``."""
    module = f"autobook_test_export_{name}"
    plugin = f"raise {raised}\n"
    if when == "while-loading":
        plugin = f"__plugins__ = ['run']\ndef run(entries, options_map):\n    {plugin}"
    write(tmp_path, f"{module}.py", plugin)
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, module, raising=False)
    (tmp_path / name).mkdir()
    return ledger(tmp_path / name, f'plugin "{module}"\n')


@pytest.mark.parametrize(
    ("raised", "said"),
    [
        (
            "SystemExit(0)",
            [
                "cannot read the ledger: BaseExceptionGroup: "
                "the plugin broke (1 sub-exception)",
                "| SystemExit: 0",
            ],
        ),
        ("KeyboardInterrupt()", ["error: interrupted"]),
    ],
    ids=["exit", "interrupt"],
)
@pytest.mark.parametrize("when", ["on-import", "while-loading"])
def test_a_plugins_exit_or_interrupt_in_a_group_ends_the_run_as_it_does_alone(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    raised: str,
    said: list[str],
    when: str,
) -> None:
    # Beancount passes on a group with more than Exceptions in it, as it does SystemExit.
    group = f"BaseExceptionGroup('the plugin broke', [{raised}])"
    alone = ledger_with_a_plugin_raising(tmp_path, monkeypatch, "alone", raised, when)
    grouped = ledger_with_a_plugin_raising(tmp_path, monkeypatch, "grouped", group, when)
    code = export(alone)
    capsys.readouterr()

    assert export(grouped) == code
    assert code != 0
    assert_reported(capsys, *said)


@pytest.mark.parametrize(
    ("files", "said"),
    [
        (
            # Beancount lets this through: a SyntaxError is no ImportError.
            {
                "autobook_test_export_syntax.py": "__plugins__ = ['run']\n"
                "def run(entries, options_map:\n"
                "    return entries, []\n",
            },
            [
                'error: cannot read the ledger: File "{dir}/autobook_test_export_syntax.py", '
                "line 2",
                "def run(entries, options_map:",
                "SyntaxError: '(' was never closed",
            ],
        ),
        (
            # Raised while the plugin runs, so Beancount makes it a load error.
            {
                "autobook_test_export_syntax.py": "import importlib\n"
                "__plugins__ = ['run']\n"
                "def run(entries, options_map):\n"
                "    importlib.import_module('autobook_test_export_rules')\n"
                "    return entries, []\n",
                "autobook_test_export_rules.py": "RULES = (\n",
            },
            [
                '<load>:0: Error applying plugin "autobook_test_export_syntax": '
                'File "{dir}/autobook_test_export_rules.py", line 1',
                "RULES = (",
                "SyntaxError: '(' was never closed",
            ],
        ),
    ],
    ids=["on-import", "while-loading"],
)
def test_a_syntax_error_is_reported_with_its_location(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    files: dict[str, str],
    said: list[str],
) -> None:
    for name, text in files.items():
        write(tmp_path, name, text)
        monkeypatch.delitem(sys.modules, name.removesuffix(".py"), raising=False)
    monkeypatch.syspath_prepend(str(tmp_path))
    main = ledger(tmp_path, 'plugin "autobook_test_export_syntax"\n')

    assert export(main) != 0

    out, err = capsys.readouterr()
    assert out == ""
    # The file and line to fix, the source line and the error, in Python's order; the
    # stack frames above them are left out.
    expected = [line.replace("{dir}", str(tmp_path)) for line in said]
    lines = [line.strip() for line in err.splitlines()]
    assert [line for line in lines if line in expected] == expected
    assert "Traceback" not in err
    assert FRAME.search(err) is None


@pytest.mark.parametrize(
    "message",
    [
        "Invalid token: '\"Traceback (most recent call last):'\n  detail one\nTail",
        "Traceback (most recent call last): appears literally in this diagnostic",
        "a memo that quotes one:\nTraceback (most recent call last):\n  detail one\nTail",
        # A whole header, with a frame under it, but after other words on its line.
        'memo: Traceback (most recent call last):\n  File "a", line 1, in b\nTail',
        # The words Beancount puts before a plugin's traceback, but not on the first
        # line, where Beancount puts them.
        'memo\nError applying plugin "a": Traceback (most recent call last):\n'
        '  File "a", line 1, in b\nTail',
    ],
    ids=[
        "inside-a-line",
        "starting-a-line",
        "a-line-of-its-own",
        "after-words-above-a-frame",
        "after-beancounts-words-on-a-later-line",
    ],
)
def test_a_load_error_that_only_mentions_a_traceback_is_shown_whole(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    message: str,
) -> None:
    # A plugin reports an error of its own, as Beancount's errors are: a named tuple
    # of a source, a message and an entry. Its message has no traceback in it.
    write(
        tmp_path,
        "autobook_test_export_mentions.py",
        "import collections\n"
        "__plugins__ = ['run']\n"
        "Error = collections.namedtuple('Error', 'source message entry')\n"
        "def run(entries, options_map):\n"
        "    source = {'filename': 'main.beancount', 'lineno': 7}\n"
        f"    return entries, [Error(source, {message!r}, None)]\n",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "autobook_test_export_mentions", raising=False)
    main = ledger(tmp_path, 'plugin "autobook_test_export_mentions"\n')
    assert reader.read(main, SOURCES).errors == (f"main.beancount:7: {message}",)

    assert export(main) != 0

    out, err = capsys.readouterr()
    assert out == ""
    assert err == f"error: the ledger has 1 load error(s):\nmain.beancount:7: {message}\n"


@pytest.mark.parametrize(
    "waiting",
    [
        "    time.sleep(60)\n",
        # As a group of tasks passes Ctrl-C on: in an exception group, here in another.
        "    try:\n"
        "        time.sleep(60)\n"
        "    except KeyboardInterrupt as exc:\n"
        "        tasks = BaseExceptionGroup('the tasks', [exc])\n"
        "        raise BaseExceptionGroup('the plugin', [tasks])\n",
    ],
    ids=["alone", "in-a-group"],
)
def test_an_interrupted_load_prints_no_contract(tmp_path: Path, waiting: str) -> None:
    # Ctrl-C while the ledger loads: SIGINT to the command, while a plugin runs.
    loading = tmp_path / "loading"
    write(
        tmp_path,
        "autobook_test_export_slow.py",
        "import pathlib, time\n"
        "__plugins__ = ['run']\n"
        "def run(entries, options_map):\n"
        f"    pathlib.Path({str(loading)!r}).touch()\n"
        f"{waiting}"
        "    return entries, []\n",
    )
    ledger(tmp_path, 'plugin "autobook_test_export_slow"\n')

    with subprocess.Popen(  # noqa: S603 - the interpreter running this test
        command(tmp_path, script=CTRL_C_HANDLED + CONSOLE_SCRIPT),
        env=environment(tmp_path),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as child:
        deadline = time.monotonic() + 60
        while not loading.exists() and child.poll() is None and time.monotonic() < deadline:
            time.sleep(0.01)
        child.send_signal(signal.SIGINT)  # nothing, if the command has ended
        try:
            out, err = child.communicate(timeout=60)
        except subprocess.TimeoutExpired:
            child.kill()
            raise

    assert child.returncode == 130, err.decode("utf-8", "replace")
    assert loading.exists()
    assert out == b""
    assert err == b"error: interrupted\n"


@pytest.mark.parametrize("name", ["absent.beancount", "."])
def test_a_ledger_path_that_is_not_a_file_is_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    main = tmp_path / name

    assert export(main) == 2

    # The reader's own words, as they are: no "cannot read the ledger" before them.
    assert capsys.readouterr() == ("", f"error: {main} is not a file\n")


@pytest.mark.parametrize("account", ["Aktiva:Sparkonto", "Aktiva", "Assets:Girokonto", ""])
def test_a_source_account_the_ledger_does_not_open_is_a_usage_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], account: str
) -> None:
    # Beside one the ledger does open: every source account is checked.
    assert export(ledger(tmp_path), "--source-account", account) == 2

    assert_reported(capsys, f"opens no account {account!r}")


@pytest.mark.parametrize(
    ("argv", "reason"),
    [
        (("export", "--source-account", SOURCE), "--ledger"),
        (("export", "--ledger", "main.beancount"), "--source-account"),
        (
            ("export", "--ledger", "a", "--source-account", SOURCE, "--contract", "existing"),
            "--contract",
        ),
        ((), "command"),
    ],
)
def test_incomplete_or_unknown_arguments_are_usage_errors(
    capsys: pytest.CaptureFixture[str], argv: tuple[str, ...], reason: str
) -> None:
    assert autobook(*argv) == 2

    assert_reported(capsys, reason)


class _FullDisk(io.StringIO):
    def write(self, text: str) -> int:
        raise OSError(28, "No space left on device")


@pytest.mark.parametrize(
    "stdout",
    # None is what Python makes of a standard output that was closed at start.
    [_FullDisk(), None],
    ids=["full-disk", "closed"],
)
def test_output_that_cannot_be_written_is_reported(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    stdout: io.StringIO | None,
) -> None:
    main = ledger(tmp_path)
    monkeypatch.setattr(sys, "stdout", stdout)

    assert export(main) != 0

    err = capsys.readouterr().err
    assert "cannot write to standard output" in err
    assert "Traceback" not in err


def test_output_to_a_stream_a_plugin_closed_is_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # A plugin can close sys.__stdout__, here the stream the caller pointed sys.stdout
    # at. (The installed command writes to a copy of descriptor 1, which no plugin has.)
    write(
        tmp_path,
        "autobook_test_export_closing.py",
        "import sys\n"
        "__plugins__ = ['run']\n"
        "def run(entries, options_map):\n"
        "    sys.__stdout__.close()\n"
        "    return entries, []\n",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "autobook_test_export_closing", raising=False)
    stream = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
    monkeypatch.setattr(sys, "stdout", stream)
    monkeypatch.setattr(sys, "__stdout__", stream)
    main = ledger(tmp_path, 'plugin "autobook_test_export_closing"\n')

    assert export(main) != 0

    assert stream.closed
    err = capsys.readouterr().err
    assert "cannot write to standard output" in err
    assert "Traceback" not in err
