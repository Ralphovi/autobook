"""``autobook trial mine`` and the candidate file of the mined rules.

Proposal 0004 section 4 and R2, proposal 0005 section 4.2. The command runs over a
synthetic corpus, ``coa`` and rules file in ``tmp_path`` (the rules file passed with
``--rules``), with the staging store found through ``XDG_DATA_HOME``. Every memo, merchant,
creditor ID and account is invented; the gates and bars are test inputs, not a
recommendation.

The names this adds are imported inside test bodies, never at module level or in a
fixture, so that a missing one fails a test and not the collection.
"""

from __future__ import annotations

import datetime
import hashlib
import importlib
import os
import re
import sqlite3
import stat
import tempfile
from pathlib import Path
from typing import Any

import pytest

from autobook import cli, contracts, staging

CHECKING = "Assets:Checking"
CLEARING = "Assets:Clearing"
FOOD = "Expenses:Food"
FUN = "Expenses:Fun"
POWER = "Expenses:Power"
BOOKS = "Expenses:Books"
BUILD = "Expenses:Build"

CREDITOR = "DE98ZZZ09999999999"
POWER_MEMO = f"CRED+{CREDITOR} SVWZ+ABSCHLAG"
# What no message may quote: a token, a memo, a creditor ID, an account.
SECRETS = ("ZETA", "KAPPA", "OMEGA", "ABSCHLAG", CREDITOR, "Assets:", "Expenses:")

CUTOFF = "2025-01-01"  # twelve months before the newest row of every corpus here
BARS = ("--min-precision", "0.9", "--min-held-out", "3")

# The rule ID is the user's own label: no message may show it.
PRIVATE_RULE = "rewe-am-eck"
RULES = f"""version = 1

[[rule]]
id = "{PRIVATE_RULE}"
match = {{ pattern = '^HANDMADE(?!\\w)' }}
target = "Expenses:Fun"
"""

# The fixed messages.
BAD_PRECISION = "error: min_precision: not a decimal from 0 to 1\n"
BAD_HELD_OUT = "error: min_held_out: not a whole number of rows, at least 1\n"
BAD_RULES = (
    "error: the rules file is missing, unreadable, not private (mode 0600) or not valid"
    " (RulesError)\n"
)
GUARDED = "error: --out is the rules file or the staging store: nothing was written\n"

# The parser's reasons.
CHANGED = (
    "a measured column, the ID, a bar or the cutoff was changed (only the status and the"
    " target may be edited)"
)
STATUS = "unknown status"
TWICE = "the ID occurs twice"
COLUMNS = "not a candidate line: its columns do not parse"
CONTROL = "a control or format character (a tab, CR and bidi controls included)"


def _corpus_row(memo: str, destination: str, day: str) -> contracts.CorpusRow:
    return contracts.CorpusRow(
        raw_memo=memo,
        amount_cents=1290,
        sign="out",
        source_account=tuple(CHECKING.split(":")),
        destination_account=tuple(destination.split(":")),
        post_date=datetime.date.fromisoformat(day),
    )


def _monthly(memo: str, destination: str, year: int, months: range) -> list[Any]:
    return [_corpus_row(memo, destination, f"{year}-{month:02d}-05") for month in months]


# The newest row, so that the default cutoff is `CUTOFF`. One row: never mined.
_NEWEST = _corpus_row("NEUJAHR", BOOKS, "2026-01-01")


def _history(*, zeta_first_held: str = FOOD, zeta_mined: str = FOOD) -> list[Any]:
    """Four merchants. Held out: the power supplier 3 of 3 right (meets the bars), ZETA 4
    of 5 (precision below), OMEGA 2 of 2 (too few rows), KAPPA none."""
    return [
        *_monthly(POWER_MEMO, POWER, 2024, range(1, 9)),
        *_monthly(POWER_MEMO, POWER, 2025, range(1, 4)),
        *_monthly("ZETA MARKT", zeta_mined, 2024, range(1, 13)),
        _corpus_row("ZETA MARKT", zeta_first_held, "2025-01-05"),
        *_monthly("ZETA MARKT", FOOD, 2025, range(2, 5)),
        _corpus_row("ZETA MARKT", FUN, "2025-05-09"),
        *_monthly("KAPPA VERLAG", BOOKS, 2024, range(1, 9)),
        *_monthly("OMEGA BAUHOF", BUILD, 2024, range(1, 9)),
        *_monthly("OMEGA BAUHOF", BUILD, 2025, range(1, 3)),
        _NEWEST,
    ]


