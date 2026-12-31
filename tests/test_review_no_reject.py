"""``x`` is no decision on a bank line (Ralphovi/autobook#303).

Proposal 0005 section 11.2: every line of a statement ends in the ledger, so no answer to
the review file is final without a booking or a match. ``decide`` refuses a file with ``x``,
``review-file`` writes none, and a store upgrade turns the rows an earlier ``x`` left
``rejected`` into ``skipped`` ones, which the next ``propose`` returns to the review. The
commands run over the synthetic worlds of ``test_decide`` and ``test_propose_again``.

Nothing of Autobook is imported at module scope or in a fixture: a missing name must fail a
test, not the collection.
"""

from __future__ import annotations

import importlib
import itertools
import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.test_decide import (
    BY_RULE,
    CHECKING,
    CLEARING,
    FOOD,
    FUN,
    NO_CREATE,
    World,
    _edit,
    _id,
    _number,
)
from tests.test_decide import _candidate as candidate
from tests.test_decide import _facts as facts_of
from tests.test_decide import _fp as fp
from tests.test_decide import _held_back as held_back
from tests.test_decide import _record as record_typed
from tests.test_decide import _screen as screen
from tests.test_decide import _typed_row as typed_row
from tests.test_propose_again import Again
from tests.test_propose_correlate import A
from tests.test_propose_typed_over import FEES, X

# The one text of the refusal. `s` is not legal on every row, so the text does not claim it.
NO_REJECT = "`x` is no decision on a bank line: leave `?`, or mark `s` where the row takes it"

STATUSES = ("pending", "approved", "skipped", "rejected", "applied", "unverified")
# The offers under which a row takes `s`, but for an `applied` row.
TAKE_S = ("full", "fx_confirmation", "no_chosen_match", "no_create_multi")
# Every offer a recorded review can hold: `orphan` and `evidence_only` are withdrawn.
OFFERS = (*TAKE_S, "no_create", "orphan", "evidence_only")
# The proposal ID of a first side whose entry a second side is matched to.
CREATED = "AB-" + "0" * 25 + "C"


@pytest.fixture(autouse=True)
def descriptor_1_restored() -> Iterator[None]:
    """The commands leave descriptor 1 on standard error; put it back."""
    saved = os.dup(1)
    try:
        yield
    finally:
        os.dup2(saved, 1)
        os.close(saved)


@pytest.fixture
def world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> World:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    return World(tmp_path, capsys)


