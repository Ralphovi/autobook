"""The review file shows the entries that match a row or hold it back, and ``decide`` records
what the user decides on them.

The review-file specification (``docs/design/specs/review-file/v1.md``), R1 to R4. Every
statement is built by ``tests/fixtures/synthetic/ofx_builder.py``; the ledger, the rules
file and the configuration are written to ``tmp_path``, and everything in them is invented.
The commands are called as ``autobook.cli.main([...])``, and staging is read back with plain
SQL. ``review-file`` finds the configuration where it looks by default.

A = ``Assets:Checking`` and B = ``Assets:Savings`` are EUR sources; M = ``Assets:Pound`` is
a source with EUR and GBP statements.

Nothing of Autobook is imported at module scope or in a fixture: a missing piece must fail
a test, not the collection.
"""

from __future__ import annotations

import datetime
import importlib
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterator, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from tests.test_propose_classify import Result, marked, rule, shown, split_rule, trade
from tests.test_propose_correlate import OPENED, Ledger

A = "Assets:Checking"
B = "Assets:Savings"
M = "Assets:Pound"
DEPOSIT = "Assets:Deposit"  # the user's own, with no statements
FOOD = "Expenses:Food"
FUN = "Expenses:Fun"
NEW = "Expenses:New"
INCOME = "Income:Interest"

DAY = datetime.date(2026, 1, 6)

# Which refusal it was: fixed texts of `decide`.
LOST = "the row's recorded match is no longer in the ledger"
GONE = "the ledger no longer holds the matched entry as the review showed it"
CHANGED = "the matched entry has changed since the review"
CLAIMED = "another row already claims the matched entry"
NOT_OFFERED = "`m` is not offered on this line"
CANNOT_MATCH = "this candidate cannot be the match"
IDENTICAL = "identical entries share this line"
TWO_M = "two `m` on one entry in one account and currency"
UNSHOWN = "a create over a match the review did not show as proposed"
REGULAR = "an entry the review showed as only offered is now a regular match"
NO_FIT = "the matched entry no longer fits the line"
TO_CONFIRM = "the entry in the ledger has to be confirmed first"
NOT_CONFIRMED = "`a` does not confirm the entry this row is matched to; see the comment above"
EXCLUDED = "the FX-leg gate excludes the row"
NOT_OPEN = "the account is not open on the row's date"
# What it says of a row it does not refuse and does not approve either.
KEPT = "not approved, its edit is kept"
QUEUED = "queued, its source or clearing account cannot book it"
LEFT = "left as it was, the FX-leg gate's result is not the one the review showed"

# A result of the FX-leg gate.
FX = "FX leg"
TWO = "two currencies"
UNKNOWN = "destination currency unknown"

HELD = (
    "#   an entry already in the ledger may be this line, so a is refused, whatever the account"
)
# What `a` does beside an entry that may be the line, and how to confirm the entry.
BOOKED_BESIDE = (
    "#   an entry already in the ledger may be this line, and creating the row books it again: "
)
SEARCH_AGAIN = (
    f"{BOOKED_BESIDE}run `autobook propose`, which searches the ledger for this line again,"
    " and review again"
)
CONFIGURE = (
    f"{BOOKED_BESIDE}to confirm the entry, configure the source account again, run"
    " `autobook propose` and review again"
)
SKIP_IT = f"{BOOKED_BESIDE}if it is, mark the row s, or leave it at ?"
OTHER_SIDE = (
    "#   an entry already in the ledger may be the other side of this line, and creating the"
    " row books it again: if it is, mark the row s, or leave it at ?"
)
# Of a match that `a` does not confirm: one section 7 only offers, or one that nothing
# confirms as things stand (`Books.not_now`). Then how to confirm the entry, and what `a`
# does.
OFFERED = "#   an entry already in the ledger may be this line: "
NO_COPY = "remove its copy from the ledger and review again"
FREE_IT = "run `autobook propose` and review again, since another row already claims it"
EITHER = (
    "first: with an asset or liability account it then at most queues this row, with any other"
    " it books the line again"
)
LOST_COMMENT = (
    "#   the entry this row was matched to is not in the ledger any more: run"
    " `autobook propose` and review again before you approve the row"
)
IN_LEDGER = "#   already in the ledger: typing an account and marking it a would book it twice"


class Books(Ledger):
    """:class:`Ledger` with M configured, and what a test of candidate lines does."""

    def __init__(self, root: Path, capsys: pytest.CaptureFixture[str]) -> None:
        self.opens: dict[str, str | None] = {}  # None: the ledger has no such account
        super().__init__(root, capsys)
        self.configure(A, B, M, currencies={M: ("EUR", "GBP")})
        default = root / "xdg-config" / "autobook" / "config.toml"
        default.parent.mkdir(parents=True, exist_ok=True)
        default.symlink_to(self.config)  # its paths stay those of the file it names

    # -- the ledger --

    def write_ledger(self, *booked: tuple[str, str, str]) -> None:
        assert not booked
        opened = OPENED
        for account, currencies in self.opens.items():
            line = "" if currencies is None else rf"\1 {currencies}"
            opened, found = re.subn(rf"(?m)^(2020-01-01 open {account})\b.*$", line, opened)
            assert found == 1
        self.ledger.write_text(opened + "".join(self.entries), encoding="utf-8")

    def reopen(self, account: str, currencies: str) -> None:
        """The account's ``open`` names these currencies, or none."""
        self.opens[account] = currencies
        self.write_ledger()

    def write(self, narration: str, *postings: str, autobook_id: str | None = None) -> int:
        """Append an entry of 6 January with these posting lines; its number."""
        self.entries.append(_entry(narration, postings, autobook_id))
        self.write_ledger()
        return len(self.entries) - 1

    def paid(self, narration: str, source: str = A, autobook_id: str | None = None) -> int:
        """An entry of 10.00 EUR from ``source`` to Expenses:Food."""
        postings = (f"{source}  -10.00 EUR", f"{FOOD}  10.00 EUR")
        return self.write(narration, *postings, autobook_id=autobook_id)

    def edit(self, number: int, narration: str, *postings: str, **meta: str) -> None:
        self.entries[number] = _entry(narration, postings, meta.get("autobook_id"))
        self.write_ledger()

    def delete(self, number: int) -> None:
        self.entries[number] = ""
        self.write_ledger()

    def delete_last(self) -> None:
        self.entries.pop()
        self.write_ledger()

    def copy(self, number: int) -> None:
        self.entries.append(self.entries[number])
        self.write_ledger()

    def write_far_copy(self, source: str = A) -> None:
        """An entry with the ID of :func:`_autobook_id` ``A``, two months after the others."""
        postings = (f"{source}  -3.00 EUR", f"{FOOD}  3.00 EUR")
        self.entries.append(_entry("far away", postings, _autobook_id("A"), "2026-03-06"))
        self.write_ledger()

    def content_hash_of_all(self, narration: str) -> str:
        """The one content hash of the entries with this ``narration``."""
        reader = importlib.import_module("autobook.book.reader")
        identity = importlib.import_module("autobook.book.identity")
        entries, errors, _ = reader.load(self.ledger)
        assert not errors
        (found,) = {
            identity.content_hash(e)
            for e in entries
            if getattr(e, "narration", None) == narration
        }
        return str(found)

    # -- statements --

    def propose_again(self) -> None:
        """Another ``autobook propose``: the first file handed over once more adds no row."""
        self.proposed(str(self.root / "statement-1.ofx"))

    def spent(self, *memos: str, source: str = A) -> None:
        """Propose a line of -10.00 EUR of 5 January for each of ``memos``."""
        lines = [(memo, -1000, 5) for memo in memos]
        self.proposed(self.lines(source, *lines, currency="EUR"))

    # -- the review loop --

    def review(self) -> str:
        result = self.run("review-file")
        assert result.code == 0, result.err
        return result.out

    def checked(self, text: str) -> Result:
        """``decide --check``, which writes nothing."""
        saved = self.root / "checked.txt"
        saved.write_text(text, encoding="utf-8")
        saved.chmod(0o600)
        before = self.snapshot()
        result = self.run(
            "decide", "--check", "--config", str(self.config), "--from", str(saved)
        )
        assert self.snapshot() == before
        return result

    def accepted(self, text: str) -> str:
        """``decide`` takes ``text`` and writes nothing to the ledger; what it says."""
        checked = self.checked(text)
        ledger = self.ledger.read_bytes()
        result = self.decide(text)
        assert result.code == 0, result.err
        assert self.ledger.read_bytes() == ledger
        assert (checked.code, checked.err) == (0, result.err)
        return result.err

    def refused(self, text: str, why: str, code: int = 5) -> None:
        """``decide`` refuses ``text`` for ``why``, and leaves every table and the ledger as
        they were."""
        checked = self.checked(text)
        before = self.snapshot(), self.ledger.read_bytes()
        result = self.decide(text)
        assert result.code == code, result.err
        assert why in result.err, result.err
        assert (checked.code, checked.err) == (code, result.err)
        assert (self.snapshot(), self.ledger.read_bytes()) == before

    # -- the file --

    def row_id(self, text: str, memo: str) -> str:
        proposal = self.proposal(memo)
        (found,) = [row_id for row_id in shown(text) if proposal.endswith(row_id)]
        return found

    def under(self, text: str, memo: str) -> dict[str, list[str]]:
        """The candidate lines under the row of ``memo``: by line ID, the other columns."""
        row_id = self.row_id(text, memo)
        cells = [line.split() for line in text.splitlines() if line.startswith(f"{row_id}.")]
        return {c[0]: c[1:] for c in cells if c[0].count(".") == 1}

    def line(self, text: str, memo: str, narration: str) -> str:
        """The ID of the candidate line with ``narration`` under the row of ``memo``."""
        (found,) = [
            line_id
            for line_id, cells in self.under(text, memo).items()
            if " ".join(cells).endswith(f" {narration}")
        ]
        return found

    def choose(self, text: str, memo: str, narration: str) -> str:
        """``text`` with ``m`` on that candidate line."""
        return _mark(text, self.line(text, memo, narration), "m")

    def mark(self, text: str, memo: str, status: str, account: str | None = None) -> str:
        return marked(text, self.row(memo), status, account)

    def write_split(self, text: str, memo: str, *parts: tuple[str, str]) -> str:
        """``text`` with ``a`` on the row, a line of -10.00 EUR of A, and under it a split of
        the user's own: ``parts``, each an amount and its account."""
        row_id, lines = self.row_id(text, memo), self.mark(text, memo, "a", "(split)")
        postings = [("-10,00", A), *parts]
        split = "".join(
            f"{row_id}.{n} > {amount} EUR {account}\n"
            for n, (amount, account) in enumerate(postings)
        )
        return re.sub(rf"(?m)^{row_id} .*\n", lambda row: row[0] + split, lines)

    def type_part(self, text: str, memo: str, number: int, account: str) -> str:
        """``text`` with the account of one posting line of the row's split typed over."""
        line = rf"(?m)^({self.row_id(text, memo)}\.{number} .* )\S+$"
        typed, found = re.subn(line, rf"\g<1>{account}", text)
        assert found == 1
        return typed

    def named(self, text: str, memo: str, *narrations: str) -> str:
        """The candidate lines with these narrations as a comment names them, in the order
        the file shows them."""
        return " or ".join(sorted(self.line(text, memo, each) for each in narrations))

    def m_on(self, text: str, memo: str, *narrations: str) -> str:
        """What a comment says of the lines on which `decide` takes an `m`."""
        return f"m on {self.named(text, memo, *narrations)} confirms it"

    def to_confirm(self, text: str, memo: str, *narrations: str) -> str:
        """What a comment says of the lines on which it would, but for a copy."""
        return f"to confirm the entry of {self.named(text, memo, *narrations)}, {NO_COPY}"

    def not_now(self, text: str, memo: str, *narrations: str) -> str:
        """How the comment of a match that nothing confirms as things stand begins."""
        named = self.named(text, memo, *narrations)
        return f"#   the entry this row was matched to ({named}) cannot be confirmed now: "

    def a_confirms(self, text: str, memo: str, narration: str) -> str:
        """The comment of a matched row with several `m` lines: which one `a` confirms."""
        named = self.named(text, memo, narration)
        return f"#   a confirms {named}, the entry this row was matched to"

    def comments(self, text: str, memo: str) -> list[str]:
        """The comment lines directly above the row's line."""
        row_id = self.row_id(text, memo)
        found: list[str] = []
        for line in text.splitlines():
            if line.split(" ", 1)[0] == row_id:
                return found
            found = [*found, line] if line.startswith("#   ") else []
        raise AssertionError("the row is not in the review file")

    # -- staging --

    def baseline(self, text: str, memo: str) -> dict[str, Any]:
        """What the review ``text`` records of the row."""
        (review,) = self.sql(
            "SELECT baselines FROM reviews WHERE review_id = ?", text.split()[2]
        )
        found: dict[str, Any] = json.loads(review["baselines"])[self.proposal(memo)]
        return found

    def gate_result(self, text: str, memo: str) -> list[tuple[str, str, str]]:
        """What the review ``text`` records as the FX-leg gate's result on the row: each
        leg's account, currency and result."""
        (review,) = self.sql(
            "SELECT gate_results FROM reviews WHERE review_id = ?", text.split()[2]
        )
        legs = json.loads(review["gate_results"])[self.proposal(memo)]
        return [(":".join(leg["account"]), leg["currency"], leg["result"]) for leg in legs]

    def approvals(self, memo: str) -> dict[str, Any]:
        """The approvals of the row that are not null, by review ID."""
        proposal = self.proposal(memo)
        found = {}
        for review in self.sql("SELECT review_id, baselines FROM reviews"):
            record = json.loads(review["baselines"] or "{}").get(proposal, {})
            if record.get("approved") is not None:
                found[review["review_id"]] = record["approved"]
        return found

    def state(self, memo: str) -> tuple[Any, ...]:
        row = self.row(memo)
        return (
            row["status"],
            row["matched_entry"],
            row["match_source"],
            row["approved_account"],
        )


def _entry(
    narration: str, postings: Sequence[str], autobook_id: str | None, day: str = "2026-01-06"
) -> str:
    meta = "" if autobook_id is None else f'  autobook-id: "{autobook_id}"\n'
    lines = "".join(f"  {posting}\n" for posting in postings)
    return f'{day} * "{narration}"\n{meta}{lines}'


def _mark(text: str, line_id: str, status: str) -> str:
    found, count = re.subn(
        rf"^({re.escape(line_id)} +)\S", rf"\g<1>{status}", text, flags=re.MULTILINE
    )
    assert count == 1
    return found


def _without_rows(text: str) -> str:
    """The review file with every row left out."""
    return "".join(f"{line}\n" for line in text.splitlines() if line.startswith("#"))


def _match(identity: str, fingerprint: str | None = None) -> dict[str, Any]:
    return {
        "decision": "match",
        "match": {"identity": identity, "fingerprint": fingerprint or identity},
    }


CREATE: dict[str, Any] = {"decision": "create", "match": None}


def _shown(record: dict[str, Any], screen: str) -> dict[str, list[str]]:
    """The identities a screen of ``shown`` holds, by account."""
    return {
        ":".join(searched["account"]): sorted(e["identity"] for e in searched["entries"])
        for searched in record["shown"][screen]
    }


def _autobook_id(last: str) -> str:
    return "AB-" + "0" * 25 + last


# A plugin that takes the narration of every transaction away, which no ledger text can.
UNNAMED = """
__plugins__ = ("unnamed",)


def unnamed(entries, _options):
    return [e._replace(narration=None) if hasattr(e, "narration") else e for e in entries], []
"""

# A plugin that writes to standard output, past `sys.stdout` too.
NOISY = """
import os

__plugins__ = ("noisy",)


def noisy(entries, _options):
    os.write(1, b"GEHEIM written\\n")
    print("GEHEIM printed")
    return entries, []
"""

# Added to an entry, these move a second currency and leave its EUR postings as they are.
POUNDS = (f"{FUN}  1.00 GBP", f"{NEW}  -1.00 GBP")


@pytest.fixture
def world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Books:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return Books(tmp_path, capsys)


@pytest.fixture(autouse=True)
def descriptor_1_restored() -> Iterator[None]:
    """The command leaves descriptor 1 on standard error; put it back after each test."""
    saved = os.dup(1)
    try:
        yield
    finally:
        os.dup2(saved, 1)
        os.close(saved)


# --- 1. the match `propose` found --------------------------------------------------------


def test_the_matched_entry_stands_under_its_row_and_a_confirms_it(world: Books) -> None:
    world.paid("by hand")
    world.spent("SHOP ONE")
    entry = world.content_hash("by hand")

    text = world.review()

    assert shown(text)[world.row_id(text, "SHOP ONE")] == ("?", "(none)")
    line_id = f"{world.row_id(text, 'SHOP ONE')}.m{entry[:12]}"
    assert world.under(text, "SHOP ONE") == {
        line_id: ["-", "2026-01-06", "-10,00", "EUR", FOOD, "by", "hand"]
    }
    assert not any("may be this line" in c for c in world.comments(text, "SHOP ONE"))

    before = world.snapshot()
    world.accepted(text)
    assert world.snapshot() == before  # saved as written, nothing changes

    world.accepted(world.mark(text, "SHOP ONE", "a"))

    assert world.state("SHOP ONE") == ("approved", entry, "search", None)
    assert world.approvals("SHOP ONE") == {text.split()[2]: _match(entry)}