def _digest(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


# --- the file as the user sees it ---------------------------------------------------------

_NAMES = (
    "id",
    "status",
    "tier",
    "match",
    "target",
    "coverage",
    "precision",
    "correct",
    "source",
    "sign",
    "mined",
    "check",
)
_COLUMN = re.compile(r'"(?:[^"\\]|\\.)*"|[^ ]+')


def _lines(text: str) -> list[tuple[int, dict[str, str]]]:
    """Every candidate line: its line number and its columns."""
    found = []
    for number, line in enumerate(text.split("\n"), 1):
        if line and not line.startswith("#"):
            columns = _COLUMN.findall(line)
            assert len(columns) == len(_NAMES), line
            found.append((number, dict(zip(_NAMES, columns, strict=True))))
    return found


def _by_merchant(text: str) -> dict[str, dict[str, str]]:
    words = (CREDITOR, "ZETA", "KAPPA", "OMEGA", "DELTA")
    found: dict[str, dict[str, str]] = {}
    for _, columns in _lines(text):
        (word,) = [w for w in words if w in columns["match"]]
        assert word not in found
        found[word] = columns
    return found


def _comments_under(text: str, number: int) -> list[str]:
    """The ``#`` lines right under the line numbered ``number``."""
    under = []
    for line in text.split("\n")[number:]:
        if not line.startswith("#"):
            break
        under.append(line)
    return under


def _numbers(columns: dict[str, str]) -> tuple[str, str, str]:
    return columns["coverage"], columns["correct"], columns["precision"]


def _edited(text: str, number: int, **changes: str) -> str:
    """``text`` with columns of the candidate line ``number`` replaced."""
    lines = text.split("\n")
    columns = dict(_lines(text))[number] | changes
    lines[number - 1] = " ".join(columns.values())
    return "\n".join(lines)


def _round_trip(text: str) -> Any:
    """The parser's reading of ``text``, checked column by column against the text."""
    rule_candidates = importlib.import_module("autobook.pipeline.rule_candidates")
    saved = rule_candidates.parse(text.encode("utf-8"))
    header = (
        f"# autobook-candidates 1 cutoff={saved.cutoff.isoformat()}"
        f" min-precision={saved.bars.min_precision} min-held-out={saved.bars.min_held_out}"
    )
    assert text.split("\n")[0] == header
    written = _lines(text)
    assert len(saved.lines) == len(written)
    for read, (number, columns) in zip(saved.lines, written, strict=True):
        assert read.number == number
        assert (read.candidate, read.status, str(read.tier), read.sign) == (
            columns["id"],
            columns["status"],
            columns["tier"],
            columns["sign"],
        )
        assert (str(read.coverage), str(read.correct), read.precision) == _numbers(columns)
        for name in ("target", "source", "mined"):
            assert ":".join(getattr(read, name)) == columns[name]
    return saved


# --- the world ----------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def private_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No default path of a test reaches the user's own files."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))


class World:
    def __init__(self, root: Path, capfd: pytest.CaptureFixture[str]) -> None:
        self.root = root
        self.capfd = capfd
        self.rules = root / "rules.toml"
        self.default_rules = root / "config" / "autobook" / "rules.toml"
        self.store = root / "data" / "autobook" / "staging.sqlite3"
        self.out = root / "candidates.txt"
        self.corpus = root / "corpus.json"
        self.coa = root / "coa.json"
        self.normaliser = root / "normaliser"
        self.normaliser.mkdir()

        accounts: list[tuple[str, contracts.Root]] = [
            (CHECKING, "assets"),
            (CLEARING, "assets"),
            *((name, "expenses") for name in (FOOD, FUN, POWER, BOOKS, BUILD)),
        ]
        coa = contracts.CoaContract(
            accounts=tuple(
                contracts.CoaAccount(
                    tuple(name.split(":")), kind, datetime.date(2020, 1, 1), None, ()
                )
                for name, kind in accounts
            )
        )
        self.coa.write_text(contracts.coa_to_json(coa), encoding="utf-8")
        self.history(_history())
        self.write_rules(RULES)

    def history(self, rows: list[Any]) -> None:
        document = contracts.corpus_to_json(contracts.CorpusContract(rows=tuple(rows)))
        self.corpus.write_text(document, encoding="utf-8")

    def write_rules(self, text: str, path: Path | None = None) -> Path:
        path = self.rules if path is None else path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        path.chmod(0o600)
        return path

    def write_store(self) -> Path:
        """Bytes that are no database: opening them as the store would fail."""
        self.store.parent.mkdir(parents=True, mode=0o700)
        self.store.write_bytes(b"synthetic staging store")
        self.store.chmod(0o600)
        return self.store

    def run(
        self,
        *extra: str,
        bars: tuple[str, ...] = BARS,
        out: Path | None = None,
        named_rules: bool = True,
    ) -> tuple[int, str]:
        """``autobook trial mine``: its exit code and what it wrote to standard error."""
        argv = [
            "trial",
            "mine",
            "--corpus",
            str(self.corpus),
            "--coa",
            str(self.coa),
            "--out",
            str(self.out if out is None else out),
            "--max-distance",
            "0.5",
            "--min-margin",
            "0.5",
            "--normaliser-dir",
            str(self.normaliser),
            *(("--rules", str(self.rules)) if named_rules else ()),
            *bars,
            *extra,
        ]
        try:
            code = cli.main(argv)
        except SystemExit as exc:  # argparse refused the arguments
            code = int(str(exc.code))
        output = self.capfd.readouterr()
        assert output.out == ""
        return code, output.err

    def mine(self, *extra: str, bars: tuple[str, ...] = BARS, **options: Any) -> str:
        code, err = self.run(*extra, bars=bars, **options)
        assert code == 0, err
        for secret in (*SECRETS, PRIVATE_RULE):
            assert secret not in err
        return self.out.read_text(encoding="utf-8")

    def refused(self, message: str, *extra: str, **options: Any) -> None:
        """Exit 2 with exactly ``message``, and no ``--out`` or scratch file left."""
        for secret in (*SECRETS, PRIVATE_RULE):
            assert secret not in message
        before = sorted(self.root.rglob("*"))
        assert self.run(*extra, **options) == (2, message)
        assert sorted(self.root.rglob("*")) == before


@pytest.fixture
def world(tmp_path: Path, capfd: pytest.CaptureFixture[str]) -> World:
    return World(tmp_path, capfd)


# --- B1: the output -----------------------------------------------------------------------


def test_every_candidate_is_written_to_a_private_file_whatever_the_bars(
    world: World,
) -> None:
    old = os.umask(0o277)  # the mode does not come from the umask
    try:
        text = world.mine("--json")
    finally:
        os.umask(old)

    assert stat.S_IMODE(world.out.stat().st_mode) == 0o600
    assert text.split("\n")[0] == (
        f"# autobook-candidates 1 cutoff={CUTOFF} min-precision=0.9 min-held-out=3"
    )
    lines = _lines(text)
    # In `mine`'s order: tier, source, sign, key.
    assert [(c["tier"], c["match"]) for _, c in lines] == [
        ("1", f'"{CREDITOR}"'),
        ("4", r'"^KAPPA\\ VERLAG(?!\\w)"'),
        ("4", r'"^OMEGA\\ BAUHOF(?!\\w)"'),
        ("4", r'"^ZETA\\ MARKT(?!\\w)"'),
    ]
    for _, columns in lines:
        assert columns["status"] == "?"
        assert (columns["source"], columns["sign"]) == (CHECKING, "out")
        assert columns["target"] == columns["mined"]
        assert re.fullmatch(r"[0-9a-f]{16}", columns["check"])
    found = _by_merchant(text)
    assert {word: (c["target"], *_numbers(c)) for word, c in found.items()} == {
        CREDITOR: (POWER, "3", "3", "1.0000"),
        "ZETA": (FOOD, "5", "4", "0.8000"),  # below the precision bar
        "OMEGA": (BUILD, "2", "2", "1.0000"),  # below the row bar
        "KAPPA": (BOOKS, "0", "0", "-"),  # unproven
    }
    disagreeing = {
        columns["mined"]: [
            line for line in _comments_under(text, number) if "disagrees" in line
        ]
        for number, columns in lines
    }
    assert disagreeing == {
        POWER: [],
        BOOKS: [],
        BUILD: [],
        FOOD: [f'#     disagrees 2025-05-09 {FUN} "ZETA MARKT"'],
    }
    _round_trip(text)


def test_the_bars_only_change_the_header_and_what_the_check_binds(world: World) -> None:
    strict = ("--min-precision", "1", "--min-held-out", "1000")
    first, second = world.mine(), world.mine(bars=strict)
    assert second.split("\n")[0].endswith(" min-precision=1 min-held-out=1000")
    without_check = [
        [{k: v for k, v in c.items() if k != "check"} for _, c in _lines(text)]
        for text in (first, second)
    ]
    assert without_check[0] == without_check[1]
    for (_, one), (_, other) in zip(_lines(first), _lines(second), strict=True):
        assert one["check"] != other["check"]
    _round_trip(second)


@pytest.mark.parametrize(
    ("option", "value", "message"),
    [
        ("--min-precision", "1.01", BAD_PRECISION),
        ("--min-precision", "-0.1", BAD_PRECISION),
        ("--min-precision", "nan", BAD_PRECISION),
        ("--min-precision", "9e-1", BAD_PRECISION),
        ("--min-held-out", "0", BAD_HELD_OUT),
        ("--min-held-out", "-1", BAD_HELD_OUT),
        ("--min-held-out", "2.5", BAD_HELD_OUT),
    ],
)
def test_a_bar_out_of_range_is_refused(
    world: World, option: str, value: str, message: str
) -> None:
    given = dict(zip(BARS[::2], BARS[1::2], strict=True)) | {option: value}
    world.refused(message, bars=tuple(part for pair in given.items() for part in pair))
    assert not world.out.exists()
    world.mine(bars=BARS)


@pytest.mark.parametrize("missing", ["--min-precision", "--min-held-out"])
def test_each_bar_is_required(world: World, missing: str) -> None:
    at = BARS.index(missing)
    code, err = world.run(bars=BARS[:at] + BARS[at + 2 :])
    assert code == 2
    assert missing in err
    assert not world.out.exists()
    world.mine()


# --- B1a: standalone numbers --------------------------------------------------------------


def test_each_line_is_scored_on_its_own(world: World) -> None:
    """One merchant, two destinations told apart by the creditor ID. Scored together, the
    creditor-ID rule takes the power rows and the merchant pattern looks flawless; alone,
    the pattern books every one of them as food."""
    with_creditor = f"ZETA MARKT CRED+{CREDITOR}"
    world.history(
        [
            *_monthly("ZETA MARKT", FOOD, 2024, range(1, 13)),
            *_monthly("ZETA MARKT", FOOD, 2025, range(1, 5)),
            *_monthly(with_creditor, POWER, 2024, range(1, 13)),
            *_monthly(with_creditor, POWER, 2025, range(1, 5)),
            _NEWEST,
        ]
    )
    text = world.mine()

    (first, creditor), (second, pattern) = _lines(text)
    assert (creditor["tier"], creditor["mined"]) == ("1", POWER)
    assert (pattern["tier"], pattern["mined"]) == ("4", FOOD)
    assert _numbers(creditor) == ("4", "4", "1.0000")
    assert _numbers(pattern) == ("8", "4", "0.5000")
    assert not [line for line in _comments_under(text, first) if "disagrees" in line]
    assert [line for line in _comments_under(text, second) if "disagrees" in line] == [
        f'#     disagrees 2025-{month:02d}-05 {POWER} "ZETA MARKT CRED+{CREDITOR}"'
        for month in range(1, 5)
    ]
    _round_trip(text)


# --- B2: the candidate ID -----------------------------------------------------------------


def _ids(text: str) -> dict[str, str]:
    return {word: columns["id"] for word, columns in _by_merchant(text).items()}


def test_the_id_names_the_mined_rule_and_nothing_measured(world: World) -> None:
    first = world.mine()
    ids = _ids(first)
    assert len(set(ids.values())) == 4
    for cid in ids.values():
        assert re.fullmatch(r"[0-9a-f]{16}", cid)
        assert re.fullmatch(r"[a-z0-9][a-z0-9-]*", f"mined-{cid}")
    assert _ids(world.mine()) == ids

    # Only a held-out row, not the newest, books elsewhere: same IDs, other numbers.
    world.history(_history(zeta_first_held=FUN))
    second = world.mine()
    assert _ids(second) == ids
    assert _numbers(_by_merchant(second)["ZETA"]) == ("5", "3", "0.6000")

    # The mined destination is part of the ID.
    world.history(_history(zeta_mined=BUILD))
    third = _ids(world.mine())
    assert third["ZETA"] != ids["ZETA"]
    assert {k: v for k, v in third.items() if k != "ZETA"} == {
        k: v for k, v in ids.items() if k != "ZETA"
    }


# --- B3: already in the rules file --------------------------------------------------------


def test_a_candidate_the_rules_file_holds_is_not_offered(world: World) -> None:
    held = _ids(world.mine())["ZETA"]
    # Written by hand, with another match and target: the ID alone says it is there.
    world.write_rules(RULES.replace(PRIVATE_RULE, f"mined-{held}"))
    text = world.mine()
    assert sorted(_ids(text)) == sorted([CREDITOR, "KAPPA", "OMEGA"])
    _round_trip(text)


# --- the settings mining takes ------------------------------------------------------------


def test_a_flag_word_of_the_rules_file_or_the_command_line_is_never_mined(
    world: World,
) -> None:
    assert "ZETA" in _ids(world.mine())
    world.write_rules(
        RULES.replace("version = 1\n", 'version = 1\nambiguity_flags = ["ZETA"]\n')
    )
    assert sorted(_ids(world.mine())) == sorted([CREDITOR, "KAPPA", "OMEGA"])
    both = world.mine("--ambiguity-flag", "OMEGA")
    assert sorted(_ids(both)) == sorted([CREDITOR, "KAPPA"])
    _round_trip(both)


def test_a_clearing_account_is_never_mined(world: World) -> None:
    world.history([*_history(), *_monthly("DELTA KASSE", CLEARING, 2024, range(1, 9))])
    assert "DELTA" in _ids(world.mine())
    assert "DELTA" not in _ids(world.mine("--clearing-account", CLEARING))


# --- B4: the strict format ----------------------------------------------------------------


def _refusal(data: bytes) -> tuple[int, str]:
    rule_candidates = importlib.import_module("autobook.pipeline.rule_candidates")
    with pytest.raises(rule_candidates.CandidateFileError) as caught:
        rule_candidates.parse(data)
    error = caught.value
    assert str(error) == f"candidate file line {error.line}: {error.reason}"
    for secret in SECRETS:
        assert secret not in str(error)
    return error.line, error.reason


def test_the_status_and_the_target_are_the_users(world: World) -> None:
    text = world.mine()
    (first, one), (second, two) = _lines(text)[:2]
    edited = _edited(_edited(text, first, status="a", target=FUN), second, status="x")
    edited += "# a note of my own\n\n"
    saved = _round_trip(edited)
    assert [line.status for line in saved.lines] == ["a", "x", "?", "?"]
    assert ":".join(saved.lines[0].target) == FUN
    assert ":".join(saved.lines[0].mined) == one["mined"]
    assert [saved.lines[0].candidate, saved.lines[1].candidate] == [one["id"], two["id"]]


@pytest.mark.parametrize(
    ("column", "value", "reason"),
    [
        ("coverage", "50", CHANGED),
        ("correct", "5", CHANGED),
        ("precision", "1.0000", CHANGED),
        ("id", "0123456789abcdef", CHANGED),
        ("tier", "1", CHANGED),
        ("match", r'"^ZETA(?!\\w)"', CHANGED),
        ("source", CLEARING, CHANGED),
        ("sign", "in", CHANGED),
        ("mined", FUN, CHANGED),
        ("check", "0123456789abcdef", CHANGED),
        ("status", "y", STATUS),
        ("status", "A", STATUS),
        ("status", "ax", STATUS),
        ("target", "Expenses:", "a malformed column"),
        ("target", "Expenses: Fun", COLUMNS),
        ("match", '"unclosed', COLUMNS),
    ],
)
def test_an_edited_line_is_refused_with_its_number(
    world: World, column: str, value: str, reason: str
) -> None:
    text = world.mine()
    number = _lines(text)[-1][0]
    _round_trip(text)
    assert _refusal(_edited(text, number, **{column: value}).encode()) == (number, reason)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (f"cutoff={CUTOFF}", "cutoff=2024-12-31"),
        ("min-precision=0.9", "min-precision=0.5"),
        ("min-held-out=3", "min-held-out=1"),
    ],
)
def test_an_edited_header_is_refused_at_the_first_candidate(
    world: World, old: str, new: str
) -> None:
    text = world.mine()
    first = _lines(text)[0][0]
    assert _refusal(text.replace(old, new, 1).encode()) == (first, CHANGED)