@pytest.fixture
def books(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Again:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return Again(tmp_path, capsys)


def _review_under(
    world: World, offer: str, *, lines: bool = False, rule: bool = True
) -> tuple[str, str]:
    """One row under ``offer`` in a recorded review: its proposal ID and the file. A row
    that no create is offered for is rule-excluded or, without ``rule``, FX-held; with
    ``lines`` it shows a candidate and an entry of its settlement evidence."""
    review_file = importlib.import_module("autobook.pipeline.review_file")
    fields: dict[str, Any] = {"destination": FOOD}
    stored: dict[str, Any] = {"proposed_account": FOOD}
    if offer == "full":
        # A line of a multi-currency source. The empty screen makes the review record the row,
        # and so its offer.
        fields.update(multi_currency=True, screens=(screen(),))
    elif offer == "fx_confirmation":
        line = candidate("cc", fx_offered=True)
        fields.update(candidates=(line,), screens=(screen(line),))
    elif offer in ("no_create", "no_create_multi"):
        stored, fields = held_back(rule=rule)
        fields["multi_currency"] = offer == "no_create_multi"
        if lines:
            match, evidence = candidate("cc"), candidate("ee", kind="e")
            fields.update(
                deferring_evidence=True,
                candidates=(match, evidence),
                screens=(screen(match), screen(evidence, name="settlement")),
            )
    elif offer == "orphan":
        fields.update(orphaned=True, match=review_file.Match(fp("0d"), "chosen"))
        stored.update(matched_entry=fp("0d"), match_source="chosen")
    proposal = world.stage(**stored)
    text = world.record(typed_row(proposal, **fields))
    if offer == "evidence_only":
        # No renderer writes it any more; a review recorded before the change holds it.
        (review,) = world.sql("SELECT review_id, baselines FROM reviews")
        old: dict[str, object] = {
            "offer": offer,
            "held_match": None,
            "orphaned_claim": None,
            "lines": [],
            "shown": {},
            "approved": None,
            "unrelated": None,
        }
        world.sql(
            "UPDATE reviews SET baselines = ? WHERE review_id = ?",
            json.dumps({proposal: old}),
            review["review_id"],
        )
    else:
        *_, review = world.sql("SELECT baselines FROM reviews ORDER BY review_id")
        recorded = json.loads(review["baselines"]).get(proposal, {})
        assert recorded.get("offer", "no_chosen_match") == offer
    return proposal, text


def _above(text: str, line_id: str) -> list[str]:
    """The comment lines directly above the line ``line_id``, from the top."""
    before = text.splitlines()[2 : _number(text, line_id) - 1]
    comments = list(itertools.takewhile(lambda line: line.startswith("#"), before[::-1]))
    return comments[::-1]


# --- C1: `decide` refuses `x`, and its advice holds ----------------------------------------


@pytest.mark.parametrize("status", STATUSES)
@pytest.mark.parametrize("offer", OFFERS)
def test_x_is_refused_and_the_advice_of_the_refusal_holds(
    world: World, offer: str, status: str
) -> None:
    proposal, text = _review_under(world, offer)
    approved = FOOD if status in ("approved", "applied", "unverified") else None
    state = {"status": status, "approved_account": approved}
    world.update(proposal, **state)
    row_id = _id(text, proposal)
    saved = _edit(text, row_id, status="x")

    err = world.refused(saved)  # exit 5, the store byte-identical, nothing quoted

    line = _number(saved, row_id)
    assert err == f"error: review file line {line}: {NO_REJECT}; nothing was recorded\n"
    before = world.row(proposal)

    # `?` is accepted everywhere.
    code, err = world.decide(text)
    assert code == 0, err

    # `s` where the row takes it.
    world.update(proposal, **{key: before[key] for key in before if key != "proposal_id"})
    skipped = _edit(text, row_id, status="s")
    if offer in TAKE_S and status != "applied":
        code, err = world.decide(skipped)
        assert code == 0, err
    else:
        world.refused(skipped)


def test_one_x_refuses_the_whole_file(world: World) -> None:
    approved = world.stage(proposed_account=FOOD)
    other = world.stage(post_date="2026-07-15", proposed_account=FOOD)
    text = world.review()
    saved = _edit(text, _id(text, approved), status="a")
    saved = _edit(saved, _id(text, other), status="x", account=FUN)

    assert NO_REJECT in world.refused(saved)
    assert NO_REJECT in world.refused(saved.replace("\n\n", "\n"))


def _refusal(parser: Any, saved: str, facts: Any) -> str | None:
    """The fixed reason the parser refuses the file with, or ``None``."""
    try:
        parser.parse_review_file(saved.encode(), facts)
    except parser.ReviewFileError as exc:
        return str(exc.reason)
    return None


@pytest.mark.parametrize("offer", OFFERS)
def test_each_offer_keeps_its_other_statuses(world: World, offer: str) -> None:
    """C4: without `x`, a `pending` row takes what it took before."""
    parser = importlib.import_module("autobook.pipeline.review_parser")
    expected = {"?"}
    if offer in TAKE_S:
        expected.add("s")
    if offer in ("full", "fx_confirmation", "no_chosen_match"):
        expected.add("a")
    # A row that takes no create is rule-excluded, and then FX-held.
    no_create = offer in ("no_create", "no_create_multi")
    for rule in (True, False) if no_create else (True,):
        proposal, text = _review_under(world, offer, lines=True, rule=rule)
        row_id = _id(text, proposal)
        if no_create:
            assert _above(text, row_id) == ([BY_RULE] if rule else []) + [NO_CREATE]
        accepted = set()
        for status in ("a", "?", "s"):
            saved = _edit(text, row_id, status=status)
            reason = _refusal(parser, saved, facts_of(world, saved))
            if reason is None:
                accepted.add(status)
            else:
                assert reason == "the review did not offer this status for the row"
        assert accepted == expected
        if not rule:
            # The specification's C94: such a row takes `u` on its line, but no line twice.
            line = f"{row_id}.mcc0000000000"
            judged = _edit(text, line, status="u")
            assert _refusal(parser, judged, facts_of(world, judged)) is None
            (written,) = [each for each in text.split("\n") if each.startswith(f"{line} ")]
            twice = judged.replace(f"\n{line} ", f"\n{written}\n{line} ")
            assert _refusal(parser, twice, facts_of(world, twice)) == "the ID occurs twice"


def test_the_orphan_refusal_names_no_x(world: World) -> None:
    parser = importlib.import_module("autobook.pipeline.review_parser")
    proposal, text = _review_under(world, "orphan")
    skip = parser.Decision(proposal, "skip", 3)

    with pytest.raises(parser.ReviewFileError) as refused:
        record_typed(world, facts_of(world, text), skip)

    assert refused.value.reason == "an orphaned row takes only `m`"


def test_an_edit_on_an_unverified_row_is_refused(world: World) -> None:
    proposal = world.stage(proposed_account=FOOD)
    text = world.review()
    world.update(proposal, status="unverified", approved_account=FOOD)

    err = world.refused(_edit(text, _id(text, proposal), account=FUN))

    assert "an unverified row takes no edit" in err
    assert "`x`" not in err


@pytest.mark.parametrize("offer", [*TAKE_S, "no_create"])
def test_an_approved_row_gives_up_the_entry_an_undo_would_remove(
    world: World, offer: str
) -> None:
    """Proposal 0005 section 10.5: with `s`, or where no `s` is offered, without its `m`."""
    ledger = world.root / "ledger.beancount"
    ledger.write_text(
        ledger.read_text(encoding="utf-8")
        + f'2026-07-14 * "first side"\n  autobook-id: "{CREATED}"\n'
        f"  {CHECKING}  -42.90 EUR\n  {FOOD}  42.90 EUR\n",
        encoding="utf-8",
    )
    proposal, text = _review_under(world, offer)
    world.update(proposal, status="approved", matched_entry=CREATED, match_source="chosen")
    skipped = _edit(text, _id(text, proposal), status="s")
    if offer == "no_create":
        world.refused(skipped)

    # `text`, written before the match was chosen, marks the row `?` and shows no `m`.
    assert world.decide(skipped if offer in TAKE_S else text) == (0, "")

    row = world.row(proposal)
    assert row["status"] == ("skipped" if offer in TAKE_S else "pending")
    assert (row["matched_entry"], row["match_source"]) == (None, None)


def _first_side(*, copy: bool) -> str:
    """The entry a first side created, and an identical one written by hand."""
    entry = """2026-07-14 * "first side"{id}
  {source}  -42.90 EUR
  {to}  42.90 EUR
"""
    created = entry.format(id=f'\n  autobook-id: "{CREATED}"', source=CHECKING, to=FOOD)
    return created + (entry.format(id="", source=CHECKING, to=FOOD) if copy else "")


def _reviewed(world: World, proposal: str, opened: str, offer: str, *, copy: bool) -> str:
    """A review of the row of :func:`_staged_under` as staging holds it, over a ledger with
    the first side's entry: the file. Its candidate line has the identities and the
    fingerprint of the loaded entries."""
    reader = importlib.import_module("autobook.book.reader")
    identity = importlib.import_module("autobook.book.identity")
    review_file = importlib.import_module("autobook.pipeline.review_file")
    ledger = world.root / "ledger.beancount"
    ledger.write_text(opened + _first_side(copy=copy), encoding="utf-8")
    entries, errors, _ = reader.load(ledger)
    assert not errors
    hashes = [identity.content_hash(e) for e in entries if hasattr(e, "postings")]
    assert len(hashes) == (2 if copy else 1)
    (same,) = set(hashes)  # the copy cannot be told from the entry Autobook wrote

    shown = [review_file.Entry(CREATED, same, 1)]
    if copy:
        shown.append(review_file.Entry(same, same, 1))
    line = candidate(
        "1c", entries=tuple(shown), account=FOOD, fx_offered=offer == "fx_confirmation"
    )
    row = world.row(proposal)
    match = None
    if row["matched_entry"] is not None:
        match = review_file.Match(row["matched_entry"], row["match_source"])
    fields: dict[str, Any] = {"destination": row["proposed_account"]}
    if offer == "full":
        fields.update(trade_queued=True, clearing_destination=CLEARING)
    elif offer.startswith("no_create"):
        _, fields = held_back(rule=True)
    assert (row["proposed_account"], row["rule_id"]) == (
        fields["destination"],
        fields.get("rule_id"),
    )
    return world.record(
        typed_row(
            proposal,
            status=row["status"],
            match=match,
            candidates=(line,),
            screens=(screen(line),),
            multi_currency=offer == "no_create_multi",
            **fields,
        )
    )


def _staged_under(world: World, offer: str) -> str:
    """A row for ``offer``: a trade line for ``full``, and a rule-excluded one where that
    offers no create."""
    if offer.startswith("no_create"):
        return world.stage(**held_back(rule=True)[0])
    if offer == "full":
        world.sql(
            "INSERT INTO clearing_accounts (account, source_account, currency, state)"
            " VALUES (?, ?, 'EUR', 'active')",
            CLEARING,
            CHECKING,
        )
        return world.stage(proposed_account=CLEARING)
    return world.stage(disposition="create", proposed_account=FOOD)


def _state(world: World, proposal: str) -> tuple[Any, ...]:
    row = world.row(proposal)
    return row["status"], row["matched_entry"], row["match_source"]


def _line_with(text: str, mark: str) -> str | None:
    """The ID of the one candidate line marked ``mark``, or none."""
    marked = [line.split()[0] for line in text.splitlines() if line.split()[1:2] == [mark]]
    assert len(marked) <= 1
    return marked[0] if marked else None


def _recorded(world: World, proposal: str) -> list[dict[str, Any]]:
    """What each review records of the row, the oldest first."""
    reviews = world.sql("SELECT baselines FROM reviews ORDER BY review_id")
    return [json.loads(review["baselines"])[proposal] for review in reviews]


def test_a_copy_hides_the_m_that_gives_the_entry_of_a_no_create_row_up(world: World) -> None:
    """Proposal 0005 section 10.5, for the row that takes no `s`, here a rule-excluded one:
    while the ledger holds an identical entry, no mark releases the claim that blocks the
    undo."""
    opened = (world.root / "ledger.beancount").read_text(encoding="utf-8")
    proposal = _staged_under(world, "no_create")
    text = _reviewed(world, proposal, opened, "no_create", copy=False)
    assert _above(text, _id(text, proposal)) == [BY_RULE, NO_CREATE]
    line = _line_with(text, "-")
    assert line is not None
    assert world.decide(_edit(text, line, status="m")) == (0, "")
    chosen = ("approved", CREATED, "chosen")
    assert _state(world, proposal) == chosen
    assert world.row(proposal)["approved_account"] is None  # nothing is created

    held = _reviewed(world, proposal, opened, "no_create", copy=True)
    assert _line_with(held, "m") is None
    line = _line_with(held, "-")
    assert line is not None
    assert _above(held, line) == ["#   2 identical entries"]
    kept = (
        "#   match kept, not marked: an identical entry shares its line; to withdraw the "
        "match, remove the copy and review again"
    )
    assert _above(held, _id(held, proposal)) == [BY_RULE, kept, NO_CREATE]
    record = _recorded(world, proposal)[-1]
    ((created, _),) = [shown["entries"] for shown in record["lines"]]
    assert (created["identity"], created["count"]) == (CREATED, 1)
    assert (record["offer"], record["held_match"]) == (
        "no_create",
        {
            "line": None,
            "match_source": "chosen",
            "entry": CREATED,
            "fingerprint": created["fingerprint"],
            "count": 1,
        },
    )
    assert world.decide(held) == (0, "")
    assert _state(world, proposal) == chosen
    for status in ("s", "a"):
        world.refused(_edit(held, _id(held, proposal), status=status))
    world.refused(_edit(held, line, status="m"))
    assert _state(world, proposal) == chosen

    # The way out: remove the copy, take a new review, clear the `m` it marks.
    again = _reviewed(world, proposal, opened, "no_create", copy=False)
    marked = _line_with(again, "m")
    assert marked is not None
    assert "match kept, not marked" not in again
    assert world.decide(_edit(again, marked, status="-")) == (0, "")
    assert _state(world, proposal) == ("pending", None, None)
    assert [record["approved"] for record in _recorded(world, proposal)] == [None] * 3
    # The `m` that this review marked chooses the match no second time.
    assert "the row no longer holds the match the review showed" in world.refused(again)


@pytest.mark.parametrize("copy", [False, True])
@pytest.mark.parametrize("offer", TAKE_S)
def test_s_gives_the_entry_up_with_the_m_cleared_or_hidden(
    world: World, offer: str, copy: bool
) -> None:
    """The same for a row that takes `s`: a copy does not stop it, and the `m` that the
    review marks does not go with it."""
    opened = (world.root / "ledger.beancount").read_text(encoding="utf-8")
    proposal = _staged_under(world, offer)
    if offer == "no_chosen_match":  # which takes no `m`, so the match is set by hand
        world.update(proposal, status="approved", matched_entry=CREATED, match_source="chosen")
    else:
        first = _reviewed(world, proposal, opened, offer, copy=False)
        line = _line_with(first, "-")
        assert line is not None
        assert world.decide(_edit(first, line, status="m")) == (0, "")
    assert _state(world, proposal) == ("approved", CREATED, "chosen")
    text = _reviewed(world, proposal, opened, offer, copy=copy)
    marked = _line_with(text, "m")
    assert (marked is None) == copy

    skipped = _edit(text, _id(text, proposal), status="s")
    if marked is not None:
        world.refused(skipped)
        skipped = _edit(skipped, marked, status="-")
    assert world.decide(skipped) == (0, "")

    assert _state(world, proposal) == ("skipped", None, None)


@pytest.mark.parametrize("offer", [*TAKE_S, "no_create"])
def test_the_comment_of_an_unverified_row_names_the_one_way_to_give_its_match_up(
    world: World, offer: str
) -> None:
    """The comment of the specification's C190, and of C212 on a trade line, with the status
    set by hand until a run can leave it (#38). The way out that an `approved` row's comment
    names, to remove the copy, to review again and to clear the `m`, is accepted here and
    changes nothing."""
    opened = (world.root / "ledger.beancount").read_text(encoding="utf-8")
    proposal = _staged_under(world, offer)
    world.update(proposal, status="unverified", matched_entry=CREATED, match_source="chosen")
    kept = _state(world, proposal)

    shared = _reviewed(world, proposal, opened, offer, copy=True)

    said = [line for line in shared.splitlines() if "match kept" in line]
    assert said == [
        "#   match kept, not marked: an identical entry shares its line; no mark in a review "
        "gives the match up, only `autobook resolve --reject` does"
    ]
    # It holds for every mark, on the row's line and on the one the two entries share.
    row_id, line = _id(shared, proposal), _line_with(shared, "-")
    assert line is not None
    for marked_id, status in ((row_id, "a"), (row_id, "s"), (line, "m"), (line, "u")):
        code, _ = world.decide(_edit(shared, marked_id, status=status))
        assert code == (0 if status == "s" and offer in TAKE_S else 5)
        assert _state(world, proposal) == kept

    alone = _reviewed(world, proposal, opened, offer, copy=False)
    assert "match kept" not in alone
    # The specification (R4) wants no `m` under such a row; the review still marks one.
    marked = _line_with(alone, "m")
    cleared = alone if marked is None else _edit(alone, marked, status="-")
    assert world.decide(cleared) == (0, "")
    assert _state(world, proposal) == kept == ("unverified", CREATED, "chosen")


# --- C2: `review-file` writes no `x` -------------------------------------------------------


def test_the_comment_of_a_held_match_names_no_x(world: World) -> None:
    review_file = importlib.import_module("autobook.pipeline.review_file")
    proposal = world.stage(proposed_account=FOOD)
    line = candidate("3b", count=2)
    text = world.record(
        typed_row(
            proposal,
            status="approved",
            destination=FOOD,
            match=review_file.Match(fp("3b"), "chosen"),
            candidates=(line,),
            screens=(screen(line),),
        )
    )

    assert (
        "#   match kept, not marked: an identical entry shares its line; "
        "to withdraw the match, remove the copy and review again\n"
    ) in text
    assert "x rejects" not in text


def test_the_renderer_refuses_a_rejected_row(world: World) -> None:
    """Without the evidence-only offer such a row would be offered `a`."""
    review_file = importlib.import_module("autobook.pipeline.review_file")
    staging = importlib.import_module("autobook.staging")
    line = candidate("cc", unrelated=True)
    row = typed_row(
        world.stage(),
        status="rejected",
        destination=FOOD,
        candidates=(line,),
        screens=(screen(line),),
    )

    with pytest.raises(ValueError, match="rejected"):
        review_file.write_review_file(staging.new_ulid(), [row])


def test_a_rejected_row_is_in_no_review_whatever_its_candidates(books: Again) -> None:
    """The specification's C244, with the status set by hand until `resolve --reject` is
    built (#38): neither the entry left in the ledger nor an unrelated one of the same
    amount brings the row back, also after the next `propose`."""
    books.start(("GROCER TWO", -700, 11))
    proposal, listed = books.proposal(X), books.proposal("GROCER TWO")
    books.book(10, (A, -1000), (FOOD, 1000), autobook_id=proposal)
    books.book(11, (A, -1000), (FEES, 1000), narration="unrelated")
    # Both entries are candidates of the row: a review that lists it shows them.
    assert books.review().count(f"\n{proposal[-6:]}.m") == 2
    books.set(X, status="rejected")
    rejected = books.row(X)

    for _ in range(2):
        text = books.review()
        assert listed[-6:] in text
        assert proposal[-6:] not in text
        (review,) = books.sql("SELECT * FROM reviews WHERE review_id = ?", text.split()[2])
        assert listed in json.dumps(review)
        assert proposal not in json.dumps(review)
        books.again()

    assert books.row(X) == rejected


# --- C3: the rows an earlier `x` left ------------------------------------------------------


def _version(world: World) -> int:
    return int(world.sql("PRAGMA user_version")[0]["user_version"])


def _old_store(world: World) -> dict[str, dict[str, Any]]:
    """A store of version 6 with rows in every status, those ``rejected`` with and without
    a match; each row as it is, by name."""
    correction = json.dumps(
        {"proposed": FOOD.split(":"), "saved": FUN.split(":"), "kept_edit": FUN.split(":")}
    )
    rows: dict[str, dict[str, Any]] = {
        "plain": {"status": "rejected", "human_correction": correction, "revision": 3},
        "chosen": {"status": "rejected", "matched_entry": fp("aa"), "match_source": "chosen"},
        "search": {"status": "rejected", "matched_entry": fp("bb"), "match_source": "search"},
    }
    for status in STATUSES:
        if status != "rejected":
            rows[status] = {
                "status": status,
                "matched_entry": fp(f"c{len(rows)}"),
                "match_source": "chosen",
            }
    ids = {
        name: world.stage(post_date=f"2026-07-{n:02d}", proposed_account=FOOD, **values)
        for n, (name, values) in enumerate(rows.items(), 1)
    }
    world.sql("PRAGMA user_version = 6")
    return {name: world.row(proposal) for name, proposal in ids.items()}


def _upgraded(before: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """What the upgrade leaves of :func:`_old_store`'s rows: only those ``rejected`` change."""
    after = {name: dict(row) for name, row in before.items()}
    for name in ("plain", "chosen", "search"):
        after[name]["status"] = "skipped"
    after["chosen"].update(matched_entry=None, match_source=None)
    return after


def _rows(world: World, before: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {name: world.row(row["proposal_id"]) for name, row in before.items()}


def test_opening_an_older_store_makes_its_rejected_rows_skipped_once(world: World) -> None:
    staging = importlib.import_module("autobook.staging")
    before = _old_store(world)

    staging.open_store().close()

    assert _rows(world, before) == _upgraded(before)
    assert _version(world) == 7
    # A row `resolve --reject` leaves `rejected` later stays so: the step runs once.
    world.update(before["plain"]["proposal_id"], status="rejected")
    digest = world.digest()
    staging.open_store().close()
    assert world.digest() == digest


def test_review_file_upgrades_the_store_it_opens(world: World) -> None:
    before = _old_store(world)

    world.review()

    assert _rows(world, before) == _upgraded(before)


def _upgrade_and_abandon(store: Any) -> None:
    with store.transaction():
        store.upgrade()
        raise RuntimeError("nothing recorded")


def test_an_upgrade_inside_a_callers_transaction_goes_with_it(world: World) -> None:
    """`rules accept` upgrades in the transaction of its own record."""
    staging = importlib.import_module("autobook.staging")
    before = _old_store(world)
    store = staging.open_as_is()
    try:
        with pytest.raises(RuntimeError, match="nothing recorded"):
            _upgrade_and_abandon(store)
        assert (_rows(world, before), _version(world)) == (before, 6)
        with store.transaction():
            store.upgrade()
    finally:
        store.close()

    assert (_rows(world, before), _version(world)) == (_upgraded(before), 7)


def test_decide_upgrades_nothing(world: World) -> None:
    rejected = world.stage(proposed_account=FOOD)
    listed = world.stage(post_date="2026-07-15", proposed_account=FOOD)
    text = world.review()
    world.update(rejected, status="rejected")
    world.sql("PRAGMA user_version = 6")

    assert NO_REJECT in world.refused(_edit(text, _id(text, rejected), status="x"))
    assert world.decide(_edit(text, _id(text, listed), status="a")) == (0, "")

    assert world.row(rejected)["status"] == "rejected"
    assert _version(world) == 6


def test_the_next_propose_returns_an_upgraded_row_to_the_review(books: Again) -> None:
    books.start()
    books.skip()
    books.sql("UPDATE proposals SET status = 'rejected' WHERE raw_memo = ?", X)
    books.sql("PRAGMA user_version = 6")
    rejected = books.row(X)

    # Not `books.again()`: that asserts `propose` changes no decided row, and the upgrade
    # does, this once.
    again = books.run(
        "propose", "--config", str(books.config), str(books.root / "statement-1.ofx")
    )

    assert again.code == 0, again.err
    books.assert_returned(rejected)
    assert rejected["proposal_id"][-6:] in books.review()