def test_each_of_several_matches_is_looked_up_by_its_own_identity(world: Books) -> None:
    """Two rows matched by the content of their entries and two by their IDs, in one file."""
    ids = {"three": _autobook_id("A"), "four": _autobook_id("B")}
    names = ("one", "two", *ids)
    for euros, name in enumerate(names, 6):
        postings = (f"{A}  -{euros}.00 EUR", f"{FOOD}  {euros}.00 EUR")
        world.write(name, *postings, autobook_id=ids.get(name))
    memos = {name: f"SHOP {name.upper()}" for name in names}
    lines = [(memos[name], -100 * euros, 5) for euros, name in enumerate(names, 6)]
    world.proposed(world.lines(A, *lines))
    entries = {name: ids.get(name) or world.content_hash(name) for name in names}

    # The others are there whichever is deleted, and none of them stands for it.
    for number, name in [(1, "two"), (2, "three")]:
        kept = world.entries[number]
        world.delete(number)
        text = world.review()
        for each in names:
            lost = [LOST_COMMENT] if each == name else []
            assert world.comments(text, memos[each]) == lost
        world.refused(world.mark(text, memos[name], "a", FUN), LOST)
        world.entries[number] = kept
        world.write_ledger()

    text = world.review()
    for memo in memos.values():
        text = world.mark(text, memo, "a")
    world.accepted(text)

    for name, entry in entries.items():
        assert world.state(memos[name]) == ("approved", entry, "search", None)


def _copied(world: Books, copy: str) -> None:
    """SHOP ONE matched to an entry, of which the ledger then gains a ``copy``."""
    number = world.paid("by hand", autobook_id=None if copy == "by hand" else _autobook_id("A"))
    world.spent("SHOP ONE")
    match copy:
        case "by hand" | "identical":
            world.copy(number)
        case "identical, without the ID":
            world.paid("by hand")
        case "edited":
            world.paid("edited", autobook_id=_autobook_id("A"))
        case "at another amount":
            postings = (f"{A}  -8.00 EUR", f"{FOOD}  8.00 EUR")
            world.write("another", *postings, autobook_id=_autobook_id("A"))
        case "on another day":
            world.write_far_copy()


@pytest.mark.parametrize(
    ("copy", "why"),
    [
        ("by hand", NOT_CONFIRMED),
        ("identical", NOT_CONFIRMED),
        ("identical, without the ID", NOT_CONFIRMED),
        ("edited", NOT_CONFIRMED),
        ("at another amount", GONE),  # on a line of kind `e`
        ("on another day", GONE),  # on no line of the row
    ],
)
def test_a_match_with_a_copy_is_said_not_to_be_confirmed_by_a(
    world: Books, copy: str, why: str
) -> None:
    """Nothing else on the row tells: it shows its entry and no account, like one that `a`
    confirms. A user who is only asked for an account would book the entry again."""
    _copied(world, copy)
    entry = world.row("SHOP ONE")["matched_entry"]

    text = world.review()

    assert shown(text)[world.row_id(text, "SHOP ONE")] == ("?", "(none)")
    holding = ["by hand", "edited"] if copy == "edited" else ["by hand"]
    not_now = world.not_now(text, "SHOP ONE", *holding)
    assert world.comments(text, "SHOP ONE") == [
        f"{not_now}{NO_COPY}; a needs an account {EITHER}"
    ]
    world.refused(world.mark(text, "SHOP ONE", "a"), why)
    booked = world.checked(world.mark(text, "SHOP ONE", "a", FUN))
    assert (booked.code, booked.err) == (0, "")
    queued = world.checked(world.mark(text, "SHOP ONE", "a", B))
    assert queued.code == 0
    assert KEPT in queued.err

    # As the comment says.
    world.delete_last()
    text = world.review()
    assert world.comments(text, "SHOP ONE") == []
    world.accepted(world.mark(text, "SHOP ONE", "a"))
    assert world.state("SHOP ONE") == ("approved", entry, "search", None)


def test_a_on_a_row_without_a_match_or_an_account_asks_for_an_account(world: Books) -> None:
    world.spent("SHOP ONE")
    text = world.review()
    assert shown(text)[world.row_id(text, "SHOP ONE")] == ("?", "(none)")

    world.refused(world.mark(text, "SHOP ONE", "a"), "a row marked `a` needs an account")


@pytest.mark.parametrize("offered", [False, True], ids=["ordinary", "offered"])
def test_a_match_another_row_claims_is_said_not_to_be_confirmable(
    world: Books, offered: bool
) -> None:
    """The user moves the ID of the entry SHOP TWO is matched to, which goes, to the one that
    SHOP ONE claims by its hash. Neither `a` nor `m` takes it, whether or not section 7 only
    offers it."""
    postings = (f"{A}  -10.00 EUR", f"{FOOD}  10.00 EUR", *(POUNDS if offered else ()))
    theirs = world.write("theirs", *postings)
    world.spent("SHOP ONE")
    text = world.review()
    confirmed = world.mark(text, "SHOP ONE", "a")
    world.accepted(world.choose(text, "SHOP ONE", "theirs") if offered else confirmed)
    gone = world.paid("gone", autobook_id=_autobook_id("A"))
    world.proposed(world.lines(A, ("SHOP TWO", -1000, 6)))
    world.assert_matched("SHOP TWO", _autobook_id("A"))
    world.delete(gone)
    world.edit(theirs, "theirs", *postings, autobook_id=_autobook_id("A"))

    text = world.review()

    assert len(world.under(text, "SHOP TWO")) == 1
    not_now = world.not_now(text, "SHOP TWO", "theirs")
    assert world.comments(text, "SHOP TWO") == [
        f"{not_now}{FREE_IT}; a needs an account {EITHER}"
    ]
    chosen = world.choose(text, "SHOP TWO", "theirs")
    world.refused(chosen if offered else world.mark(text, "SHOP TWO", "a"), CLAIMED)

    # With a copy besides, it takes both.
    world.write_far_copy()
    text = world.review()
    not_now = world.not_now(text, "SHOP TWO", "theirs")
    both = f"{not_now}remove its copy from the ledger, {FREE_IT}; a needs an account {EITHER}"
    assert world.comments(text, "SHOP TWO") == [both]
    world.delete_last()

    # As the comment says: the row is given up, and nothing asks for the entry any more.
    world.propose_again()
    world.assert_queued("SHOP TWO", "no-match")
    assert world.comments(world.review(), "SHOP TWO") == ["#   queued: no-match"]


def test_a_claim_on_the_copy_of_a_matched_entry_is_no_claim_on_the_entry(world: Books) -> None:
    """Two lines, each matched to its own entry, until the user gives the second one the
    date and the text of the first."""
    postings = (f"{A}  -10.00 EUR", f"{FOOD}  10.00 EUR")
    world.paid("one")
    world.entries.append(_entry("two", postings, _autobook_id("A"), "2026-01-12"))
    world.write_ledger()
    world.proposed(world.lines(A, ("SHOP ONE", -1000, 5), ("SHOP TWO", -1000, 12)))
    assert world.state("SHOP TWO")[1:3] == (_autobook_id("A"), "search")
    world.edit(1, "one", *postings, autobook_id=_autobook_id("A"))

    text = world.review()

    (comment,) = world.comments(text, "SHOP ONE")
    assert comment.startswith(world.not_now(text, "SHOP ONE", "one") + NO_COPY)
    world.refused(world.mark(text, "SHOP ONE", "a"), NOT_CONFIRMED)
    world.delete(1)
    world.accepted(world.mark(world.review(), "SHOP ONE", "a"))
    assert world.state("SHOP ONE")[:3] == ("approved", world.content_hash("one"), "search")


def test_a_claim_on_one_of_two_entries_with_the_matched_id_is_told(world: Books) -> None:
    """The user gives the ID of SHOP TWO's entry to the one that SHOP ONE claims by its
    hash. Whichever of the two goes, the way out the comment names leads on."""
    theirs = world.paid("theirs")
    world.spent("SHOP ONE")
    world.accepted(world.mark(world.review(), "SHOP ONE", "a"))
    world.paid("by hand", autobook_id=_autobook_id("A"))
    world.proposed(world.lines(A, ("SHOP TWO", -1000, 6)))
    world.assert_matched("SHOP TWO", _autobook_id("A"))
    postings = (f"{A}  -10.00 EUR", f"{FOOD}  10.00 EUR")
    world.edit(theirs, "theirs", *postings, autobook_id=_autobook_id("A"))

    text = world.review()

    not_now = world.not_now(text, "SHOP TWO", "by hand", "theirs")
    assert world.comments(text, "SHOP TWO") == [
        f"{not_now}remove its copy from the ledger, {FREE_IT}; a needs an account {EITHER}"
    ]
    world.refused(world.mark(text, "SHOP TWO", "a"), NOT_CONFIRMED)
    world.delete_last()  # the one left is SHOP ONE's
    world.propose_again()
    world.assert_queued("SHOP TWO", "no-match")


def test_an_entry_booked_after_propose_is_said_to_be_booked_again_by_a(world: Books) -> None:
    """Staging holds no match, so the row shows its proposal, and `a` creates."""
    world.spent("GROCER ONE")
    world.assert_create("GROCER ONE", FOOD)
    assert not any("already in the ledger" in line for line in world.review().splitlines())
    world.paid("by hand")

    text = world.review()

    assert shown(text)[world.row_id(text, "GROCER ONE")] == ("?", FOOD)
    assert len(world.under(text, "GROCER ONE")) == 1
    assert world.comments(text, "GROCER ONE") == ["#   rule grocer", SEARCH_AGAIN]
    # Nor would the removal of a copy do on a row that takes no `m`.
    world.copy(0)
    assert world.comments(world.review(), "GROCER ONE") == ["#   rule grocer", SEARCH_AGAIN]
    world.delete_last()

    # As the comment says: `propose` matches the entry, and `a` then confirms it.
    world.propose_again()
    later = world.review()
    assert world.comments(later, "GROCER ONE") == []
    world.accepted(world.mark(later, "GROCER ONE", "a"))
    assert world.state("GROCER ONE")[:3] == (
        "approved",
        world.content_hash("by hand"),
        "search",
    )


def test_a_row_is_told_of_an_entry_only_where_nothing_else_tells_of_it(world: Books) -> None:
    world.paid("by hand")
    world.spent("GROCER ONE", "GROCER TWO")
    text = world.review()
    # One line is matched. The entry is that line's, so the other is a second payment.
    for memo in ("GROCER ONE", "GROCER TWO"):
        assert len(world.under(text, memo)) == 1
        assert not any("already in the ledger" in c for c in world.comments(text, memo))

    world.paid("second")
    world.paid("third")
    world.propose_again()
    text = world.review()
    queued = [m for m in ("GROCER ONE", "GROCER TWO") if world.row(m)["queue_reason"]]
    assert queued
    for memo in queued:
        world.assert_queued(memo, "ambiguous match")
        assert not any("already in the ledger" in c for c in world.comments(text, memo))


@pytest.mark.parametrize(
    ("beside", "reason"),
    [((), "the entry moves more than one currency"), (("ordinary",), "ambiguous match")],
    ids=["alone", "beside another"],
)
def test_m_is_offered_for_a_conversion_that_the_reason_tells_of(
    world: Books, beside: tuple[str, ...], reason: str
) -> None:
    """What the reason does not say is which line takes ``m``: the conversion's, which
    section 7 offers, and not that of the other entry."""
    world.write("swap", f"{A}  -10.00 EUR @@ 9.00 GBP", f"{FUN}  9.00 GBP")
    for narration in beside:
        world.paid(narration)
    world.spent("GROCER ONE")
    world.assert_queued("GROCER ONE", reason)

    text = world.review()

    offered = OFFERED + world.m_on(text, "GROCER ONE", "swap")
    told = ["#   rule grocer", f"#   queued: {reason}", offered]
    assert world.comments(text, "GROCER ONE") == told
    for narration in beside:
        world.refused(world.choose(text, "GROCER ONE", narration), NOT_OFFERED)
    world.accepted(world.choose(text, "GROCER ONE", "swap"))
    entry = world.content_hash("swap")
    assert world.state("GROCER ONE") == ("approved", entry, "chosen", None)


def test_of_two_conversions_the_reason_tells_of_only_one_may_take_m(world: Books) -> None:
    """The ledger then holds a copy of the first, so nothing confirms it (G2)."""
    swap = (f"{A}  -10.00 EUR @@ 9.00 GBP", f"{FUN}  9.00 GBP")
    world.write("first", *swap, autobook_id=_autobook_id("A"))
    world.write("second", *swap, autobook_id=_autobook_id("B"))
    world.spent("GROCER ONE")
    world.assert_queued("GROCER ONE", "ambiguous match")
    text = world.review()
    either = OFFERED + world.m_on(text, "GROCER ONE", "first", "second")
    assert world.comments(text, "GROCER ONE")[-1] == either
    world.write_far_copy()

    text = world.review()

    offered = OFFERED + world.m_on(text, "GROCER ONE", "second")
    assert world.comments(text, "GROCER ONE")[-1] == offered
    world.refused(world.choose(text, "GROCER ONE", "first"), GONE)
    world.accepted(world.choose(text, "GROCER ONE", "second"))


def test_a_trade_line_is_not_sent_to_propose_which_matches_none(world: Books) -> None:
    world.rules(trade("broker", A))
    world.paid("by hand")
    world.spent("SECURITIES ONE")
    world.assert_queued("SECURITIES ONE", "no-clearing-account: broker")

    text = world.review()

    assert world.comments(text, "SECURITIES ONE")[-1] == SKIP_IT
    world.refused(world.choose(text, "SECURITIES ONE", "by hand"), NOT_OFFERED)
    world.accepted(world.mark(text, "SECURITIES ONE", "s"))
    assert world.state("SECURITIES ONE")[0] == "skipped"


def test_a_row_of_an_account_not_configured_is_told_to_configure_it(world: Books) -> None:
    several: dict[str, tuple[str, ...]] = {M: ("EUR", "GBP")}
    world.spent("GROCER ONE")
    world.configure(B, M, currencies=several)
    world.proposed(world.lines(B, ("PAY ONE", 77, 5)))
    world.assert_queued("GROCER ONE", "the source account is not configured")
    world.paid("by hand")

    assert world.comments(world.review(), "GROCER ONE")[-1] == CONFIGURE

    # As the comment says.
    world.configure(A, B, M, currencies=several)
    world.propose_again()
    world.accepted(world.mark(world.review(), "GROCER ONE", "a"))
    entry = world.content_hash("by hand")
    assert world.state("GROCER ONE") == ("approved", entry, "search", None)


# --- 2. an ambiguous line ----------------------------------------------------------------


def _ambiguous(world: Books) -> str:
    world.paid("first")
    world.paid("second")
    world.spent("GROCER ONE")
    world.assert_queued("GROCER ONE", "ambiguous match")
    return world.review()


@pytest.mark.parametrize("narration", ["first", "second"])
def test_an_ambiguous_line_takes_no_m(world: Books, narration: str) -> None:
    text = _ambiguous(world)

    kinds = [line_id.partition(".")[2][0] for line_id in world.under(text, "GROCER ONE")]
    assert kinds == ["m", "m"]
    assert world.baseline(text, "GROCER ONE")["offer"] == "no_chosen_match"
    world.refused(world.choose(text, "GROCER ONE", narration), NOT_OFFERED)


def test_a_creates_over_both_entries_of_an_ambiguous_line(world: Books) -> None:
    text = _ambiguous(world)
    entries = sorted(world.content_hash(n) for n in ("first", "second"))

    world.accepted(world.mark(text, "GROCER ONE", "a"))

    assert world.state("GROCER ONE") == ("approved", None, None, FOOD)
    assert world.approvals("GROCER ONE") == {text.split()[2]: CREATE}
    record = world.baseline(text, "GROCER ONE")
    assert _shown(record, "exact") == {A: entries}
    assert _shown(record, "transfer") == {A: []}


# --- 3. a line of a multi-currency source, and claims -------------------------------------


def test_m_chooses_a_candidate_of_a_multi_currency_line(world: Books) -> None:
    world.paid("first", M)
    world.paid("second", M)
    world.spent("SHOP ONE", source=M)
    first = world.content_hash("first")
    text = world.review()
    assert world.baseline(text, "SHOP ONE")["offer"] == "full"

    saved = world.choose(text, "SHOP ONE", "first")
    world.accepted(saved)

    assert world.state("SHOP ONE") == ("approved", first, "chosen", None)
    assert world.approvals("SHOP ONE") == {text.split()[2]: _match(first)}
    assert world.under(saved, "SHOP ONE")[world.line(text, "SHOP ONE", "second")][0] == "-"
    record = world.baseline(text, "SHOP ONE")
    assert _shown(record, "exact") == {
        M: sorted([first, world.content_hash("second")]),
    }
    assert _shown(record, "transfer") == {M: []}
    # `propose` matches no line of M, so each review says what `a` would do.
    both = world.m_on(text, "SHOP ONE", "first", "second")
    assert world.comments(text, "SHOP ONE")[-1] == BOOKED_BESIDE + both