def test_a_duplicated_id_and_broken_framing_are_refused(world: World) -> None:
    text = world.mine()
    lines = text.split("\n")
    number = _lines(text)[0][0]
    line = lines[number - 1]

    def with_line(*new: str) -> bytes:
        return "\n".join([*lines[: number - 1], *new, *lines[number:]]).encode()

    assert _refusal(with_line(line, line)) == (number + 1, TWICE)
    assert _refusal(with_line(line.rsplit(" ", 1)[0])) == (number, COLUMNS)
    assert _refusal(with_line(line + " extra")) == (number, COLUMNS)
    assert _refusal(with_line(line[:20], line[20:])) == (number, COLUMNS)
    assert _refusal(with_line(line + "\r")) == (number, CONTROL)
    assert _refusal(with_line(line.replace(" ", "\t", 1))) == (number, CONTROL)
    assert _refusal(with_line(line.replace('"', '"\u2028', 1))) == (number, CONTROL)
    assert _refusal(with_line(line + " " * 9000)) == (
        number,
        "the line is longer than 8192 bytes",
    )
    broken = line.encode().replace(b"?", b"\xff", 1)
    assert _refusal(with_line(line).replace(line.encode(), broken)) == (
        number,
        "the file is not UTF-8",
    )
    assert _refusal(text.encode()[:-1]) == (
        len(lines) - 1,
        "the last line does not end with a line feed",
    )
    assert _refusal(b"\xef\xbb\xbf" + text.encode()) == (
        1,
        "the file starts with a byte order mark",
    )
    header = "not the header of a candidate file"
    assert _refusal("\n".join(lines[1:]).encode()) == (1, header)
    assert _refusal(b"") == (1, header)
    assert _refusal(text.replace(CUTOFF, "2025-13-01", 1).encode()) == (
        1,
        "the header's cutoff or bars are malformed",
    )


def test_output_the_parser_would_refuse_does_not_replace_out(world: World) -> None:
    world.out.write_text("an earlier file\n", encoding="utf-8")
    world.history([*_history(), *_monthly("LANG" * 2500, FOOD, 2024, range(1, 9))])
    world.refused(
        "error: the candidate file would not be read back (the line is longer than 8192"
        " bytes)\n"
    )
    assert world.out.read_text(encoding="utf-8") == "an earlier file\n"
    world.history(_history())
    world.mine()


# --- B5: memos that try to break the framing ----------------------------------------------

_HOSTILE = (
    'EVIL" }\n[[rule]]\nid = "x',
    "UMBRA\u2028LADEN",
    "NIMBUS\u0085HAUS",
    "QUARZ\u202eDIENST",
    "VULKAN\x7fWERK",
)


def _one_line_each(text: str, count: int) -> None:
    """``count`` candidate lines, and nothing that any reader would take for a line."""
    assert text.splitlines() == text.split("\n")[:-1]
    assert len(_lines(text)) == count
    for line in text.splitlines()[1:]:
        assert line.startswith("#") or re.match(r"[0-9a-f]{16} ", line)
    assert not set("\x7f\x85\u2028\u202e\r\t") & set(text)


def test_a_hostile_memo_stays_one_line_and_keeps_its_key(world: World) -> None:
    normaliser = importlib.import_module("autobook.pipeline.normaliser")
    rule_pattern = importlib.import_module("autobook.pipeline.rule_pattern")
    loaded = normaliser.load(world.normaliser)
    tokens = [loaded.normalise(memo, ("Assets", "Checking")).token for memo in _HOSTILE]
    # What the normaliser does not turn into a space does reach the file.
    assert any("\u202e" in token for token in tokens)
    assert any("\x7f" in token for token in tokens)
    assert any('"' in token for token in tokens)
    rows = [_NEWEST]
    for memo in _HOSTILE:
        rows += _monthly(memo, FOOD, 2024, range(1, 9))
        rows.append(_corpus_row(memo, FUN, "2025-02-05"))  # shown in a comment
    world.history(rows)

    text = world.mine()

    _one_line_each(text, len(_HOSTILE))
    assert len([line for line in text.split("\n") if "disagrees" in line]) > len(_HOSTILE)
    saved = _round_trip(text)
    assert sorted(line.key for line in saved.lines) == sorted(
        str(rule_pattern.literal_pattern(token)) for token in tokens
    )