def test_an_entry_another_line_claims_is_shown_and_cannot_be_chosen(world: Books) -> None:
    world.paid("first", M)
    world.paid("second", M)
    world.spent("SHOP ONE", "SHOP TWO", source=M)
    text = world.review()
    world.accepted(world.choose(text, "SHOP ONE", "first"))

    later = world.review()

    assert len(world.under(later, "SHOP TWO")) == 2
    only = world.m_on(later, "SHOP TWO", "second")
    assert world.comments(later, "SHOP TWO")[-1] == BOOKED_BESIDE + only
    world.refused(world.choose(later, "SHOP TWO", "first"), CLAIMED)
    world.accepted(world.choose(later, "SHOP TWO", "second"))
    assert world.row("SHOP TWO")["matched_entry"] == world.content_hash("second")


def test_a_source_keeps_the_currency_of_the_statements_it_has(world: Books) -> None:
    """M is configured with EUR alone since: its GBP lines are in staging all the same, so
    `m` stays, for `propose` matches no line of it."""
    world.paid("by hand", M)
    world.proposed(
        world.lines(M, ("SWAP IN", 900, 5), currency="GBP"),
        world.lines(M, ("SHOP ONE", -1000, 5), currency="EUR"),
    )
    world.configure(A, B, M, currencies={M: ("EUR",)})

    text = world.review()

    assert world.baseline(text, "SHOP ONE")["offer"] == "full"
    confirms = world.m_on(text, "SHOP ONE", "by hand")
    assert world.comments(text, "SHOP ONE")[-1] == BOOKED_BESIDE + confirms
    world.accepted(world.choose(text, "SHOP ONE", "by hand"))
    assert world.state("SHOP ONE")[:3] == ("approved", world.content_hash("by hand"), "chosen")


@pytest.mark.parametrize(("entries", "more"), [(5, ""), (7, " or …")])
def test_a_comment_names_the_first_of_many_lines(world: Books, entries: int, more: str) -> None:
    for number in range(entries):
        world.paid(f"entry {number}", M)
    world.spent("SHOP ONE", source=M)

    text = world.review()

    named = " or ".join(sorted(world.under(text, "SHOP ONE"))[:5])
    comment = f"{BOOKED_BESIDE}m on {named}{more} confirms it"
    assert world.comments(text, "SHOP ONE")[-1] == comment


def test_the_two_lines_of_a_conversion_each_take_its_entry(world: Books) -> None:
    """A claim is per account and currency: the EUR and the GBP side are two lines."""
    world.write("conversion", f"{M}  -10.00 EUR @@ 9.00 GBP", f"{M}  9.00 GBP")
    world.proposed(
        world.lines(M, ("SWAP OUT", -1000, 5), currency="EUR"),
        world.lines(M, ("SWAP IN", 900, 5), currency="GBP"),
    )
    text = world.review()
    both = world.choose(text, "SWAP OUT", "conversion")

    world.accepted(world.choose(both, "SWAP IN", "conversion"))

    entry = world.content_hash("conversion")
    for memo in ("SWAP OUT", "SWAP IN"):
        assert world.state(memo) == ("approved", entry, "chosen", None)


def test_m_is_not_promised_for_an_entry_with_a_copy_elsewhere(world: Books) -> None:
    """The copy has no line under the row, and `decide` counts it (G2)."""
    world.paid("by hand", M, _autobook_id("A"))
    world.write_far_copy(M)
    world.spent("SHOP ONE", source=M)

    text = world.review()

    assert len(world.under(text, "SHOP ONE")) == 1
    remove = world.to_confirm(text, "SHOP ONE", "by hand")
    assert world.comments(text, "SHOP ONE")[-1] == BOOKED_BESIDE + remove
    world.refused(world.choose(text, "SHOP ONE", "by hand"), GONE)

    world.paid("second", M)
    text = world.review()
    only = world.m_on(text, "SHOP ONE", "second")
    assert world.comments(text, "SHOP ONE")[-1] == BOOKED_BESIDE + only
    world.accepted(world.choose(text, "SHOP ONE", "second"))

    # As the first comment says.
    world.delete(1)
    world.accepted(world.choose(text, "SHOP ONE", "by hand"))
    assert world.state("SHOP ONE")[:3] == ("approved", _autobook_id("A"), "chosen")


@pytest.mark.parametrize("claimed", [None, "A"], ids=["by its content", "by its ID"])
def test_m_is_not_promised_for_an_entry_another_row_claims(
    world: Books, claimed: str | None
) -> None:
    """The first line has the first entry, the second line the second. The third line may
    have a copy of the first. But no `m` tells the two apart, and without the copy the one
    left is the first line's, so neither `m` nor its removal is a way out."""
    world.paid("first", M, autobook_id=_autobook_id(claimed) if claimed else None)
    world.paid("second", M)
    world.spent("SHOP ONE", "SHOP TWO", "SHOP THREE", source=M)
    text = world.review()
    both = world.choose(text, "SHOP ONE", "first")
    world.accepted(world.choose(both, "SHOP TWO", "second"))
    world.paid("first", M)

    text = world.review()

    assert world.comments(text, "SHOP THREE")[-1] == SKIP_IT
    world.refused(world.choose(text, "SHOP THREE", "first"), IDENTICAL)
    world.refused(world.choose(text, "SHOP THREE", "second"), CLAIMED)
    world.delete_last()
    text = world.review()
    world.refused(world.choose(text, "SHOP THREE", "first"), CLAIMED)

    # An entry that no row claims, with a copy of its own, is the one named.
    world.paid("first", M)
    world.copy(world.paid("third", M))
    text = world.review()
    remove = world.to_confirm(text, "SHOP THREE", "third")
    assert world.comments(text, "SHOP THREE")[-1] == BOOKED_BESIDE + remove
    world.delete_last()
    text = world.review()
    only = world.m_on(text, "SHOP THREE", "third")
    assert world.comments(text, "SHOP THREE")[-1] == BOOKED_BESIDE + only
    world.accepted(world.choose(text, "SHOP THREE", "third"))


def test_a_create_is_bound_to_the_entry_another_row_claims(world: Books) -> None:
    world.paid("by hand")
    world.spent("GROCER ONE", "GROCER TWO")
    entry = world.content_hash("by hand")
    rows = sorted(
        ("GROCER ONE", "GROCER TWO"), key=lambda m: world.row(m)["matched_entry"] or ""
    )
    other, claimant = rows
    assert world.row(claimant)["matched_entry"] == entry
    assert world.row(other)["matched_entry"] is None
    text = world.review()
    assert len(world.under(text, other)) == 1

    world.accepted(world.mark(text, other, "a"))

    assert world.state(other) == ("approved", None, None, FOOD)
    assert _shown(world.baseline(text, other), "exact") == {A: [entry]}


def test_an_entry_the_bookmark_accounts_for_is_not_shown(world: Books) -> None:
    world.paid("reconciled")
    world.bookmark(A, 6, ledger=-1000, bank=-1000)
    world.entries.append(f'2026-01-08 * "later"\n  {A}  -10.00 EUR\n  {FOOD}  10.00 EUR\n')
    world.write_ledger()
    world.proposed(world.lines(A, ("SHOP ONE", -1000, 7)))

    text = world.review()

    assert [cells[1] for cells in world.under(text, "SHOP ONE").values()] == ["2026-01-08"]


def test_a_matched_entry_the_bookmark_accounts_for_has_a_comment_and_no_line(
    world: Books,
) -> None:
    world.paid("by hand")
    world.spent("SHOP ONE")
    world.bookmark(A, 6, ledger=-1000, bank=-1000)

    text = world.review()

    assert world.under(text, "SHOP ONE") == {}
    assert world.comments(text, "SHOP ONE") == [IN_LEDGER]


@pytest.mark.parametrize("change", ["its amount", "its date"])
def test_a_match_whose_entry_no_longer_fits_has_a_comment(world: Books, change: str) -> None:
    """The entry keeps its ID, so the match is not lost (C235). At another amount the entry
    stands under the row as evidence, which does not say that it is the match."""
    number = world.paid("by hand", autobook_id=_autobook_id("A"))
    world.spent("SHOP ONE")
    if change == "its amount":
        postings = (f"{A}  -8.00 EUR", f"{FOOD}  8.00 EUR")
        world.edit(number, "by hand", *postings, autobook_id=_autobook_id("A"))
    else:
        world.delete(number)
        world.write_far_copy()

    text = world.review()

    kinds = [line_id.partition(".")[2][0] for line_id in world.under(text, "SHOP ONE")]
    assert kinds == (["e"] if change == "its amount" else [])
    assert world.comments(text, "SHOP ONE") == [IN_LEDGER]
    record = world.baseline(text, "SHOP ONE")
    assert (record["offer"], record["held_match"]) == ("no_chosen_match", None)
    world.refused(world.mark(text, "SHOP ONE", "a"), NOT_CONFIRMED)

    world.set("SHOP ONE", proposed_account=FOOD)
    proposed = world.review()
    assert shown(proposed)[world.row_id(proposed, "SHOP ONE")] == ("?", FOOD)
    assert world.baseline(proposed, "SHOP ONE") == record
    world.refused(world.mark(proposed, "SHOP ONE", "a"), UNSHOWN)


# --- 4. what holds a row back without being its match --------------------------------------


def _disagreeing(world: Books) -> str:
    """A line of B, 9.00, beside Autobook's entry of 10.00 from A."""
    world.write("booked", f"{A}  -10.00 EUR", f"{B}  10.00 EUR", autobook_id=_autobook_id("A"))
    world.proposed(world.lines(B, ("FROMCHECK ONE", 900, 5)))
    assert "transfer amounts disagree" in world.row("FROMCHECK ONE")["queue_reason"]
    return world.review()


def test_an_entry_of_another_amount_is_an_e_line_that_a_creates_over(world: Books) -> None:
    text = _disagreeing(world)

    ((line_id, cells),) = world.under(text, "FROMCHECK ONE").items()
    assert line_id.partition(".")[2].startswith("e")
    assert cells[:4] == ["-", "2026-01-06", "10,00", "EUR"]
    record = world.baseline(text, "FROMCHECK ONE")
    assert _shown(record, "transfer")[B] == [_autobook_id("A")]
    (own,) = [s for s in record["shown"]["transfer"] if s["account"] == B.split(":")]
    assert [entry["count"] for entry in own["entries"]] == [1]
    world.refused(_mark(text, line_id, "m"), CANNOT_MATCH)

    world.accepted(world.mark(text, "FROMCHECK ONE", "a"))

    assert world.state("FROMCHECK ONE") == ("approved", None, None, A)
    assert world.approvals("FROMCHECK ONE") == {text.split()[2]: CREATE}
    assert world.baseline(text, "FROMCHECK ONE") == {**record, "approved": CREATE}


@pytest.mark.parametrize("claimed", [False, True], ids=["free", "claimed by a line of B"])
def test_an_entry_found_only_in_the_destination_is_an_e_line(
    world: Books, claimed: bool
) -> None:
    world.write("arrived", f"{B}  10.00 EUR", f"{INCOME}  -10.00 EUR")
    entry = world.content_hash("arrived")
    files = [world.lines(A, ("TOSAVE ONE", -1000, 5))]
    if claimed:
        files.append(world.lines(B, ("PAY ONE", 1000, 5)))
    world.proposed(*files)
    if claimed:
        assert world.row("PAY ONE")["matched_entry"] == entry

    text = world.review()

    line_id = world.line(text, "TOSAVE ONE", "arrived")
    assert line_id.partition(".")[2] == f"e{entry[:12]}"
    lines = text.splitlines()
    (at,) = [n for n, line in enumerate(lines) if line.startswith(f"{line_id} ")]
    assert lines[at - 1] == f"#   only in {B}"
    record = world.baseline(text, "TOSAVE ONE")
    assert _shown(record, "exact") == {A: [], B: [entry]}
    world.refused(_mark(text, line_id, "m"), CANNOT_MATCH)

    world.accepted(world.mark(text, "TOSAVE ONE", "a"))

    assert world.state("TOSAVE ONE") == ("approved", None, None, B)
    assert world.approvals("TOSAVE ONE") == {text.split()[2]: CREATE}


@pytest.mark.parametrize("booked", ["before propose", "after propose"])
def test_an_entry_found_only_in_the_destination_is_warned_of(world: Books, booked: str) -> None:
    """`propose` queues no row for it, so nothing but the comment says what `a` does."""
    if booked == "before propose":
        world.write("arrived", f"{B}  10.00 EUR", f"{INCOME}  -10.00 EUR")
    world.proposed(world.lines(A, ("TOSAVE ONE", -1000, 5)))
    world.assert_create("TOSAVE ONE", B)
    if booked == "after propose":
        assert OTHER_SIDE not in world.comments(world.review(), "TOSAVE ONE")
        world.write("arrived", f"{B}  10.00 EUR", f"{INCOME}  -10.00 EUR")

    text = world.review()

    assert world.comments(text, "TOSAVE ONE") == ["#   rule to-savings", OTHER_SIDE]


def test_an_entry_booked_after_propose_may_be_the_line_of_a_transfer(world: Books) -> None:
    """It moves the row's own account, and its destination or not. One that moves both stands
    under the row once (R2)."""
    world.spent("TOSAVE ONE")
    world.assert_create("TOSAVE ONE", B)
    comments = ["#   rule to-savings", SEARCH_AGAIN]
    world.paid("spent")
    assert world.comments(world.review(), "TOSAVE ONE") == comments
    world.delete_last()
    world.write("moved", f"{A}  -10.00 EUR", f"{B}  10.00 EUR")

    text = world.review()

    ((line_id, _),) = world.under(text, "TOSAVE ONE").items()
    assert line_id.partition(".")[2].startswith("m")
    assert world.comments(text, "TOSAVE ONE") == comments
    entry = world.content_hash("moved")
    assert _shown(world.baseline(text, "TOSAVE ONE"), "exact") == {A: [entry], B: [entry]}


def test_a_transfer_booked_after_propose_at_another_amount_is_warned_of(world: Books) -> None:
    world.spent("GROCER ONE")
    world.assert_create("GROCER ONE", FOOD)
    postings = (f"{A}  -10.50 EUR", f"{B}  10.50 EUR")
    world.write("booked", *postings, autobook_id=_autobook_id("A"))

    text = world.review()

    ((line_id, _),) = world.under(text, "GROCER ONE").items()
    assert line_id.partition(".")[2].startswith("e")
    assert world.comments(text, "GROCER ONE") == ["#   rule grocer", OTHER_SIDE]


def test_an_entry_of_another_line_of_the_account_is_not_its_other_side(world: Books) -> None:
    """Autobook booked it for GROCER ONE, whatever its amount: it has nothing to do with the
    line beside it."""
    world.proposed(world.lines(A, ("GROCER ONE", -700, 5), ("GROCER TWO", -1000, 5)))
    postings = (f"{A}  -7.00 EUR", f"{FOOD}  7.00 EUR")
    world.write("booked", *postings, autobook_id=world.applied("GROCER ONE"))

    text = world.review()

    assert world.under(text, "GROCER TWO") == {}
    assert world.comments(text, "GROCER TWO") == ["#   rule grocer"]


@pytest.mark.parametrize("matched", ["first", "second"])
def test_a_matched_row_says_which_of_two_entries_a_confirms(world: Books, matched: str) -> None:
    """The other was booked after `propose`: its line looks like that of the match."""
    since = "second" if matched == "first" else "first"
    world.paid(matched)
    world.spent("SHOP ONE")
    world.paid(since)

    text = world.review()

    assert len(world.under(text, "SHOP ONE")) == 2
    assert world.comments(text, "SHOP ONE") == [world.a_confirms(text, "SHOP ONE", matched)]
    world.refused(world.choose(text, "SHOP ONE", since), NOT_OFFERED)
    world.accepted(world.mark(text, "SHOP ONE", "a"))
    assert world.state("SHOP ONE")[:3] == ("approved", world.content_hash(matched), "search")


def test_a_matched_row_is_not_warned_of_another_entry(world: Books) -> None:
    """There `a` confirms the match and books nothing."""
    world.paid("by hand")
    world.spent("SHOP ONE")
    postings = (f"{A}  -10.50 EUR", f"{B}  10.50 EUR")
    world.write("booked", *postings, autobook_id=_autobook_id("A"))

    text = world.review()

    assert len(world.under(text, "SHOP ONE")) == 2
    assert world.comments(text, "SHOP ONE") == []


def test_a_validated_claim_hides_an_entry_from_the_transfer_screen(world: Books) -> None:
    text = _disagreeing(world)
    (line,) = world.baseline(text, "FROMCHECK ONE")["lines"]
    (entry,) = line["entries"]
    world.proposed(world.lines(B, ("ARRIVED ONE", 1000, 6)))
    claimed = {"status": "applied", "applied_entry": entry["identity"]}
    world.set("ARRIVED ONE", matched_entry=entry["identity"], **claimed)
    # The claim alone does not hide it: nothing says that the entry is as it was applied.
    found = _shown(world.baseline(world.review(), "FROMCHECK ONE"), "transfer")
    assert found == {A: [entry["identity"]], B: [entry["identity"]]}

    world.set("ARRIVED ONE", applied_hash=entry["fingerprint"])

    # It is a claim in B, so it says nothing of the entry's other side.
    found = _shown(world.baseline(world.review(), "FROMCHECK ONE"), "transfer")
    assert found == {A: [entry["identity"]], B: []}