def test_the_writer_escapes_whatever_a_key_or_token_holds() -> None:
    """The normaliser turns line breaks into spaces; the writer does not lean on it."""
    rule_candidates = importlib.import_module("autobook.pipeline.rule_candidates")
    mining = importlib.import_module("autobook.pipeline.mining")
    classifier = importlib.import_module("autobook.pipeline.classifier")
    hostile = 'A"\\ B\n[[rule]]\r\t\x00\x7f\x85\u2028\u2029\u202e\U000e0001Z'
    source, destination = ("Assets", "Checking"), ("Expenses", "Food")
    row = classifier.IndexRow(
        hostile, source, "out", destination, datetime.date(2025, 2, 5), "observed", "1"
    )
    candidate = mining.Candidate(
        4,
        source,
        "out",
        hostile,
        destination,
        1.0,
        6,
        held_out_coverage=1,
        held_out_disagreeing=(row,),
    )
    data = rule_candidates.render(
        [candidate],
        cutoff=datetime.date(2025, 1, 1),
        bars=rule_candidates.parse_bars("0.9", "3"),
    )
    _one_line_each(data.decode("utf-8"), 1)
    (line,) = rule_candidates.parse(data).lines
    assert line.key == hostile
    assert line.candidate == rule_candidates.candidate_id(candidate)