def _review_of_parts(world: Books, *parts: tuple[str, int]) -> str:
    """The review of PARTS ONE, a line of A for which a rule proposes these cents into each
    account and the rest of the 10.00 into Expenses:Food."""
    split = "".join(
        f'  {{ account = "{account}", type = "fixed", cents = {cents} }},\n'
        for account, cents in parts
    )
    world.rules(
        "\n[[rule]]\nid = \"parts\"\nmatch = { pattern = '^PARTS(?!\\w)' }\nsplits = [\n"
        f'{split}  {{ account = "{FOOD}", type = "remainder" }},\n]\n'
    )
    world.proposed(world.lines(A, ("PARTS ONE", -1000, 5)))
    assert world.row("PARTS ONE")["disposition"] == "create_split"
    return world.review()


def test_a_split_is_searched_for_what_it_moves_in_each_own_account(world: Books) -> None:
    """Two parts of 1.00 and 3.00 to B: one entry of 4.00 there may be both."""
    world.write("arrived", f"{B}  4.00 EUR", f"{INCOME}  -4.00 EUR")

    text = _review_of_parts(world, (B, 100), (B, 300))

    entry = world.content_hash("arrived")
    line_id = world.line(text, "PARTS ONE", "arrived")
    assert line_id.partition(".")[2] == f"e{entry[:12]}"
    assert world.under(text, "PARTS ONE")[line_id][2:4] == ["4,00", "EUR"]
    assert _shown(world.baseline(text, "PARTS ONE"), "exact") == {A: [], B: [entry]}


def test_a_split_is_not_searched_where_its_parts_add_up_to_nothing(world: Books) -> None:
    world.spent("SHOP ONE")
    parts = (("3,00", B), ("-3,00", B), ("10,00", DEPOSIT))
    assert KEPT in world.accepted(world.write_split(world.review(), "SHOP ONE", *parts))
    world.propose_again()

    text = world.review()

    record = world.baseline(text, "SHOP ONE")
    assert _shown(record, "exact") == _shown(record, "transfer") == {A: [], DEPOSIT: []}
    world.accepted(world.mark(text, "SHOP ONE", "a"))
    assert world.approvals("SHOP ONE") == {text.split()[2]: CREATE}


@pytest.mark.parametrize(
    ("parts", "amount", "accounts"),
    [
        (((B, 300), (DEPOSIT, 100)), "3,00", f"{B} and {DEPOSIT}"),
        (((DEPOSIT, 100), (B, 300)), "1,00", f"{DEPOSIT} and {B}"),
    ],
    ids=["savings first", "deposit first"],
)
def test_an_entry_that_two_destination_searches_find_names_both(
    world: Books, parts: tuple[tuple[str, int], ...], amount: str, accounts: str
) -> None:
    """R2 (C89): the account of the first posting that found it comes first, and the amount
    is what the entry moves there."""
    postings = (f"{B}  3.00 EUR", f"{DEPOSIT}  1.00 EUR", f"{INCOME}  -4.00 EUR")
    world.write("arrived", *postings)
    entry = world.content_hash("arrived")

    text = _review_of_parts(world, *parts)

    line_id = world.line(text, "PARTS ONE", "arrived")
    assert line_id.partition(".")[2] == f"e{entry[:12]}"
    assert world.under(text, "PARTS ONE")[line_id][2:5] == [amount, "EUR", "(split)"]
    lines = text.splitlines()
    (at,) = [n for n, line in enumerate(lines) if line.startswith(f"{line_id} ")]
    assert lines[at - 1] == f"#   only in {accounts}"
    exact = _shown(world.baseline(text, "PARTS ONE"), "exact")
    assert exact == {A: [], B: [entry], DEPOSIT: [entry]}


def test_a_split_of_more_than_a_search_can_name_is_shown_with_its_entries(world: Books) -> None:
    """The parts of a saved split can add up to more cents in one own account than an exact
    search of the ledger takes (2**63). The row is reviewed like any other, and holds none
    of the others back."""
    part, total = "999999999999999,99", "99999999999999999.00"  # a hundred parts
    for narration, account in (("saved", B), ("deposited", DEPOSIT)):
        world.write(narration, f"{account}  {total} EUR", f"{INCOME}  -{total} EUR")
    # Neither moves B by the total in the days around the line.
    world.write(
        "another amount",
        f"{B}  1.00 EUR",
        f"{FUN}  {total} EUR",
        f"{INCOME}  -1.00 EUR",
        f"{INCOME}  -{total} EUR",
    )
    later = (f"{B}  {total} EUR", f"{INCOME}  -{total} EUR")
    world.entries.append(_entry("months later", later, None, "2026-03-06"))
    world.write_ledger()
    world.spent("SHOP ONE", "GROCER TWO")
    parts = [(part, B)] * 100 + [(part, DEPOSIT)] * 100 + [(f"-{part}", FUN)] * 200
    split = world.write_split(world.review(), "SHOP ONE", *parts, ("10,00", FOOD))
    assert KEPT in world.accepted(split)
    world.propose_again()
    assert world.row("SHOP ONE")["disposition"] == "create_split"

    text = world.review()

    assert shown(text) == {
        world.row_id(text, "SHOP ONE"): ("?", "(split)"),
        world.row_id(text, "GROCER TWO"): ("?", FOOD),
    }
    saved, deposited = (world.content_hash(n) for n in ("saved", "deposited"))
    line_id = world.line(text, "SHOP ONE", "saved")
    assert line_id.partition(".")[2] == f"e{saved[:12]}"
    assert world.under(text, "SHOP ONE")[line_id][2:4] == [total.replace(".", ","), "EUR"]
    searched = _shown(world.baseline(text, "SHOP ONE"), "exact")
    assert searched == {A: [], B: [saved], DEPOSIT: [deposited]}
    assert OTHER_SIDE in world.comments(text, "SHOP ONE")

    world.accepted(world.mark(text, "SHOP ONE", "a"))

    assert world.approvals("SHOP ONE") == {text.split()[2]: CREATE}
    assert len(json.loads(world.row("SHOP ONE")["approved_splits"])) == len(parts) + 1


# --- 5. identical entries -------------------------------------------------------------------


@pytest.mark.parametrize("ids", [(None, None), (None, "A")], ids=["one identity", "two"])
def test_identical_entries_share_a_line_that_takes_no_m(
    world: Books, ids: tuple[str | None, ...]
) -> None:
    for last in ids:
        world.paid("twice", M, last and _autobook_id(last))
    world.spent("SHOP ONE", source=M)

    text = world.review()

    ((line_id, _),) = world.under(text, "SHOP ONE").items()
    assert f"#   2 identical entries\n{line_id} " in text
    remove = world.to_confirm(text, "SHOP ONE", "twice")
    assert world.comments(text, "SHOP ONE")[-1] == BOOKED_BESIDE + remove
    world.refused(_mark(text, line_id, "m"), IDENTICAL)


# --- 6. a candidate line is read-only but for its mark ------------------------------------


@pytest.mark.parametrize(
    ("old", "new", "why"),
    [
        (None, "", "a candidate line of the row is missing"),
        (None, "twice", "the ID occurs twice"),
        ("2026-01-06", "2026-01-07", "the date differs from the review"),
        ("-10,00", "-11,00", "the amount or currency differs from the review"),
        (FOOD, FUN, "the account differs from the review"),
    ],
    ids=["deleted", "repeated", "date", "amount", "account"],
)
def test_an_edited_candidate_line_is_refused(
    world: Books, old: str | None, new: str, why: str
) -> None:
    world.paid("by hand")
    world.spent("SHOP ONE")
    text = world.review()
    line_id = world.line(text, "SHOP ONE", "by hand")
    (line,) = [found for found in text.splitlines() if found.startswith(f"{line_id} ")]
    if old is None:
        edited = f"{line}\n{line.replace('  -  ', '  u  ')}\n" if new else ""
    else:
        edited = line.replace(old, new) + "\n"

    world.refused(world.mark(text, "SHOP ONE", "a").replace(f"{line}\n", edited), why)


# --- 7. the ledger or a claim changed since the review ------------------------------------


def _edited(world: Books, number: int, source: str) -> None:
    world.edit(number, "edited", f"{source}  -10.00 EUR", f"{FOOD}  10.00 EUR")


@pytest.mark.parametrize(
    ("change", "confirming", "choosing"),
    [("edit", LOST, GONE), ("delete", LOST, GONE), ("copy", GONE, GONE)],
)
@pytest.mark.parametrize("decision", ["a", "m"])
def test_a_match_is_refused_once_its_entry_changed(
    world: Books, change: str, confirming: str, choosing: str, decision: str
) -> None:
    source = A if decision == "a" else M
    number = world.paid("by hand", source)
    world.spent("SHOP ONE", source=source)
    text = world.review()
    saved = (
        world.mark(text, "SHOP ONE", "a")
        if decision == "a"
        else world.choose(text, "SHOP ONE", "by hand")
    )
    if change == "edit":
        _edited(world, number, source)
    else:
        getattr(world, change)(number)

    world.refused(saved, confirming if decision == "a" else choosing)


@pytest.mark.parametrize("source", [A, M], ids=["confirm", "choose"])
def test_an_entry_autobook_created_and_the_user_edited_is_refused(
    world: Books, source: str
) -> None:
    number = world.paid("by hand", source, _autobook_id("A"))
    world.spent("SHOP ONE", source=source)
    text = world.review()
    saved = (
        world.mark(text, "SHOP ONE", "a")
        if source == A
        else world.choose(text, "SHOP ONE", "by hand")
    )
    postings = (f"{source}  -10.00 EUR", f"{FOOD}  10.00 EUR")
    world.edit(number, "edited", *postings, autobook_id=_autobook_id("A"))

    world.refused(saved, CHANGED)


@pytest.mark.parametrize("source", [A, M], ids=["confirm", "choose"])
def test_an_entry_another_row_claimed_since_is_refused(world: Books, source: str) -> None:
    world.paid("by hand", source)
    lines = [("SHOP ONE", -1000, 5), ("SHOP TWO", -1000, 6)]
    world.proposed(world.lines(source, *lines, currency="EUR"))
    text = world.review()
    saved = (
        world.mark(text, "SHOP ONE", "a")
        if source == A
        else world.choose(text, "SHOP ONE", "by hand")
    )
    # As a later decision leaves the other row: the entry is its match now.
    world.set("SHOP TWO", matched_entry=world.content_hash("by hand"), match_source="search")

    world.refused(saved, CLAIMED)


@pytest.mark.parametrize("source", [A, M], ids=["confirm", "choose"])
def test_an_entry_the_bookmark_accounts_for_since_is_refused(world: Books, source: str) -> None:
    """The entry is there as shown and nobody claims it, but it can be no line's any more."""
    world.paid("by hand", source)
    world.spent("SHOP ONE", source=source)
    text = world.review()
    saved = (
        world.mark(text, "SHOP ONE", "a")
        if source == A
        else world.choose(text, "SHOP ONE", "by hand")
    )
    world.bookmark(source, 6, ledger=-1000, bank=-1000)

    world.refused(saved, NO_FIT)


def test_a_claim_by_hash_holds_an_entry_that_has_gained_an_id_since(world: Books) -> None:
    number = world.paid("by hand", M)
    world.spent("SHOP ONE", "SHOP TWO", source=M)
    world.accepted(world.choose(world.review(), "SHOP ONE", "by hand"))
    postings = (f"{M}  -10.00 EUR", f"{FOOD}  10.00 EUR")
    world.edit(number, "by hand", *postings, autobook_id=_autobook_id("A"))
    text = world.review()
    (record,) = world.baseline(text, "SHOP TWO")["lines"]
    assert record["entries"][0]["identity"] == _autobook_id("A")
    assert world.row("SHOP ONE")["matched_entry"] == record["entries"][0]["fingerprint"]

    world.refused(world.choose(text, "SHOP TWO", "by hand"), CLAIMED)


def test_m_takes_an_entry_beside_one_whose_claim_is_unclear(world: Books) -> None:
    """The entry of the other row has gained a copy: that is not this row's concern (G2)."""
    world.paid("first", M)
    second = world.paid("second", M)
    world.spent("SHOP ONE", "SHOP TWO", source=M)
    world.accepted(world.choose(world.review(), "SHOP ONE", "second"))
    world.copy(second)
    text = world.review()

    world.accepted(world.choose(text, "SHOP TWO", "first"))

    entry = world.content_hash("first")
    assert world.state("SHOP TWO") == ("approved", entry, "chosen", None)
    assert world.approvals("SHOP TWO") == {text.split()[2]: _match(entry)}


def test_a_confirms_an_entry_beside_one_whose_claim_is_unclear(world: Books) -> None:
    first = world.paid("first")
    world.spent("SHOP ONE")
    world.accepted(world.mark(world.review(), "SHOP ONE", "a"))
    world.paid("second")
    world.proposed(world.lines(A, ("SHOP TWO", -1000, 6)))
    entry = world.content_hash("second")
    world.assert_matched("SHOP TWO", entry)
    world.copy(first)

    text = world.review()
    assert len(world.under(text, "SHOP TWO")) == 2
    assert world.comments(text, "SHOP TWO") == [world.a_confirms(text, "SHOP TWO", "second")]
    world.accepted(world.mark(text, "SHOP TWO", "a"))

    assert world.state("SHOP TWO") == ("approved", entry, "search", None)


def test_two_m_on_one_entry_are_refused_and_a_released_claim_is_free(world: Books) -> None:
    world.paid("by hand", M)
    world.spent("SHOP ONE", "SHOP TWO", source=M)
    text, other = world.review(), world.review()
    one = world.choose(text, "SHOP ONE", "by hand")
    world.refused(world.choose(one, "SHOP TWO", "by hand"), TWO_M)
    world.accepted(one)

    # The same review again: SHOP ONE gives the entry up, SHOP TWO takes it (C125).
    world.accepted(world.choose(text, "SHOP TWO", "by hand"))

    assert world.state("SHOP ONE") == ("pending", None, None, None)
    assert world.approvals("SHOP ONE") == {}
    assert world.state("SHOP TWO")[:3] == (
        "approved",
        world.content_hash("by hand"),
        "chosen",
    )

    # Another review from before the match, as written, withdraws it too (C245).
    world.accepted(other)

    assert world.state("SHOP TWO") == ("pending", None, None, None)
    assert world.approvals("SHOP TWO") == {}


def test_a_create_is_bound_to_what_was_shown_whatever_the_ledger_does_since(
    world: Books,
) -> None:
    first, second = world.paid("first"), world.paid("second")
    world.spent("GROCER ONE")
    entries = sorted(world.content_hash(n) for n in ("first", "second"))
    text = world.review()
    _edited(world, first, A)
    world.delete(second)

    world.accepted(world.mark(text, "GROCER ONE", "a"))

    assert world.state("GROCER ONE") == ("approved", None, None, FOOD)
    assert _shown(world.baseline(text, "GROCER ONE"), "exact") == {A: entries}
    assert world.approvals("GROCER ONE") == {text.split()[2]: CREATE}


# --- 8. a lost match ------------------------------------------------------------------------


@pytest.mark.parametrize("left_out", [False, True], ids=["marked ?", "left out"])
def test_a_lost_match_is_given_up_before_the_row_is_approved(
    world: Books, left_out: bool
) -> None:
    number = world.paid("first", M)
    world.paid("second", M)
    world.spent("SHOP ONE", source=M)
    world.set("SHOP ONE", proposed_account=FUN)
    text = world.review()
    world.accepted(world.choose(text, "SHOP ONE", "first"))
    revision = world.row("SHOP ONE")["revision"]
    _edited(world, number, M)

    world.refused(world.mark(text, "SHOP ONE", "a"), LOST)
    world.refused(world.choose(text, "SHOP ONE", "second"), LOST)
    world.accepted(_without_rows(text) if left_out else text)  # which books nothing

    assert world.state("SHOP ONE") == ("pending", None, None, None)
    assert world.approvals("SHOP ONE") == {}
    assert world.row("SHOP ONE")["revision"] > revision
    world.refused(text, "", code=3)


def test_a_lost_search_match_bars_a_choice_until_the_next_propose(world: Books) -> None:
    number = world.paid("one")
    world.spent("SHOP ONE")
    _edited(world, number, A)
    world.write("swap", f"{A}  -10.00 EUR", f"{FOOD}  10.00 EUR", *POUNDS)
    text = world.review()
    assert world.baseline(text, "SHOP ONE")["offer"] == "fx_confirmation"

    world.refused(world.choose(text, "SHOP ONE", "swap"), LOST)

    world.propose_again()
    later = world.review()
    world.accepted(world.choose(later, "SHOP ONE", "swap"))
    assert world.state("SHOP ONE")[:3] == ("approved", world.content_hash("swap"), "chosen")


@pytest.mark.parametrize("change", ["edit", "delete"])
def test_a_lost_match_is_not_said_to_be_in_the_ledger(world: Books, change: str) -> None:
    number = world.paid("by hand")
    world.spent("SHOP ONE")
    if change == "edit":
        _edited(world, number, A)
    else:
        world.delete(number)

    text = world.review()

    # The edited entry stands under the row, but nothing has matched it yet.
    assert len(world.under(text, "SHOP ONE")) == (1 if change == "edit" else 0)
    assert world.comments(text, "SHOP ONE") == [LOST_COMMENT]


@pytest.mark.parametrize("reviewed", ["before", "after"])
def test_a_create_over_a_lost_match_is_refused(world: Books, reviewed: str) -> None:
    """G3 does not reach an account typed over; G4 does. The deleted entry left the row
    nothing to be a second booking of, but its line has to be searched again."""
    number = world.paid("by hand")
    world.spent("SHOP ONE")
    text = world.review()
    world.delete(number)
    if reviewed == "after":
        text = world.review()

    world.refused(world.mark(text, "SHOP ONE", "a", FUN), LOST)

    world.propose_again()
    world.accepted(world.mark(world.review(), "SHOP ONE", "a", FUN))
    assert world.state("SHOP ONE") == ("approved", None, None, FUN)


@pytest.mark.parametrize("chosen", [False, True], ids=["search", "chosen"])
def test_an_account_typed_over_that_is_searched_is_kept_over_a_lost_match(
    world: Books, chosen: bool
) -> None:
    """It books nothing, so it is accepted. Only a chosen match is given up for it."""
    if chosen:
        text = _offered(world)
        world.accepted(world.choose(text, "SHOP ONE", "by hand"))
    else:
        world.paid("by hand")
        world.spent("SHOP ONE")
        text = world.review()
    entry = world.row("SHOP ONE")["matched_entry"]
    revision = world.row("SHOP ONE")["revision"]
    world.delete(0)

    said = world.accepted(world.mark(text, "SHOP ONE", "a", B))

    assert KEPT in said
    kept = (None, None) if chosen else (entry, "search")
    assert world.state("SHOP ONE") == ("pending", *kept, None)
    assert world.approvals("SHOP ONE") == {}
    assert world.row("SHOP ONE")["revision"] == revision + chosen
    if chosen:
        world.refused(world.mark(text, "SHOP ONE", "a", FUN), "", code=3)


@pytest.mark.parametrize("source", [A, M], ids=["search", "chosen"])
def test_giving_a_lost_match_up_outdates_every_older_review(world: Books, source: str) -> None:
    number = world.paid("by hand", source)
    world.spent("SHOP ONE", source=source)
    text = world.review()
    if source == M:
        world.accepted(world.choose(text, "SHOP ONE", "by hand"))
    revision = world.row("SHOP ONE")["revision"]
    world.delete(number)

    world.accepted(world.mark(text, "SHOP ONE", "s"))

    assert world.row("SHOP ONE")["status"] == "skipped"
    assert world.row("SHOP ONE")["revision"] == revision + 1
    assert world.approvals("SHOP ONE") == {}
    world.refused(world.mark(text, "SHOP ONE", "a", FUN), "", code=3)


def test_an_older_review_creates_over_a_row_that_was_only_skipped(world: Books) -> None:
    """C128: G4 is about a pending or approved row. A skipped one claims no entry, so there
    is none for it to have lost."""
    number = world.paid("by hand")
    world.spent("SHOP ONE")
    text = world.review()
    world.accepted(world.mark(text, "SHOP ONE", "s"))
    world.delete(number)

    world.accepted(world.mark(text, "SHOP ONE", "a", FUN))

    assert world.state("SHOP ONE") == ("approved", None, None, FUN)


# --- 9. a match section 7 only offers -------------------------------------------------------


def _offered(world: Books, account: str | None = None) -> str:
    """SHOP ONE matched to Autobook's entry, which the user then has move two currencies;
    the review written after that. ``account`` is set as the row's proposal."""
    number = world.paid("by hand", autobook_id=_autobook_id("A"))
    world.spent("SHOP ONE")
    assert world.row("SHOP ONE")["matched_entry"] == _autobook_id("A")
    postings = (f"{A}  -10.00 EUR", f"{FOOD}  10.00 EUR", *POUNDS)
    world.edit(number, "by hand", *postings, autobook_id=_autobook_id("A"))
    if account is not None:
        world.set("SHOP ONE", proposed_account=account)
    return world.review()


def test_an_offered_match_is_shown_with_how_to_confirm_it(world: Books) -> None:
    text = _offered(world)

    record = world.baseline(text, "SHOP ONE")
    assert (record["offer"], record["held_match"]) == ("fx_confirmation", None)
    assert [line["fx_offered"] for line in record["lines"]] == [True]
    assert shown(text)[world.row_id(text, "SHOP ONE")] == ("?", "(none)")
    line_id = world.line(text, "SHOP ONE", "by hand")
    confirms = f"m on {line_id} confirms it"
    assert world.comments(text, "SHOP ONE") == [
        f"{OFFERED}{confirms}; a needs an account {EITHER}"
    ]
    # Its posting lines show every movement.
    lines = [line.split() for line in text.splitlines() if line.startswith(f"{line_id}.")]
    assert lines == [
        [f"{line_id}.0", ">", "-10,00", "EUR", A],
        [f"{line_id}.1", ">", "10,00", "EUR", FOOD],
        [f"{line_id}.2", ">", "1,00", "GBP", FUN],
        [f"{line_id}.3", ">", "-1,00", "GBP", NEW],
    ]


@pytest.mark.parametrize(
    ("postings", "written"),
    [
        (
            (f"{A}  -10.00 EUR @@ 9.00 GBP", f"{FUN}  9.00 GBP"),
            [["-10,00", "EUR", A], ["9,00", "GBP", FUN]],
        ),
        (
            (f"{A}  -4.00 EUR", f"{A}  -6.00 EUR", f"{FUN}  10.00 EUR"),
            [["-4,00", "EUR", A], ["-6,00", "EUR", A], ["10,00", "EUR", FUN]],
        ),
        (
            (
                f"{A}  -10.00 EUR",
                f"{FUN}  10.05 EUR",
                f"{FOOD}  -0.05 EUR",
                f"{NEW}  0.0000 EUR",
            ),
            [
                ["-10,00", "EUR", A],
                ["10,05", "EUR", FUN],
                ["-0,05", "EUR", FOOD],
                ["0,00", "EUR", NEW],
            ],
        ),
    ],
    ids=["two currencies", "three postings", "cents and nothing"],
)
def test_an_entry_that_one_account_does_not_tell_shows_its_postings(
    world: Books, postings: tuple[str, ...], written: list[list[str]]
) -> None:
    """R1: one line is enough only for two postings in one currency."""
    world.spent("GROCER ONE")
    world.write("by hand", *postings)

    text = world.review()

    line_id = world.line(text, "GROCER ONE", "by hand")
    assert world.under(text, "GROCER ONE")[line_id][2:5] == ["-10,00", "EUR", "(split)"]
    lines = [line.split() for line in text.splitlines() if line.startswith(f"{line_id}.")]
    assert [cells[2:] for cells in lines] == written
    # R3: whole cents are recorded as an integer.
    (record,) = world.baseline(text, "GROCER ONE")["lines"]
    cents = [int(amount.replace(",", "")) for amount, *_ in written]
    assert [posting["amount_cents"] for posting in record["postings"]] == cents


def test_an_entry_from_an_account_to_itself_shows_its_postings(world: Books) -> None:
    """It has no other account to name. It moves the account by what Beancount tolerates."""
    world.spent("GROCER ONE")
    postings = (f"{A}  -10.00 EUR", f"{A}  9.996 EUR")
    world.write("round trip", *postings, autobook_id=_autobook_id("A"))

    text = world.review()

    line_id = world.line(text, "GROCER ONE", "round trip")
    assert world.under(text, "GROCER ONE")[line_id][2:5] == ["-0,004", "EUR", "(split)"]
    lines = [line.split() for line in text.splitlines() if line.startswith(f"{line_id}.")]
    assert [cells[2:] for cells in lines] == [["-10,00", "EUR", A], ["9,996", "EUR", A]]


def test_an_entry_a_plugin_left_without_a_narration_is_shown(
    world: Books, monkeypatch: pytest.MonkeyPatch
) -> None:
    (world.root / "unnamed_plugin.py").write_text(UNNAMED, encoding="utf-8")
    monkeypatch.syspath_prepend(world.root)
    world.paid("by hand")
    world.entries.append('plugin "unnamed_plugin"\n')
    world.write_ledger()
    world.spent("SHOP ONE")

    text = world.review()

    ((_, cells),) = world.under(text, "SHOP ONE").items()
    assert cells == ["-", "2026-01-06", "-10,00", "EUR", FOOD]
    world.accepted(world.mark(text, "SHOP ONE", "a"))
    assert world.state("SHOP ONE")[0] == "approved"


def test_a_comment_offers_m_only_on_the_lines_that_take_it(world: Books) -> None:
    """Section 7 offers the entry of two currencies; the other is `propose`'s to match."""
    world.spent("GROCER ONE")
    world.paid("ordinary")
    postings = (f"{A}  -10.00 EUR", f"{FOOD}  10.00 EUR", *POUNDS)
    world.write("swap", *postings, autobook_id=_autobook_id("A"))
    world.write_far_copy()

    # The copy is no line of the row, so the comment says of which entry it is.
    text = world.review()
    remove = world.to_confirm(text, "GROCER ONE", "swap")
    assert world.comments(text, "GROCER ONE") == ["#   rule grocer", BOOKED_BESIDE + remove]
    world.refused(world.choose(text, "GROCER ONE", "swap"), GONE)
    world.delete_last()

    text = world.review()

    offered = world.m_on(text, "GROCER ONE", "swap")
    assert world.comments(text, "GROCER ONE") == ["#   rule grocer", BOOKED_BESIDE + offered]
    world.refused(world.choose(text, "GROCER ONE", "ordinary"), NOT_OFFERED)
    world.accepted(world.choose(text, "GROCER ONE", "swap"))


def _held_by_the_gate(world: Books, **columns: object) -> None:
    """SHOP ONE with these ``columns`` proposed, and the gate's result on M, as stored."""
    staging = importlib.import_module("autobook.staging")
    fx_gate = importlib.import_module("autobook.pipeline.fx_gate")
    legs = [(tuple(M.split(":")), "EUR", fx_gate.TWO_CURRENCIES)]
    world.set("SHOP ONE", fx_gate=staging.dump_fx_gate(legs), **columns)


def _split_in_staging(*parts: tuple[str, int]) -> str:
    staging = importlib.import_module("autobook.staging")
    split: str = staging.dump_splits(
        (tuple(account.split(":")), cents) for account, cents in parts
    )
    return split


@pytest.mark.parametrize(
    ("row", "says", "as_shown", "typed"),
    [
        (
            "proposed to M",
            "a needs another account first and then at most queues this row",
            (5, EXCLUDED),
            (0, KEPT),
        ),
        (
            "a part to M",
            "a needs another account on {row}.2 first and then at most queues this row",
            (5, EXCLUDED),
            (0, KEPT),
        ),
        (
            "a closed part",
            f"a needs another account on {{row}}.2 {EITHER}",
            (5, NOT_OPEN),
            (0, ""),
        ),
        ("a closed account", f"a needs another account {EITHER}", (5, NOT_OPEN), (0, "")),
        (
            "proposed to an account of any currency since",
            "a books the line again",
            (0, ""),
            (0, KEPT),
        ),
        (
            "a source that has gained a currency",
            "a needs an account first, not one of your own, and then books the line again",
            (5, NOT_CONFIRMED),
            (0, ""),
        ),
        (
            "a source whose open names no currency",
            "this row cannot be created as shown",
            (0, QUEUED),
            (0, QUEUED),
        ),
    ],
)
def test_the_comment_of_an_offered_match_says_what_a_does(
    world: Books, row: str, says: str, as_shown: tuple[int, str], typed: tuple[int, str]
) -> None:
    """R4, *An offered match* (C231, C346): what `decide` does with the row as shown, and with
    Expenses:Fun typed over the account that has to change. `propose` writes no proposal on a
    matched row, so where the row has one it is set with SQL."""
    old = "Expenses:Old"  # closed on 1 January 2026
    _offered(world)
    part = None
    match row:
        case "proposed to M":
            _held_by_the_gate(world, proposed_account=M)
        case "a part to M":
            part = 2
            _held_by_the_gate(world, proposed_splits=_split_in_staging((FOOD, 700), (M, 300)))
        case "a closed part":
            part = 2
            world.set("SHOP ONE", proposed_splits=_split_in_staging((FOOD, 700), (old, 300)))
        case "a closed account":
            world.set("SHOP ONE", proposed_account=old)
        case "proposed to an account of any currency since":
            world.set("SHOP ONE", proposed_account=DEPOSIT)
            world.reopen(DEPOSIT, "")
        case "a source that has gained a currency":
            world.configure(A, B, M, currencies={A: ("EUR", "GBP"), M: ("EUR", "GBP")})
        case "a source whose open names no currency":
            world.set("SHOP ONE", proposed_account=FOOD)
            world.reopen(A, "")

    text = world.review()

    confirms = world.m_on(text, "SHOP ONE", "by hand")
    says = says.format(row=world.row_id(text, "SHOP ONE"))
    assert world.comments(text, "SHOP ONE")[-1] == f"{OFFERED}{confirms}; {says}"
    saved = world.mark(text, "SHOP ONE", "a")
    over = (
        world.mark(text, "SHOP ONE", "a", FUN)
        if part is None
        else world.type_part(saved, "SHOP ONE", part, FUN)
    )
    for decided, (code, said) in ((saved, as_shown), (over, typed)):
        result = world.checked(decided)
        assert (result.code, said in result.err, bool(result.err)) == (code, True, bool(said))
    if row == "a source that has gained a currency":
        world.refused(world.mark(text, "SHOP ONE", "a", B), EXCLUDED)
    world.accepted(world.choose(text, "SHOP ONE", "by hand"))
    assert world.state("SHOP ONE")[:3] == ("approved", _autobook_id("A"), "chosen")


@pytest.mark.parametrize(
    ("opened", "closed", "books"),
    [
        ("2026-01-05", None, True),
        ("2026-01-06", None, False),
        ("2020-01-01", "2026-01-05", True),
        ("2020-01-01", "2026-01-04", False),
    ],
)
def test_an_account_takes_a_row_of_its_first_and_its_last_day(
    world: Books, opened: str, closed: str | None, books: bool
) -> None:
    """The row is of 5 January. `decide` and the comment go by the same days (L1)."""
    brief = "Expenses:Brief"
    _offered(world, account=brief)
    world.entries.append(f"{opened} open {brief}\n")
    world.entries.append(f"{closed} close {brief}\n" if closed else "")
    world.write_ledger()

    text = world.review()

    comment = world.comments(text, "SHOP ONE")[-1]
    saved = world.mark(text, "SHOP ONE", "a")
    if books:
        assert comment.endswith("; a books the line again")
        world.accepted(saved)
        assert world.state("SHOP ONE") == ("approved", None, None, brief)
    else:
        assert comment.endswith(f"; a needs another account {EITHER}")
        world.refused(saved, NOT_OPEN)


def test_an_offered_match_with_a_copy_elsewhere_is_not_sent_to_m(world: Books) -> None:
    """The copy has the ID, a date outside the window and no line, and G2 counts it."""
    _offered(world)
    world.write_far_copy()

    text = world.review()

    assert len(world.under(text, "SHOP ONE")) == 1
    remove = world.to_confirm(text, "SHOP ONE", "by hand")
    assert world.comments(text, "SHOP ONE") == [
        f"{OFFERED}{remove}; a needs an account {EITHER}"
    ]
    world.refused(world.choose(text, "SHOP ONE", "by hand"), GONE)


def test_an_offered_match_is_named_and_no_entry_beside_it(world: Books) -> None:
    """C237: the ordinary entry booked since is another one, so it changes nothing."""
    _offered(world, account=FOOD)
    world.paid("beside")

    text = world.review()

    assert len(world.under(text, "SHOP ONE")) == 2
    confirms = world.m_on(text, "SHOP ONE", "by hand")
    assert world.comments(text, "SHOP ONE") == [f"{OFFERED}{confirms}; a books the line again"]
    world.refused(world.choose(text, "SHOP ONE", "beside"), NOT_OFFERED)
    record = world.baseline(text, "SHOP ONE")
    world.accepted(world.mark(text, "SHOP ONE", "a"))
    assert world.state("SHOP ONE") == ("approved", None, None, FOOD)
    assert world.baseline(text, "SHOP ONE") == {**record, "approved": CREATE}


def test_postings_that_cancel_out_do_not_make_a_match_an_offered_one(world: Books) -> None:
    """The entry moves no pounds, so section 7 matches it, and `a` confirms it."""
    pounds = (f"{FUN}  1.00 GBP", f"{FUN}  -1.00 GBP")
    world.write("by hand", f"{A}  -10.00 EUR", f"{FOOD}  10.00 EUR", *pounds)
    world.spent("SHOP ONE")
    entry = world.content_hash("by hand")
    assert world.row("SHOP ONE")["matched_entry"] == entry

    text = world.review()

    assert [li["fx_offered"] for li in world.baseline(text, "SHOP ONE")["lines"]] == [False]
    assert world.comments(text, "SHOP ONE") == []
    world.accepted(world.mark(text, "SHOP ONE", "a"))
    assert world.state("SHOP ONE") == ("approved", entry, "search", None)