# --- B6: what `--out` must not replace ----------------------------------------------------


def _alias(kind: str, target: Path, alias: Path) -> Path:
    if kind == "same":
        return target
    if kind == "symlink":
        alias.symlink_to(target)
    else:
        os.link(target, alias)
    return alias


@pytest.mark.parametrize("kind", ["same", "symlink", "hardlink"])
@pytest.mark.parametrize("guarded", ["rules", "default-rules", "store"])
def test_out_may_not_be_the_rules_file_or_the_store(
    world: World, monkeypatch: pytest.MonkeyPatch, guarded: str, kind: str
) -> None:
    world.write_rules(RULES, world.default_rules)
    world.write_store()
    target = {
        "rules": world.rules,
        "default-rules": world.default_rules,  # kept although `--rules` names another
        "store": world.store,
    }[guarded]
    out = _alias(kind, target, world.root / "alias")
    before = _digest(target)

    with monkeypatch.context() as patched:

        def nothing_is_made(*args: Any, **kwargs: Any) -> None:
            raise AssertionError("a file was made before the refusal")

        patched.setattr(tempfile, "mkstemp", nothing_is_made)
        world.refused(GUARDED, out=out)
    assert _digest(target) == before
    assert out.is_symlink() == (kind == "symlink")

    other = world.root / "unrelated.txt"
    assert world.run(out=other) == (0, "")
    assert _lines(other.read_text(encoding="utf-8"))
    assert _digest(target) == before