def test_m_confirms_an_offered_match(world: Books) -> None:
    text = _offered(world)

    world.accepted(world.choose(text, "SHOP ONE", "by hand"))

    assert world.state("SHOP ONE") == ("approved", _autobook_id("A"), "chosen", None)
    fingerprint = world.baseline(text, "SHOP ONE")["lines"][0]["entries"][0]["fingerprint"]
    assert world.approvals("SHOP ONE") == {
        text.split()[2]: _match(_autobook_id("A"), fingerprint)
    }


def test_a_typed_account_creates_over_an_offered_match(world: Books) -> None:
    text = _offered(world)

    world.accepted(world.mark(text, "SHOP ONE", "a", FUN))

    assert world.state("SHOP ONE") == ("approved", None, None, FUN)
    assert world.approvals("SHOP ONE") == {text.split()[2]: CREATE}


def test_a_creates_over_an_offered_match_it_did_not_show_as_proposed(world: Books) -> None:
    """G3's exception."""
    text = _offered(world, account=FOOD)
    confirms = world.m_on(text, "SHOP ONE", "by hand")
    assert world.comments(text, "SHOP ONE") == [f"{OFFERED}{confirms}; a books the line again"]

    record = world.baseline(text, "SHOP ONE")
    assert _shown(record, "exact") == {A: [_autobook_id("A")]}

    world.accepted(world.mark(text, "SHOP ONE", "a"))

    assert world.state("SHOP ONE") == ("approved", None, None, FOOD)
    assert world.baseline(text, "SHOP ONE") == {**record, "approved": CREATE}


def test_a_is_refused_over_a_match_that_is_not_offered(world: Books) -> None:
    """The same without the exception: an identical copy, so no line is held as the match."""
    number = world.paid("by hand")
    world.spent("SHOP ONE")
    world.copy(number)
    world.set("SHOP ONE", proposed_account=FOOD)
    text = world.review()
    assert world.baseline(text, "SHOP ONE")["held_match"] is None
    not_now = world.not_now(text, "SHOP ONE", "by hand")
    assert world.comments(text, "SHOP ONE") == [
        f"{not_now}{NO_COPY}; a needs another account first, and then books the line again or"
        " at most queues this row"
    ]

    world.refused(world.mark(text, "SHOP ONE", "a"), UNSHOWN)
    assert KEPT in world.checked(world.mark(text, "SHOP ONE", "a", B)).err
    world.reopen(A, "")  # so A cannot book the line, whatever its account
    (comment,) = world.comments(world.review(), "SHOP ONE")
    assert comment == f"{not_now}{NO_COPY}; this row cannot be created as shown"
    assert QUEUED in world.checked(world.mark(text, "SHOP ONE", "a", FUN)).err

    world.reopen(A, "EUR")
    assert world.accepted(world.mark(text, "SHOP ONE", "a", FUN)) == ""
    assert world.state("SHOP ONE") == ("approved", None, None, FUN)
    assert world.approvals("SHOP ONE") == {text.split()[2]: CREATE}


@pytest.mark.parametrize("cents", ["10.00", "8.00"], ids=["m line", "e line"])
def test_the_exception_needs_every_m_line_of_the_match_offered(
    world: Books, cents: str
) -> None:
    """C233: a copy with the ID. One that moves one currency at the row's amount section 7
    would match, so `a` is refused. At another amount its line is evidence, which does not
    count and is never offered, whatever the copy moves."""
    _offered(world, account=FOOD)
    more = () if cents == "10.00" else POUNDS
    postings = (f"{A}  -{cents} EUR", f"{FOOD}  {cents} EUR", *more)
    world.write("copy", *postings, autobook_id=_autobook_id("A"))
    text = world.review()
    kinds = {i.partition(".")[2][0] for i in world.under(text, "SHOP ONE")}
    offered = [line["fx_offered"] for line in world.baseline(text, "SHOP ONE")["lines"]]
    assert sorted(offered) == [False, True]
    saved = world.mark(text, "SHOP ONE", "a")

    (comment,) = world.comments(text, "SHOP ONE")
    if cents == "10.00":
        not_now = world.not_now(text, "SHOP ONE", "by hand", "copy")
        assert comment.startswith(f"{not_now}{NO_COPY}; a needs another account first")
        assert kinds == {"m"}
        world.refused(saved, UNSHOWN)
        world.delete(1)  # the review showed it all the same
        world.refused(saved, UNSHOWN)
    else:
        remove = world.to_confirm(text, "SHOP ONE", "by hand")
        assert comment == f"{OFFERED}{remove}; a books the line again"
        assert kinds == {"m", "e"}
        world.accepted(saved)
        assert world.state("SHOP ONE") == ("approved", None, None, FOOD)


def test_the_exception_holds_on_a_line_that_the_match_shares(world: Books) -> None:
    """A like entry without the ID stands on the same line (R2), which holds the match."""
    _offered(world, account=FOOD)
    world.write("by hand", f"{A}  -10.00 EUR", f"{FOOD}  10.00 EUR", *POUNDS)
    text = world.review()
    (line,) = world.baseline(text, "SHOP ONE")["lines"]
    assert len(line["entries"]) == 2
    remove = world.to_confirm(text, "SHOP ONE", "by hand")
    assert world.comments(text, "SHOP ONE") == [f"{OFFERED}{remove}; a books the line again"]

    world.accepted(world.mark(text, "SHOP ONE", "a"))

    assert world.state("SHOP ONE") == ("approved", None, None, FOOD)


def test_the_exception_needs_an_m_line_that_holds_the_match(world: Books) -> None:
    """Section 7 only offers the entry, but the bookmark accounts for it, so what the review
    showed of it is the line of the amount-independent screen."""
    _offered(world, account=FOOD)
    world.bookmark(A, 6, ledger=-1000, bank=-1000)
    text = world.review()
    ((line_id, _),) = world.under(text, "SHOP ONE").items()
    assert line_id.partition(".")[2].startswith("e")
    assert world.comments(text, "SHOP ONE") == [IN_LEDGER]

    world.refused(world.mark(text, "SHOP ONE", "a"), UNSHOWN)


def test_the_exception_does_not_judge_an_entry_changed_since(world: Books) -> None:
    """C234: the create is bound to the entry as shown, which `apply` compares."""
    text = _offered(world, account=FOOD)
    postings = (f"{A}  -10.00 EUR", f"{FOOD}  10.00 EUR")
    world.edit(0, "by hand", *postings, autobook_id=_autobook_id("A"))

    world.accepted(world.mark(text, "SHOP ONE", "a"))

    assert world.state("SHOP ONE") == ("approved", None, None, FOOD)


def test_the_exception_ends_once_section_7_no_longer_only_offers(world: Books) -> None:
    """G5 (C238): the entry is as shown, its ground is gone."""
    world.write("by hand", f"{A}  -10.00 EUR", f"{DEPOSIT}  10.00 EUR")
    world.spent("SHOP ONE")
    world.set("SHOP ONE", proposed_account=FOOD)
    world.reopen(DEPOSIT, "EUR,GBP")
    text = world.review()
    assert [line["fx_offered"] for line in world.baseline(text, "SHOP ONE")["lines"]] == [True]
    saved = world.mark(text, "SHOP ONE", "a")
    world.reopen(DEPOSIT, "EUR")

    world.refused(saved, REGULAR)

    world.reopen(DEPOSIT, "EUR,GBP")
    world.accepted(saved)


def test_m_confirms_the_entry_of_a_row_the_fx_gate_holds(world: Books) -> None:
    """The rule books into M, which holds GBP too: the gate holds the row's own postings, so
    ``a`` is refused, and the comment sends the user to the entry's line."""
    world.rules(rule("shop", "SHOP", M) + "auto = false\n")
    world.spent("SHOP ONE")
    assert world.row("SHOP ONE")["queue_reason"] == "possible FX leg"
    assert world.baseline(world.review(), "SHOP ONE")["offer"] == "no_chosen_match"
    world.paid("by hand")
    world.propose_again()
    entry = world.content_hash("by hand")
    row = world.row("SHOP ONE")
    assert (row["match_held"], row["queue_reason"]) == (1, "possible FX leg")

    text = world.review()

    record = world.baseline(text, "SHOP ONE")
    assert record["offer"] == "full"
    assert [line["fx_offered"] for line in record["lines"]] == [False]
    confirms = world.m_on(text, "SHOP ONE", "by hand")
    held = f"{HELD}: {confirms}; else mark it s, or leave it at ?"
    assert held in world.comments(text, "SHOP ONE")
    world.refused(world.mark(text, "SHOP ONE", "a", FOOD), TO_CONFIRM)
    world.accepted(world.choose(text, "SHOP ONE", "by hand"))
    assert world.state("SHOP ONE") == ("approved", entry, "chosen", None)


def test_a_held_row_is_not_sent_to_m_where_the_entry_has_a_copy(world: Books) -> None:
    world.rules(rule("shop", "SHOP", M) + "auto = false\n")
    world.paid("by hand", autobook_id=_autobook_id("A"))
    world.spent("SHOP ONE")
    assert world.row("SHOP ONE")["match_held"] == 1
    world.write_far_copy()
    postings = (f"{A}  -10.50 EUR", f"{B}  10.50 EUR")
    world.write("booked", *postings, autobook_id=_autobook_id("B"))

    text = world.review()

    assert len(world.under(text, "SHOP ONE")) == 2
    assert f"{HELD}: mark it s, or leave it at ?" in world.comments(text, "SHOP ONE")
    assert OTHER_SIDE not in world.comments(text, "SHOP ONE")  # no `a` books here
    world.refused(world.choose(text, "SHOP ONE", "by hand"), GONE)


# --- the FX-leg gate's result in force ------------------------------------------------------


def _guessed(world: Books, target: str, *booked: str) -> None:
    """SHOP ONE, which a rule that only proposes leads to ``target``, and as many entries
    that fit its line as there are narrations ``booked``."""
    world.rules(rule("shop", "SHOP", target) + "auto = false\n")
    for narration in booked:
        world.paid(narration)
    world.spent("SHOP ONE")


def _shows(world: Books, text: str, offer: str, *legs: tuple[str, str]) -> None:
    """The review gives SHOP ONE this offer, and its comment and its record name these legs
    that the gate holds, each an account and its result, and no other."""
    assert world.baseline(text, "SHOP ONE")["offer"] == offer
    said = "; ".join(f"{account} EUR: {result}" for account, result in legs)
    comments = [c for c in world.comments(text, "SHOP ONE") if c.startswith("#   FX gate:")]
    assert comments == ([f"#   FX gate: {said}"] if legs else [])
    recorded = [(account, "EUR", result) for account, result in legs]
    assert world.gate_result(text, "SHOP ONE") == recorded


def test_a_row_the_gate_no_longer_holds_is_offered_as_any_other(world: Books) -> None:
    """No leg is left for ``m`` to confirm: the entries are ordinary candidates again."""
    world.reopen(DEPOSIT, "")
    _guessed(world, DEPOSIT, "first", "second")
    queued = f"{UNKNOWN}; ambiguous match"
    assert world.row("SHOP ONE")["queue_reason"] == queued
    _shows(world, world.review(), "full", (DEPOSIT, UNKNOWN))
    world.reopen(DEPOSIT, "EUR")

    text = world.review()

    _shows(world, text, "no_chosen_match")
    # Staging's reason of the last `propose` stands.
    assert world.comments(text, "SHOP ONE") == ["#   rule shop", f"#   queued: {queued}"]
    for narration in ("first", "second"):
        world.refused(world.choose(text, "SHOP ONE", narration), NOT_OFFERED)
    assert world.accepted(world.mark(text, "SHOP ONE", "a")) == ""
    assert world.state("SHOP ONE") == ("approved", None, None, DEPOSIT)


def _ambiguous_shop(world: Books, target: str = DEPOSIT) -> None:
    """SHOP ONE with two entries that fit, and a proposal that the gate does not hold."""
    _guessed(world, target, "first", "second")
    row = world.row("SHOP ONE")
    assert (row["fx_gate"], row["queue_reason"]) == ("[]", "ambiguous match")
    _shows(world, world.review(), "no_chosen_match")


@pytest.mark.parametrize("stored", ["[]", None], ids=["held nothing", "never ran"])
def test_a_row_the_gate_now_holds_takes_m(world: Books, stored: str | None) -> None:
    """Also one that a version without the gate staged."""
    _ambiguous_shop(world)
    world.set("SHOP ONE", fx_gate=stored)
    world.reopen(DEPOSIT, "")

    text = world.review()

    _shows(world, text, "full", (DEPOSIT, UNKNOWN))
    confirms = world.m_on(text, "SHOP ONE", "first", "second")
    assert f"{OFFERED}{confirms}" in world.comments(text, "SHOP ONE")
    # The user saw the result, so `a` approves the account as it does after a `propose`.
    assert world.checked(world.mark(text, "SHOP ONE", "a")).code == 0
    world.accepted(world.choose(text, "SHOP ONE", "second"))
    entry = world.content_hash("second")
    assert world.state("SHOP ONE") == ("approved", entry, "chosen", None)


def _excluded_since(world: Books, change: str) -> tuple[str, str]:
    """Change the chart or the configuration so that the gate excludes an account: the
    account and the result."""
    match change:
        case "other currency":
            world.reopen(DEPOSIT, "GBP")
        case "closed too":
            world.entries.append(f"2026-01-04 close {DEPOSIT}\n")
            world.reopen(DEPOSIT, "GBP")
        case "configured with two":
            world.configure(A, B, M, currencies={B: ("EUR", "GBP"), M: ("EUR", "GBP")})
            return B, TWO
    return DEPOSIT, FX


EXCLUDING = ["other currency", "closed too", "configured with two"]


@pytest.mark.parametrize("change", EXCLUDING)
def test_a_into_an_account_the_gate_now_excludes_is_refused(world: Books, change: str) -> None:
    """Also where the account is closed since: `propose` has not queued the row for that,
    and the review shows what `decide` refuses it for."""
    _ambiguous_shop(world, B if change == "configured with two" else DEPOSIT)
    leg = _excluded_since(world, change)

    text = world.review()

    _shows(world, text, "full", leg)
    world.refused(world.mark(text, "SHOP ONE", "a"), EXCLUDED)
    world.accepted(world.choose(text, "SHOP ONE", "first"))
    entry = world.content_hash("first")
    assert world.state("SHOP ONE") == ("approved", entry, "chosen", None)


def test_a_rule_that_decides_is_offered_as_a_guess_until_propose(world: Books) -> None:
    """Only `propose` puts a row out of scope, for which no review lists it."""
    world.rules(rule("shop", "SHOP", DEPOSIT))
    world.paid("first")
    world.paid("second")
    world.spent("SHOP ONE")
    world.reopen(DEPOSIT, "GBP")

    text = world.review()

    _shows(world, text, "full", (DEPOSIT, FX))
    world.refused(world.mark(text, "SHOP ONE", "a"), EXCLUDED)
    world.propose_again()
    world.assert_out_of_scope("SHOP ONE")


def test_a_into_an_account_closed_since_is_refused_for_that(world: Books) -> None:
    """Its currency is only unknown, which the user may accept, but it takes no posting."""
    _ambiguous_shop(world)
    world.entries.append(f"2026-01-04 close {DEPOSIT}\n")
    world.reopen(DEPOSIT, "")

    text = world.review()

    _shows(world, text, "full", (DEPOSIT, UNKNOWN))
    world.refused(world.mark(text, "SHOP ONE", "a"), NOT_OPEN)


@pytest.mark.parametrize("change", ["no currency", *EXCLUDING])
def test_a_part_the_gate_now_holds_is_named(world: Books, change: str) -> None:
    target = B if change == "configured with two" else DEPOSIT
    world.rules(split_rule("shop", "SHOP", FOOD, target) + "auto = false\n")
    world.paid("first")
    world.paid("second")
    world.spent("SHOP ONE")
    row = world.row("SHOP ONE")
    assert (row["fx_gate"], row["queue_reason"]) == ("[]", "ambiguous match")
    assert row["proposed_splits"] is not None
    if change == "no currency":
        world.reopen(DEPOSIT, "")
        leg = (DEPOSIT, UNKNOWN)
    else:
        leg = _excluded_since(world, change)

    text = world.review()

    _shows(world, text, "full", leg)
    if change != "no currency":
        world.refused(world.mark(text, "SHOP ONE", "a"), EXCLUDED)
    world.accepted(world.choose(text, "SHOP ONE", "first"))
    assert world.state("SHOP ONE")[2] == "chosen"


@pytest.mark.parametrize("split", [False, True], ids=["an account", "a split"])
def test_a_matched_row_shows_the_gates_result_in_force(world: Books, split: bool) -> None:
    """C231: the configuration gives the account of the matched entry a second currency.
    `propose` writes no proposal on a matched row, so it is set with SQL."""
    world.write("by hand", f"{A}  -10.00 EUR", f"{B}  10.00 EUR")
    world.spent("SHOP ONE")
    row = world.row("SHOP ONE")
    assert (row["match_source"], row["fx_gate"]) == ("search", "[]")
    if split:
        world.set("SHOP ONE", proposed_splits=_split_in_staging((FOOD, 700), (B, 300)))
    else:
        world.set("SHOP ONE", proposed_account=B)
    _excluded_since(world, "configured with two")

    text = world.review()

    row_id = world.row_id(text, "SHOP ONE")
    assert shown(text)[row_id] == ("?", "(split)" if split else B)
    _shows(world, text, "full", (B, TWO))
    assert world.baseline(text, "SHOP ONE")["held_match"] is None
    account = f"another account on {row_id}.2" if split else "another account"
    confirms = world.m_on(text, "SHOP ONE", "by hand")
    assert world.comments(text, "SHOP ONE")[-1] == (
        f"{OFFERED}{confirms}; a needs {account} first and then at most queues this row"
    )
    saved = world.mark(text, "SHOP ONE", "a")
    world.refused(saved, EXCLUDED)
    typed = (
        world.type_part(saved, "SHOP ONE", 2, FUN)
        if split
        else world.mark(text, "SHOP ONE", "a", FUN)
    )
    assert KEPT in world.accepted(typed)
    assert world.state("SHOP ONE")[0] == "pending"


@pytest.mark.parametrize(
    ("currencies", "legs"),
    [("GBP", [(DEPOSIT, FX)]), ("", [(DEPOSIT, UNKNOWN)]), ("EUR", [])],
    ids=["unchanged", "no currency since", "the line's since"],
)
def test_a_row_without_a_proposal_is_gated_on_its_stored_legs(
    world: Books, currencies: str, legs: list[tuple[str, str]]
) -> None:
    """Validation discarded the destination, and the legs are all staging keeps of it."""
    world.reopen(DEPOSIT, "GBP")
    _guessed(world, DEPOSIT, "first", "second")
    row = world.row("SHOP ONE")
    assert (row["proposed_account"], row["proposed_splits"]) == (None, None)
    assert json.loads(row["fx_gate"])
    world.reopen(DEPOSIT, currencies)

    text = world.review()

    _shows(world, text, "full" if legs else "no_chosen_match", *legs)
    choice = world.choose(text, "SHOP ONE", "first")
    if legs:
        world.accepted(choice)
    else:
        world.refused(choice, NOT_OFFERED)


def _put(world: Books, states: str) -> None:
    """DEPOSIT, or B and DEPOSIT, is each "open" or "closed" on the day of the line, and its
    ``open`` names the currency given or "none", or the configuration lists "two" for B. Or
    DEPOSIT is "gone" from the ledger."""
    listed: dict[str, tuple[str, ...]] = {M: ("EUR", "GBP")}
    world.entries = [entry for entry in world.entries if " close " not in entry]
    parts = states.split(", ")
    for account, state in zip((B, DEPOSIT)[-len(parts) :], parts, strict=True):
        condition, _, currency = state.partition(" ")
        if condition == "closed":
            world.entries.append(f"2026-01-04 close {account}\n")
        if currency == "two":
            listed[account] = ("EUR", "GBP")
        named = {"two": "EUR", "none": ""}.get(currency, currency)
        world.opens[account] = None if condition == "gone" else named
    world.configure(A, B, M, currencies=listed)
    world.write_ledger()


def _keep(world: Books, states: str, *, earlier: bool = False) -> None:
    """SHOP ONE with two entries that fit and an edit that `decide` kept, into DEPOSIT or a
    split between B and DEPOSIT, proposed once these are in the ``states``. ``earlier``: as a
    version staged it that did not record which accounts were not open."""
    _ambiguous_shop(world, FOOD)
    text = world.review()
    typed = (
        world.write_split(text, "SHOP ONE", ("7,00", B), ("3,00", DEPOSIT))
        if "," in states
        else world.mark(text, "SHOP ONE", "a", DEPOSIT)
    )
    assert KEPT in world.accepted(typed)
    _put(world, states)
    world.propose_again()
    row = world.row("SHOP ONE")
    assert "account-not-open" in row["queue_reason"].split("; ")
    if earlier:
        staging = importlib.import_module("autobook.staging")
        held = staging.load_fx_gate(row["fx_gate"])
        world.set("SHOP ONE", fx_gate=staging.dump_fx_gate(held))


@pytest.mark.parametrize("earlier", [False, True], ids=["as staged now", "before an upgrade"])
@pytest.mark.parametrize(
    ("states", "legs"),
    [
        ("closed GBP", []),
        ("closed two, closed GBP", []),
        ("closed two, gone", []),
        ("closed two, open none", [(DEPOSIT, UNKNOWN)]),
        ("closed two, open GBP", [(DEPOSIT, FX)]),
    ],
)
def test_a_kept_edit_into_an_account_not_open_is_reviewed_as_proposed(
    world: Books, states: str, legs: list[tuple[str, str]], earlier: bool
) -> None:
    """`propose` queues the row for such an account instead of having the gate judge it.
    Without a change since, the review names no leg there either, and `decide`, which judges
    the account, leaves the row."""
    _keep(world, states, earlier=earlier)

    text = world.review()

    _shows(world, text, "full" if legs else "no_chosen_match", *legs)
    assert LEFT in world.accepted(world.mark(text, "SHOP ONE", "a"))
    before = world.row("SHOP ONE")
    world.propose_again()
    assert world.row("SHOP ONE")["revision"] == before["revision"]
    assert world.review().splitlines()[1:] == text.splitlines()[1:]


@pytest.mark.parametrize(
    ("states", "since", "legs"),
    [
        # A part closed only since, beside one that was closed already.
        ("closed EUR, open EUR", "closed EUR, closed GBP", [(DEPOSIT, FX)]),
        ("closed two, open EUR", "closed two, closed GBP", [(DEPOSIT, FX), (B, TWO)]),
        ("closed two, open GBP", "closed two, closed GBP", [(DEPOSIT, FX), (B, TWO)]),
        # A part that was open at the time.
        ("closed EUR, open EUR", "closed EUR, open GBP", [(DEPOSIT, FX)]),
        ("closed two, open EUR", "closed two, open GBP", [(DEPOSIT, FX), (B, TWO)]),
        ("closed two, open none", "closed two, open EUR", [(B, TWO)]),
        ("closed two, open GBP", "closed two, gone", [(B, TWO)]),
        # An account that was not open: open again, or of another currency.
        ("closed GBP", "open GBP", [(DEPOSIT, FX)]),
        ("gone", "open GBP", [(DEPOSIT, FX)]),
        ("closed EUR", "closed GBP", [(DEPOSIT, FX)]),
        ("closed GBP", "closed none", [(DEPOSIT, UNKNOWN)]),
        ("closed GBP", "closed EUR", []),
    ],
)
def test_a_kept_edit_is_judged_whole_once_anything_of_it_changes(
    world: Books, states: str, since: str, legs: list[tuple[str, str]]
) -> None:
    """Also in the accounts that were not open at the time, so that `decide`, which judges
    every account, finds the same result and refuses what it excludes."""
    _keep(world, states)
    _put(world, since)

    text = world.review()

    _shows(world, text, "full" if legs else "no_chosen_match", *legs)
    excluded = any(result != UNKNOWN for _, result in legs)
    world.refused(world.mark(text, "SHOP ONE", "a"), EXCLUDED if excluded else NOT_OPEN)
    choice = world.choose(text, "SHOP ONE", "first")
    if legs:
        world.accepted(choice)
    else:
        world.refused(choice, NOT_OFFERED)


@pytest.mark.parametrize(
    ("states", "since", "legs"),
    [
        ("closed GBP", "open GBP", [(DEPOSIT, FX)]),
        ("closed two, open EUR", "closed two, open GBP", [(DEPOSIT, FX), (B, TWO)]),
        ("closed two, open GBP", "closed two, closed GBP", [(DEPOSIT, FX), (B, TWO)]),
        # The known limit.
        ("closed EUR, open EUR", "closed EUR, closed GBP", []),
        ("closed EUR", "closed GBP", []),
    ],
)
def test_a_change_is_noticed_before_the_first_propose_after_an_upgrade(
    world: Books, states: str, since: str, legs: list[tuple[str, str]]
) -> None:
    """But for the last two. Nothing in staging tells an account that is closed only since, or
    closed with another currency only since, from one that `propose` found so, whose review
    must not change. Nothing is approved there either."""
    _keep(world, states, earlier=True)
    _put(world, since)

    text = world.review()

    _shows(world, text, "full" if legs else "no_chosen_match", *legs)
    unchanged = world.mark(text, "SHOP ONE", "a")
    if legs:
        world.refused(unchanged, EXCLUDED)
    else:
        assert LEFT in world.accepted(unchanged)
        assert world.state("SHOP ONE")[0] == "pending"


@pytest.mark.parametrize("earlier", [False, True], ids=["another currency", "an upgrade"])
def test_a_propose_that_holds_the_same_legs_leaves_a_review_valid(
    world: Books, earlier: bool
) -> None:
    """What the gate would say of an account that is not open is recorded, but no review binds
    to it. With a new revision, `decide` would refuse the file with all its decisions."""
    _keep(world, "closed EUR", earlier=earlier)
    before = world.row("SHOP ONE")
    text = world.review()
    if not earlier:
        _put(world, "closed GBP")

    world.propose_again()

    assert world.row("SHOP ONE") | {"fx_gate": None} == before | {"fx_gate": None}
    assert KEPT in world.accepted(world.mark(text, "SHOP ONE", "a", INCOME))


def test_a_stored_result_that_cannot_be_read_counts_as_another(world: Books) -> None:
    world.spent("SHOP ONE")
    before = world.row("SHOP ONE")
    world.set("SHOP ONE", fx_gate="[")

    world.propose_again()

    assert world.row("SHOP ONE") == before | {"revision": before["revision"] + 1}


@pytest.mark.parametrize(
    ("stored", "currencies", "passed"),
    [("[]", "EUR", True), ("[]", "GBP", False), (None, "EUR", None)],
    ids=["holds nothing", "holds the row", "never ran"],
)
def test_the_mark_goes_by_the_gates_result_in_force(
    world: Books,
    monkeypatch: pytest.MonkeyPatch,
    stored: str | None,
    currencies: str,
    passed: bool | None,
) -> None:
    """No review marks a row ``a`` yet, since staging records no batch, rule or ambiguity gate
    (#46). So the row is taken as the command gives it to the renderer, and those are added."""
    world.rules(rule("shop", "SHOP", DEPOSIT))
    world.spent("SHOP ONE")
    assert world.row("SHOP ONE")["disposition"] == "create"
    world.set("SHOP ONE", fx_gate=stored)
    world.reopen(DEPOSIT, currencies)
    review_file = importlib.import_module("autobook.pipeline.review_file")
    write = review_file.write_review_file
    rows: list[Any] = []

    def written(review_id: str, given: Sequence[Any]) -> Any:
        rows.extend(given)
        return write(review_id, given)

    monkeypatch.setattr(review_file, "write_review_file", written)

    world.review()

    (row,) = rows
    assert row.gates.fx_leg is passed
    gates = replace(row.gates, batch=True, auto=True, unambiguous=True)
    assert review_file.may_premark(replace(row, gates=gates)) is (passed is True)


def test_one_entry_the_gate_no_longer_keeps_apart_waits_for_propose(world: Books) -> None:
    """``match_held`` still bars ``a``, and the gate holds nothing that ``m`` could confirm."""
    world.reopen(DEPOSIT, "")
    _guessed(world, DEPOSIT, "by hand")
    row = world.row("SHOP ONE")
    assert (row["match_held"], row["queue_reason"]) == (1, UNKNOWN)
    world.reopen(DEPOSIT, "EUR")

    text = world.review()

    _shows(world, text, "no_chosen_match")
    assert world.comments(text, "SHOP ONE") == [
        "#   rule shop",
        f"#   queued: {UNKNOWN}",
        f"{HELD}: run `autobook propose`, which searches the ledger for this line again, and"
        " review again",
    ]
    world.refused(world.choose(text, "SHOP ONE", "by hand"), NOT_OFFERED)
    world.refused(world.mark(text, "SHOP ONE", "a"), TO_CONFIRM)
    world.propose_again()
    row = world.row("SHOP ONE")
    entry = world.content_hash("by hand")
    assert (row["disposition"], row["matched_entry"]) == ("match_existing", entry)


def test_one_entry_of_a_source_not_configured_is_sent_to_the_configuration(
    world: Books,
) -> None:
    """`propose` searches for no line of such a source, so running it alone does not help."""
    several: dict[str, tuple[str, ...]] = {M: ("EUR", "GBP")}
    world.reopen(DEPOSIT, "")
    _guessed(world, DEPOSIT, "by hand")
    assert world.row("SHOP ONE")["match_held"] == 1
    world.reopen(DEPOSIT, "EUR")
    world.configure(B, M, currencies=several)

    text = world.review()

    _shows(world, text, "no_chosen_match")
    assert world.comments(text, "SHOP ONE")[-1] == (
        f"{HELD}: to confirm the entry, configure the source account again, run"
        " `autobook propose` and review again"
    )
    world.refused(world.choose(text, "SHOP ONE", "by hand"), NOT_OFFERED)
    world.refused(world.mark(text, "SHOP ONE", "a"), TO_CONFIRM)

    # As the comment says.
    world.configure(A, B, M, currencies=several)
    world.propose_again()
    assert world.row("SHOP ONE")["matched_entry"] == world.content_hash("by hand")


def test_one_entry_that_is_itself_only_offered_still_takes_m(world: Books) -> None:
    """The gate no longer holds the row, but the entry moves an account it would hold."""
    world.reopen(DEPOSIT, "")
    _guessed(world, DEPOSIT)
    world.write("by hand", f"{A}  -10.00 EUR", f"{M}  10.00 EUR")
    world.propose_again()
    assert world.row("SHOP ONE")["match_held"] == 1
    world.reopen(DEPOSIT, "EUR")

    text = world.review()

    _shows(world, text, "fx_confirmation")
    confirms = world.m_on(text, "SHOP ONE", "by hand")
    assert world.comments(text, "SHOP ONE")[-1] == (
        f"{HELD}: {confirms}; else mark it s, or leave it at ?"
    )
    world.accepted(world.choose(text, "SHOP ONE", "by hand"))


def test_one_entry_the_gate_no_longer_holds_of_a_source_not_configured(world: Books) -> None:
    """The row has no leg of its own, only the entry moves an account the gate would hold."""
    world.spent("SHOP ONE")
    world.configure(B, M, currencies={M: ("EUR", "GBP")})
    world.write("by hand", f"{A}  -10.00 EUR", f"{M}  10.00 EUR")
    world.propose_again()
    row = world.row("SHOP ONE")
    assert (row["fx_gate"], row["match_held"]) == ("[]", 1)
    text = world.review()
    confirms = world.m_on(text, "SHOP ONE", "by hand")
    assert f"{HELD}: {confirms}; else mark it s, or leave it at ?" in world.comments(
        text, "SHOP ONE"
    )
    world.configure(B, M, currencies={M: ("EUR",)})

    text = world.review()

    assert world.comments(text, "SHOP ONE")[-1] == (
        f"{HELD}: to confirm the entry, configure the source account again, run"
        " `autobook propose` and review again"
    )
    world.refused(world.choose(text, "SHOP ONE", "by hand"), NOT_OFFERED)


def test_a_row_the_gate_still_holds_is_not_sent_to_propose(world: Books) -> None:
    """Its one entry is gone since, so no line takes ``m``, but the leg is still there."""
    world.reopen(DEPOSIT, "")
    _guessed(world, DEPOSIT, "by hand")
    assert world.row("SHOP ONE")["match_held"] == 1
    world.delete(0)

    text = world.review()

    assert world.gate_result(text, "SHOP ONE") == [(DEPOSIT, "EUR", UNKNOWN)]
    told = [c for c in world.comments(text, "SHOP ONE") if c.startswith(HELD)]
    assert told == [f"{HELD}: mark it s, or leave it at ?"]


# --- 10. an account typed over ---------------------------------------------------------------


def test_an_account_that_was_not_searched_keeps_the_edit_and_says_so(world: Books) -> None:
    world.write("arrived", f"{B}  10.00 EUR", f"{INCOME}  -10.00 EUR")
    world.spent("GROCER ONE", "GROCER TWO", "TOSAVE ONE")
    text = world.review()
    assert world.line(text, "TOSAVE ONE", "arrived")  # it was searched in B, not in DEPOSIT
    typed = {"GROCER ONE": B, "TOSAVE ONE": DEPOSIT}
    saved = world.mark(text, "GROCER TWO", "a")
    for memo, account in typed.items():
        saved = world.mark(saved, memo, "a", account)

    said = world.accepted(saved)

    assert sorted(said.splitlines()) == sorted(
        f"note: row {world.row_id(text, memo)}: {KEPT}; the edit changes what is searched for"
        " the row, so run `autobook propose` and review it again"
        for memo in typed
    )
    for memo, account in typed.items():
        row = world.row(memo)
        assert (row["status"], row["approved_account"]) == ("pending", None)
        assert json.loads(row["human_correction"])["saved"] == account.split(":")
        assert world.approvals(memo) == {}
    assert world.state("GROCER TWO") == ("approved", None, None, FOOD)