@pytest.mark.parametrize("kind", ["same", "symlink", "hardlink"])
@pytest.mark.parametrize("guarded", ["rules", "store"])
def test_out_may_not_be_a_default_file_reached_without_rules(
    world: World, guarded: str, kind: str
) -> None:
    world.write_rules(RULES, world.default_rules)
    world.write_store()
    target = world.default_rules if guarded == "rules" else world.store
    out = _alias(kind, target, world.root / "alias")
    before = _digest(target)

    world.refused(GUARDED, out=out, named_rules=False)
    assert _digest(target) == before

    assert world.run(out=world.root / "unrelated.txt", named_rules=False) == (0, "")
    assert _digest(target) == before


# --- B7: privacy and read-only ------------------------------------------------------------

_BAD_RULES = {
    "a-malformed-field": RULES + 'auto = "yes"\n',
    "a-duplicated-id": RULES + RULES.split("\n\n", 1)[1],
    "not-toml": RULES + "[[rule\n",
}


@pytest.mark.parametrize("named", [True, False], ids=["named", "default"])
@pytest.mark.parametrize(
    "fault", [*_BAD_RULES, "not-private", "unreadable", "a-directory", "a-dangling-link"]
)
def test_a_rules_file_that_cannot_be_taken_is_refused_without_its_words(
    world: World, fault: str, named: bool
) -> None:
    path = world.rules if named else world.default_rules
    world.write_rules(_BAD_RULES.get(fault, RULES), path)
    if fault == "not-private":
        path.chmod(0o644)
    elif fault == "unreadable":
        if os.geteuid() == 0:
            pytest.skip("root reads every file")
        path.chmod(0o000)
    elif fault in ("a-directory", "a-dangling-link"):
        path.unlink()
        if fault == "a-directory":
            path.mkdir(mode=0o700)
        else:
            path.symlink_to(world.root / "nowhere")
    before = path.lstat()

    world.refused(BAD_RULES, named_rules=named)
    assert not world.out.exists()
    after = path.lstat()
    assert (after.st_ino, after.st_size, after.st_mtime_ns) == (
        before.st_ino,
        before.st_size,
        before.st_mtime_ns,
    )

    if fault == "a-directory":
        path.rmdir()
    else:
        path.unlink()
    world.write_rules(RULES, path)
    world.mine(named_rules=named)