def test_an_expense_typed_over_is_an_approved_create(world: Books) -> None:
    world.spent("GROCER ONE")
    text = world.review()

    world.accepted(world.mark(text, "GROCER ONE", "a", FUN))

    assert world.state("GROCER ONE") == ("approved", None, None, FUN)
    assert world.approvals("GROCER ONE") == {text.split()[2]: CREATE}


# --- 11. one approval at most ----------------------------------------------------------------


@pytest.mark.parametrize("mark", ["?", "s"])
def test_at_most_one_review_holds_an_approval(world: Books, mark: str) -> None:
    world.paid("by hand")
    world.spent("SHOP ONE")
    entry = world.content_hash("by hand")
    first, second = world.review(), world.review()

    world.accepted(world.mark(first, "SHOP ONE", "a"))
    world.accepted(world.mark(second, "SHOP ONE", "a"))

    assert world.approvals("SHOP ONE") == {second.split()[2]: _match(entry)}

    world.accepted(world.mark(second, "SHOP ONE", mark))

    assert world.approvals("SHOP ONE") == {}


@pytest.mark.parametrize("end", ["typed over", "source closed"])
def test_an_a_that_only_queues_the_row_ends_its_approval(world: Books, end: str) -> None:
    world.spent("GROCER ONE")
    text = world.review()
    world.accepted(world.mark(text, "GROCER ONE", "a"))
    assert world.approvals("GROCER ONE") == {text.split()[2]: CREATE}

    if end == "typed over":
        world.accepted(world.mark(text, "GROCER ONE", "a", B))
    else:
        world.entries.append(f"2026-01-02 close {A}\n")
        world.write_ledger()
        assert "queued" in world.accepted(world.mark(text, "GROCER ONE", "a"))

    assert world.state("GROCER ONE") == ("pending", None, None, None)
    assert world.approvals("GROCER ONE") == {}


# --- 12. a recorded match seen again ---------------------------------------------------------


def _seen_again(world: Books, copies: int, *, beside: bool = False) -> str:
    """SHOP ONE approved with a chosen match on an entry there are ``copies`` of, and a
    review of the approved row, which only the renderer writes. ``beside``: the entry has an
    ``autobook-id``, one like it without an ID shares its line, and there is a SHOP TWO."""
    if beside:
        world.paid("by hand", M)
    number = world.paid("by hand", M, _autobook_id("A") if beside else None)
    for _ in range(copies - 1):
        world.copy(number)
    world.spent("SHOP ONE", *(["SHOP TWO"] if beside else []), source=M)
    entry = world.content_hash_of_all("by hand")
    chosen = _autobook_id("A") if beside else entry
    world.set("SHOP ONE", status="approved", matched_entry=chosen, match_source="chosen")

    review_file = importlib.import_module("autobook.pipeline.review_file")
    staging = importlib.import_module("autobook.staging")
    found: tuple[Any, ...] = (review_file.Entry(chosen, entry, copies),)
    if beside:
        found = (*found, review_file.Entry(entry, entry))
    row = review_file.ReviewRow(
        proposal_id=world.proposal("SHOP ONE"),
        date=datetime.date(2026, 1, 5),
        amount=-1000,
        currency="EUR",
        source_account=M,
        description="",
        status="approved",
        multi_currency=True,
        match=review_file.Match(chosen, "chosen"),
        candidates=(
            review_file.Candidate("m", DAY, found, -1000, "EUR", FOOD, narration="by hand"),
        ),
        screens=(
            review_file.Screen("exact", M, found),
            review_file.Screen("transfer", M),
        ),
    )
    review = review_file.write_review_file(staging.new_ulid(), [row])
    revision = world.row("SHOP ONE")["revision"]
    store = staging.open_store()
    try:
        with store.transaction():
            store.record_review(
                review.review_id,
                {
                    row.proposal_id: {
                        "row_id": review.row_ids[row.proposal_id],
                        "revision": revision,
                    }
                },
                review.gate_results,
                review.baselines,
            )
    finally:
        store.close()
    return str(review.text)


@pytest.mark.parametrize("copies", [1, 2], ids=["pre-marked m", "held match"])
def test_a_match_seen_again_keeps_it_while_the_ledger_fits(world: Books, copies: int) -> None:
    text = _seen_again(world, copies)
    ((line_id, cells),) = world.under(text, "SHOP ONE").items()
    assert cells[0] == ("m" if copies == 1 else "-")
    entry = world.row("SHOP ONE")["matched_entry"]

    world.accepted(text)

    assert world.state("SHOP ONE") == ("approved", entry, "chosen", None)
    assert world.approvals("SHOP ONE") == {text.split()[2]: _match(entry)}
    if copies == 1:  # the `m` cleared gives the match up (C26)
        world.accepted(_mark(text, line_id, "-"))
        assert world.state("SHOP ONE") == ("pending", None, None, None)
        assert world.approvals("SHOP ONE") == {}


def test_a_held_match_stands_beside_a_like_entry_another_row_claims(world: Books) -> None:
    """The other row claims the entry without an ID, by its hash: no claim on this one."""
    text = _seen_again(world, 1, beside=True)
    entry = world.content_hash_of_all("by hand")
    world.set("SHOP TWO", status="approved", matched_entry=entry, match_source="chosen")

    world.accepted(text)

    assert world.state("SHOP ONE") == ("approved", _autobook_id("A"), "chosen", None)
    assert world.approvals("SHOP ONE") == {text.split()[2]: _match(_autobook_id("A"), entry)}


@pytest.mark.parametrize("again", [False, True], ids=["first", "after the whole file"])
def test_a_held_match_is_approved_again_without_its_row(world: Books, again: bool) -> None:
    """C32: the row left out keeps the match, and the approval that goes with it."""
    text = _seen_again(world, 2)
    entry = world.row("SHOP ONE")["matched_entry"]
    if again:
        world.accepted(text)

    world.accepted(_without_rows(text))

    assert world.state("SHOP ONE") == ("approved", entry, "chosen", None)
    assert world.approvals("SHOP ONE") == {text.split()[2]: _match(entry)}


def test_a_held_match_given_up_since_does_not_come_back_without_its_row(world: Books) -> None:
    """C205: the later decision stands, though the row left out says to keep the match."""
    text = _seen_again(world, 2)
    world.accepted(world.mark(text, "SHOP ONE", "s"))

    world.refused(_without_rows(text), "the row no longer holds the match the review showed")

    assert world.state("SHOP ONE")[0] == "skipped"


def test_a_held_match_is_refused_once_a_copy_of_its_entry_was_edited(world: Books) -> None:
    """The ledger still holds the ID as often as the review counted."""
    text = _seen_again(world, 2, beside=True)
    postings = (f"{M}  -10.00 EUR", f"{FOOD}  10.00 EUR")
    world.edit(2, "edited", *postings, autobook_id=_autobook_id("A"))

    world.refused(text, CHANGED)


def test_a_pre_marked_match_is_withdrawn_without_its_row(world: Books) -> None:
    text = _seen_again(world, 1)

    world.accepted(_without_rows(text))

    assert world.state("SHOP ONE") == ("pending", None, None, None)
    assert world.approvals("SHOP ONE") == {}


@pytest.mark.parametrize("copies", [1, 2], ids=["pre-marked m", "held match"])
@pytest.mark.parametrize("change", ["copied", "deleted"])
def test_a_match_seen_again_is_refused_once_the_ledger_no_longer_fits(
    world: Books, copies: int, change: str
) -> None:
    text = _seen_again(world, copies)
    if change == "copied":
        world.copy(0)
    else:
        for number in range(copies):
            world.delete(number)

    world.refused(text, GONE if change == "copied" else LOST)


# --- 13. a row whose screens found nothing -----------------------------------------------


def test_a_row_with_nothing_found_is_written_as_before(world: Books) -> None:
    world.spent("GROCER ONE", "SHOP ONE")
    world.spent("SHOP TWO", source=M)
    text = world.review()
    review_file = importlib.import_module("autobook.pipeline.review_file")
    staging = importlib.import_module("autobook.staging")
    store = staging.open_store()
    try:
        rows = [review_file._from_staging(p) for p in staging.pending_queue(store)]
    finally:
        store.close()

    bare = review_file.write_review_file(text.split()[2], rows)

    assert text.splitlines()[1:] == bare.text.splitlines()[1:]


def test_a_line_of_zero_is_shown_and_decided_like_any_other(world: Books) -> None:
    """No entry moves an account by nothing, so it has no search; the sets it is approved
    over are empty."""
    world.proposed(world.lines(A, ("NOTICE", 0, 5), ("GROCER ONE", -1000, 5)))

    text = world.review()

    assert set(shown(text)) == {world.row_id(text, m) for m in ("NOTICE", "GROCER ONE")}
    record = world.baseline(text, "NOTICE")
    assert _shown(record, "exact") == _shown(record, "transfer") == {A: []}
    world.accepted(world.mark(text, "NOTICE", "a", FUN))
    assert world.state("NOTICE") == ("approved", None, None, FUN)
    assert world.approvals("NOTICE") == {text.split()[2]: CREATE}


# --- 14. what `review-file` reads ------------------------------------------------------------


@pytest.mark.parametrize("configured", [True, False])
def test_an_empty_queue_is_nothing_to_review(world: Books, configured: bool) -> None:
    if not configured:
        world.config.unlink()

    result = world.run("review-file")

    assert (result.code, result.out) == (1, "")
    assert "nothing to review" in result.err


@pytest.mark.parametrize("broken", ["ledger", "no configuration"])
def test_with_a_pending_row_the_ledger_has_to_load(world: Books, broken: str) -> None:
    world.spent("GROCER ONE")
    if broken == "ledger":
        world.ledger.write_text("not a directive\n", encoding="utf-8")
    else:
        world.config.unlink()
    before = world.snapshot()

    result = world.run("review-file")

    assert (result.code, result.out) == (2, ""), result.err
    for quoted in ("GROCER", "10.00", "10,00", A, FOOD):
        assert quoted not in result.err
    assert world.snapshot() == before


def test_what_a_ledger_plugin_writes_stays_out_of_the_review_file(
    world: Books, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The command loads the ledger, which runs its plugins, and its standard output is the
    file that the user saves: here that of a process of its own."""
    world.paid("by hand")
    world.spent("SHOP ONE")
    (world.root / "noisy_plugin.py").write_text(NOISY, encoding="utf-8")
    monkeypatch.syspath_prepend(world.root)
    world.entries.append('plugin "noisy_plugin"\n')
    world.write_ledger()
    run = "from autobook.cli import main; raise SystemExit(main())"

    done = subprocess.run(  # noqa: S603 - this interpreter and our own arguments
        [sys.executable, "-c", run, "review-file"],
        env=dict(os.environ, PYTHONPATH=os.pathsep.join(path for path in sys.path if path)),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )

    assert done.returncode == 0, done.stderr
    assert "GEHEIM written" in done.stderr
    assert "GEHEIM printed" in done.stderr
    assert done.stdout.startswith("# autobook-review ")
    assert "GEHEIM" not in done.stdout
    world.accepted(world.mark(done.stdout, "SHOP ONE", "a"))
    assert world.state("SHOP ONE")[:1] == ("approved",)


@pytest.mark.parametrize("command", ["review-file", "decide"])
def test_a_ledger_that_cannot_be_searched_records_nothing(world: Books, command: str) -> None:
    """It loads, but an entry moves an account by a sum of more digits than the reader adds
    exactly."""
    world.paid("by hand")
    world.spent("SHOP ONE")
    text = world.mark(world.review(), "SHOP ONE", "a")
    wide = "1" + "0" * 110
    world.write("GEHEIM", f"{A}  {wide} EUR", f"{FOOD}  -{wide} EUR", f"{A}  -1.00 EUR", FOOD)

    if command == "decide":
        world.refused(text, "the ledger cannot be searched", code=2)
        return
    before = world.snapshot()
    result = world.run("review-file")

    assert (result.code, result.out) == (2, "")
    assert "the ledger cannot be searched" in result.err
    assert "GEHEIM" not in result.err
    assert world.snapshot() == before


# --- a review of an earlier version ----------------------------------------------------------


@pytest.mark.parametrize("record", ["{}", None], ids=["empty", "none"])
def test_a_review_that_recorded_no_searches_is_decided_as_before(
    world: Books, record: str | None
) -> None:
    """It binds an approval to nothing, and may leave rows out like any other."""
    world.spent("GROCER ONE", "GROCER TWO")
    text = world.review()
    later = world.review()
    review_id = text.split()[2]
    world.sql("UPDATE reviews SET baselines = ? WHERE review_id = ?", record, review_id)
    other = world.row_id(text, "GROCER TWO")
    lines = [line for line in text.splitlines(keepends=True) if not line.startswith(other)]

    world.accepted(world.mark("".join(lines), "GROCER ONE", "a", B))

    assert world.state("GROCER ONE") == ("approved", None, None, B)
    assert world.state("GROCER TWO") == ("pending", None, None, None)
    assert world.approvals("GROCER ONE") == {}
    world.accepted(world.mark(later, "GROCER ONE", "a"))
    assert world.approvals("GROCER ONE") == {later.split()[2]: CREATE}


def test_a_lost_match_does_not_refuse_an_edit_that_books_nothing(world: Books) -> None:
    """G4 judges a create with Edited `no`. Where the review recorded no searches, an account
    whose currency is unknown is all that makes it `yes`."""
    number = world.paid("by hand")
    world.spent("SHOP ONE")
    entry = world.row("SHOP ONE")["matched_entry"]
    world.delete(number)
    text = world.before_searches(world.review())  # with no line of the entry
    world.reopen(DEPOSIT, "")
    world.refused(world.mark(text, "SHOP ONE", "a", B), LOST)

    said = world.accepted(world.mark(text, "SHOP ONE", "a", DEPOSIT))

    assert KEPT in said
    assert world.state("SHOP ONE") == ("pending", entry, "search", None)


# --- an amount of many digits ----------------------------------------------------------------


def _huge(world: Books, number: str) -> None:
    """An entry that fits SHOP ONE and moves ``number`` GBP between two other accounts."""
    postings = (f"{A}  -10.00 EUR", f"{FOOD}  10.00 EUR")
    pounds = (f"{FUN}  {number} GBP", f"{NEW}  -({number}) GBP")
    world.write("huge", *postings, *pounds)


def _power(zeros: int) -> str:
    """1 with so many ``zeros``: no number that long can be written in a ledger, but a
    product of shorter ones can."""
    hundreds, rest = divmod(zeros, 100)
    return " * ".join(["1" + "0" * 100] * hundreds + ["1" + "0" * rest])


@pytest.mark.parametrize(
    ("number", "digits", "recorded"),
    [
        ("1" + "0" * 110, 111, {"amount_cents": 10**112}),
        ("0." + "0" * 110 + "1", 112, {"units": "0." + "0" * 110 + "1"}),
        # Of 640 digits in cents, and of one more.
        (_power(637), 638, {"amount_cents": 10**639}),
        (_power(638), 639, {"units": "1" + "0" * 638 + ".00"}),
        (_power(5000), 5001, {"units": "1" + "0" * 5000 + ".00"}),
    ],
    ids=["written out", "decimals", "cents", "over the integers", "over Python's limit"],
)
def test_a_posting_of_many_digits_is_shown_like_any_other(
    world: Books, number: str, digits: int, recorded: dict[str, Any]
) -> None:
    _huge(world, number)
    world.spent("SHOP ONE", "GROCER TWO")

    text = world.review()

    assert set(shown(text)) >= {world.row_id(text, m) for m in ("SHOP ONE", "GROCER TWO")}
    ((line_id, _),) = world.under(text, "SHOP ONE").items()
    (posting,) = [line for line in text.splitlines() if line.startswith(f"{line_id}.2 ")]
    amount = posting.split()[2]
    assert len(re.sub(r",00$|,", "", amount)) == digits
    (line,) = world.baseline(text, "SHOP ONE")["lines"]
    assert line["postings"][2] == {"account": FUN.split(":"), "currency": "GBP", **recorded}

    # The file is taken back, and the amount is still read-only.
    world.accepted(text)
    altered = posting.replace(f" {amount} ", f" {amount.replace('1', '2')} ")
    differs = "the amount or currency differs from the review"
    world.refused(text.replace(posting, altered), differs)
    world.accepted(_mark(text, line_id, "m"))
    assert world.state("SHOP ONE")[0] == "approved"


def test_an_entry_the_file_cannot_show_is_named_as_the_cause(world: Books) -> None:
    """Written out, its amount is longer than a line of the file can be."""
    _huge(world, _power(9000))
    world.spent("SHOP ONE")
    before = world.snapshot()

    result = world.run("review-file")

    assert (result.code, result.out) == (2, "")
    proposal = world.proposal("SHOP ONE")
    assert (
        f"an entry of the ledger that may belong to the staged row {proposal} cannot be shown"
        in result.err
    )
    assert "huge" not in result.err
    assert world.snapshot() == before