def test_only_the_default_rules_file_may_be_missing(world: World) -> None:
    world.rules.unlink()
    world.refused(BAD_RULES)
    assert len(_lines(world.mine(named_rules=False))) == 4
    assert not world.default_rules.exists()


def test_only_out_is_written_and_staging_is_not_opened(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def opened(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("staging was opened")

    monkeypatch.setattr(staging, "open_store", opened)
    monkeypatch.setattr(staging, "open_current", opened)
    monkeypatch.setattr(sqlite3, "connect", opened)
    world.mine()
    assert not world.store.parent.exists()  # none is made

    world.out.unlink()
    world.write_store()
    inputs = (world.rules, world.store, world.corpus, world.coa)
    before = {path: _digest(path) for path in inputs}
    files = sorted(world.root.rglob("*"))
    world.mine()
    assert {path: _digest(path) for path in inputs} == before
    assert sorted(world.root.rglob("*")) == sorted([*files, world.out])


def test_a_refused_setting_is_named_never_quoted(world: World) -> None:
    code, err = world.run("--clearing-account", "Assets:Nowhere")
    assert code == 2
    assert err == (
        "error: the mining settings were refused (MiningError at clearing_accounts[0])\n"
    )
    assert not world.out.exists()
    world.mine()


def test_an_empty_corpus_has_no_cutoff_to_mine_at(world: World) -> None:
    world.history([])
    world.refused("error: the mining settings were refused (MiningError at rows)\n")
    assert not world.out.exists()
    world.history(_history())
    world.mine()
