"""Every case of the review-file specification, part by part, and what covers each part.

The cases are those of *Conformance* in ``docs/design/specs/review-file/v1.md``;
``test_review_file_cases.py`` keeps this list and that table together. A part is one file of
the case with what has to come of it, or a few files that a test takes in turn, under a short
label that names each outcome. So a test of one part does not cover the case, and every part
has either the tests that cover it (``module.py::name``, under ``tests/``) or the one reason
why none does:

- :class:`Unbuilt`: it needs something that is not built; the issue that builds it. The
  comparison names each part that may say so.
- :class:`Defect`: the code contradicts the case; one sentence, and the issue. The
  comparison names each of these parts too, with its defect.
- :class:`Untested`: left over by the limit of 60 parts written when the list was made. A
  part that the code was found to contradict is a :class:`Defect` instead.

A test is named only after it was read against the part. It has to drive what the part is
about, that is a row of the same kind (FX-held, rule-excluded, a trade line, a line of a
multi-currency source) in the same state, under the same offer where the outcome depends on
it, the same mark and the same change of the ledger, and to assert each outcome the label
names. A test of the same rule from another state or on another kind of row is no cover: the
part is ``untested`` then, or it is two parts, one of them ``untested``. Nor is a case ID in a
test: ``C1`` to ``C4`` in ``test_review_no_reject.py`` are that module's own labels. A claim is
not named apart from the row's ``status`` and ``matched_entry``, which it is read from
(``Store.claims``). The approval is: it is ``approved`` in the review record, and `approved`
alone is the row's status.

Where no command makes a row's state yet, its test sets it by hand in staging or hands the row
to the renderer, and the part counts as covered. That is so for every row that offers no
create. The command lists none (*Open questions*, question 41), and ``propose`` queues each
line of a multi-currency source, also one that a rule excludes.
"""

from __future__ import annotations

from typing import NamedTuple

NO_ISSUE = "no issue"
TO_FILE = "to file"


class Unbuilt(NamedTuple):
    issue: str  # "#38", or NO_ISSUE for the previous split, which has none


class Defect(NamedTuple):
    sentence: str
    issue: str = TO_FILE


class Untested(NamedTuple):
    pass


Cover = tuple[str, ...] | Unbuilt | Defect | Untested


def _in(module: str, *names: str) -> tuple[str, ...]:
    return tuple(f"{module}.py::{name}" for name in names)


def td(*names: str) -> tuple[str, ...]:
    return _in("test_decide", *names)


def tc(*names: str) -> tuple[str, ...]:
    return _in("test_review_candidates", *names)


def tf(*names: str) -> tuple[str, ...]:
    return _in("test_review_file", *names)


def tr(*names: str) -> tuple[str, ...]:
    return _in("test_review_refusals", *names)


def tn(*names: str) -> tuple[str, ...]:
    return _in("test_review_no_reject", *names)


def tg(*names: str) -> tuple[str, ...]:
    return _in("test_fx_gate", *names)


def ex(*names: str) -> tuple[str, ...]:
    return _in("test_review_file_examples", *names)


X = Untested()
WRITER = Unbuilt("#38")  # apply, resolve, the journal, the writer lock, booked postings
JUDGEMENT = Unbuilt("#127")  # a recorded `u`, the settlement screen, the trade screens
VERSION_GATE = Unbuilt("#46")
DOC_HINT = Unbuilt("#41")
PREVIOUS_SPLIT = Unbuilt(NO_ISSUE)

PRE_MARK = Defect(
    "`review-file` marks `m` on the `chosen` match of an `unverified` row, where R4 writes"
    " no `m` under such a row."
)
REASSERT = Defect(
    "`decide` refuses an `m` on an `unverified` row's `chosen` match as no longer held,"
    " although G2 accepts it on an `unverified` row."
)
NEVER_LOOKED_UP = Defect(
    "`decide` refuses every `m` on an `unverified` row's `chosen` match before G2 looks at the"
    " entry, so G2's refusal of an edited one is never made."
)
PENDING_SKIP = Defect(
    "`s` on a `pending` row whose `chosen` match is lost leaves the match on the row, where"
    " G4 has it cleared."
)
COPY_HELD = Defect(
    "For an `unverified` row whose `chosen` match has a copy, `review-file` records the held"
    " form in `held_match`, where R3 has `null`, so it writes no `u` under the row, and"
    " `decide` refuses the file as written."
)
TRADE_COMMENT = Defect(
    "Above a trade line shown with `(none)`, `review-file` says that `a` needs an account,"
    " where R4 has it say that the row cannot be created as shown."
)
TRADE_NONE = Defect(
    "On a trade line shown with `(none)`, `decide` takes an account typed over it, where a"
    " trade line's account is fixed."
)
STORED_GATE = Defect(
    "`review-file` shows the FX-leg gate's result that `propose` stored, not the one in force,"
    " so its `a` is left out with exit 0, where C231 has the result shown and exit 5."
)

# Tests that cover several parts.
ABORTS = td("test_a_file_that_does_not_parse_aborts_with_its_line_number")
WRITTEN_ABORTS = td("test_a_split_the_user_writes_that_breaks_a_rule_aborts")
ABUSES = td("test_the_parsers_abuse_cases_abort_and_record_nothing")
CANDIDATE_LINES = td(
    "test_candidate_lines_and_the_approved_set_parse_as_the_specification_says"
)
STAGING_ONLY = td("test_a_decision_on_an_unverified_row_is_staging_only")
NOT_CURRENT = td("test_a_file_that_is_not_of_a_current_review_exits_3")
CHOSEN_RECORDED = td("test_an_m_is_recorded_as_a_chosen_match")
TRADE_MATCH = td("test_an_automatic_trade_match_is_confirmed_or_overridden")
EDITED_LINE = tc("test_an_edited_candidate_line_is_refused")
MATCHED_ENTRY = tc("test_the_matched_entry_stands_under_its_row_and_a_confirms_it")
CONVERSION_LINES = tc("test_the_two_lines_of_a_conversion_each_take_its_entry")
DESTINATION = tc("test_an_entry_found_only_in_the_destination_is_an_e_line")
OTHER_AMOUNT = tc("test_an_entry_of_another_amount_is_an_e_line_that_a_creates_over")
OWN_POSTINGS = tc("test_an_entry_that_one_account_does_not_tell_shows_its_postings")
TWO_DESTINATIONS = tc("test_an_entry_that_two_destination_searches_find_names_both")
IDENTICAL = tc("test_identical_entries_share_a_line_that_takes_no_m")
AMBIGUOUS = tc("test_an_ambiguous_line_takes_no_m")
CONVERSION = tc("test_m_is_offered_for_a_conversion_that_the_reason_tells_of")
HELD_LEG = tc("test_m_confirms_the_entry_of_a_row_the_fx_gate_holds")
HAS_A_COPY = tc("test_a_match_with_a_copy_is_said_not_to_be_confirmed_by_a")
NOT_OFFERED = tc("test_a_is_refused_over_a_match_that_is_not_offered")
RELEASED = tc("test_two_m_on_one_entry_are_refused_and_a_released_claim_is_free")
CHANGED_SINCE = tc("test_a_match_is_refused_once_its_entry_changed")
SEEN_AGAIN = tc("test_a_match_seen_again_keeps_it_while_the_ledger_fits")
LOST_GIVEN_UP = tc("test_a_lost_match_is_given_up_before_the_row_is_approved")
M_CONFIRMS = tc("test_m_confirms_an_offered_match")
NAMED_ALONE = tc("test_an_offered_match_is_named_and_no_entry_beside_it")
UNOFFERED_LINE = tc("test_the_exception_needs_every_m_line_of_the_match_offered")
EACH_OFFER = tf("test_each_offer_and_what_the_review_records_for_it")
SPECIAL_ROWS = tf("test_candidate_lines_and_comments_of_the_special_rows")
NEVER_MARKED = tf("test_a_row_that_failed_a_gate_is_never_pre_marked")
PRE_MARKED = tf("test_m_is_pre_marked_only_for_a_recorded_chosen_or_rebound_match")
UNITS = tf("test_units_and_a_split_amount_are_written_as_the_specification_says")
COMMAND = tf("test_the_command_writes_the_pending_queue_and_records_the_review")
GOLDEN = tf("test_a_typed_batch_renders_the_golden_file")
KEEPS = tn("test_each_offer_keeps_its_other_statuses")
X_REFUSED = tn("test_x_is_refused_and_the_advice_of_the_refusal_holds")
COPY_HIDES = tn("test_a_copy_hides_the_m_that_gives_the_entry_of_a_no_create_row_up")
GIVEN_UP_BY_S = tn("test_s_gives_the_entry_up_with_the_m_cleared_or_hidden")
HELD_UNVERIFIED = tn(
    "test_the_comment_of_an_unverified_row_names_the_one_way_to_give_its_match_up"
)
REJECTED_ROW = tn("test_a_rejected_row_is_in_no_review_whatever_its_candidates")
RESULT_CHANGED = tg("test_a_row_whose_result_changed_since_the_review_is_left_as_it_was")
NONE_SHOWN = tr("test_c371_the_comment_asks_for_an_account_where_the_column_shows_none")
STILL_OFFERED = tr("test_c238_a_beside_an_entry_still_only_offered_is_a_create")
ROW_PLACEHOLDER = tr("test_c360_a_row_whose_account_reads_as_a_placeholder_shows_none")
PART_PLACEHOLDER = tr("test_c361_a_part_whose_account_reads_as_a_placeholder_shows_none")
SHOWN_PLACEHOLDER = tr(
    "test_c372_a_review_that_shows_the_placeholder_name_itself_is_still_read"
)


CASES: dict[str, dict[str, Cover]] = {
    "C1": {
        "the EUR and the GBP row: `approved`, each a `chosen` match on it": CONVERSION_LINES,
    },
    "C2": {
        "two `m` on one entry in one account and currency: exit 5": td(
            "test_two_m_on_one_entry_in_one_account_and_currency_abort"
        )
        + RELEASED,
    },
    "C3": {
        "`m` on a row line: exit 5": ABORTS,
        "the same beside candidate lines left `-`": X,
    },
    "C4": {
        "an unknown line added, every known one kept: exit 5": X,
    },
    "C5": {
        "the date edited: exit 5": EDITED_LINE,
        "the amount edited: exit 5": EDITED_LINE,
        "the account edited: exit 5": EDITED_LINE,
        "the currency edited: exit 5": X,
    },
    "C6": {
        "`a` on an automatic trade match: read as a confirm of it": TRADE_MATCH,
        "it is recorded with `match_source` `search`": TRADE_MATCH,
    },
    "C7": {
        "`u` on the proposed line: read as a create": TRADE_MATCH,
        "the create recorded, `matched_entry` cleared": JUDGEMENT,
    },
    "C8": {"`s` with `u` on the proposed match's line: exit 5": X},
    "C9": {
        "`-` on the proposed match's line, though a judgement covers it": SPECIAL_ROWS,
        "`a` on that row: a `search` match, no create": X,
    },
    "C10": {
        "one line of kind `m` for an entry both searches find": X,
        "`lines` holds it once, `shown` in both screens": X,
    },
    "C11": {"the amount column holds the movement in the row's currency": X},
    "C13": {
        "F1 again: exit 3": X,
        "F6 written: offer `full`, `held_match` null, R's line": X,
        "F6 with `?` or `s`, or without the row: unchanged": ex(
            "test_c45_an_unverified_create_is_reapproved"
        ),
        "F6 with `a`: the create approved again, still `unverified`": ex(
            "test_c45_an_unverified_create_is_reapproved"
        ),
        "F6 with `m` on R: exit 5": ex("test_c13_an_unverified_create_takes_no_m"),
    },
    "C14": {
        "the file of the create again: nothing changes": ex(
            "test_c14_an_applied_match_takes_its_own_file_again"
        ),
        "the file of the two matches, also after the edits: nothing changes": ex(
            "test_c14_an_applied_match_takes_its_own_file_again"
        ),
        "an account typed over, `s`, `m` on R: exit 5": ex(
            "test_c14_an_applied_row_takes_no_other_decision"
        ),
    },
    "C16": {"two identical entries: one line, with the number 2": IDENTICAL},
    "C17": {
        "`m` on that line of a trade line: exit 5": td("test_identical_entries_take_no_m"),
    },
    "C18": {
        "the offer `no_create_multi`": EACH_OFFER + KEEPS,
        "the no-create comment directly above the row": SPECIAL_ROWS + KEEPS,
        "one candidate line with the number 2": SPECIAL_ROWS + IDENTICAL,
        "its `entries`: two identities of one fingerprint, `count` 1 each": X,
    },
    "C19": {
        "`m` on a line of two identities: exit 5": IDENTICAL,
        "the same where the offer is `no_create_multi`": X,
    },
    "C20": {"`m` on that line, where the offer `full` allows `m`: exit 5": X},
    "C21": {
        "`a` beside an entry found only in the destination: an approved create": DESTINATION,
        "that entry is in `shown.exact` under the destination": DESTINATION,
        "the same where settlement evidence gives the row the offer `full`": X,
    },
    "C22": {
        "`a` on a trade line without a candidate: `approved`": td(
            "test_the_unchanged_file_those_aborts_start_from_is_accepted"
        ),
        "the approval: a create over an empty `shown.exact`": X,
    },
    "C23": {"the same row at `?`: `approved` is null": X},
    "C24": {
        "the row `?`, `m` on the matched line, `-` on the other": SPECIAL_ROWS,
        "`held_match` names that line with `chosen`": PRE_MARKED + EACH_OFFER,
        "the offer of that row is `full`": EACH_OFFER,
        "the `pending` row: both lines `-`, `held_match` null": X,
    },
    "C25": {
        "the row keeps its match, approved in F7's record": SEEN_AGAIN,
        "the approval in F1's record is null then": X,
    },
    "C26": {
        "the `m` cleared: `pending`, the match cleared": SEEN_AGAIN,
        "no approval is left": SEEN_AGAIN,
    },
    "C27": {
        "the EUR row: `?`, `m` on the line, `held_match` `chosen`": SPECIAL_ROWS + EACH_OFFER,
        "the GBP row: the same": X,
    },
    "C28": {
        "a row keeps its match, approved in the new record": SEEN_AGAIN,
        "the two rows of the conversion in one file": X,
    },
    "C32": {
        "written: one line with the number 2, `-`, the row `?`": SPECIAL_ROWS,
        "the comment names the removal of the copy": SPECIAL_ROWS,
        "`held_match` holds the entry with `count` 2 and no line": EACH_OFFER,
        "the offer is `full`": EACH_OFFER,
        "as written: the match kept, approved in F10's record": SEEN_AGAIN,
        "without the row: the same": tc("test_a_held_match_is_approved_again_without_its_row"),
        "with `u` on the line: exit 5": X,
        "`apply` queues the row while the copy exists": WRITER,
    },
    "C33": {
        "a `search` match: its line `-`, `held_match` names it": PRE_MARKED,
        "an `applied` row: its line `-`, `held_match` null": PRE_MARKED,
    },
    "C34": {
        "the first review with `m`: `approved`, a `chosen` match": COPY_HIDES,
        "G pre-marks that `m`": COPY_HIDES,
        "G has the offer `no_create` again, and `-` on the other two lines": X,
        "G without the `m`, `u` on N: withdrawn, N judged": JUDGEMENT,
        "G as written then: exit 5": COPY_HIDES,
        "the first review's `m` again: a `chosen` match again": X,
        "N is still judged after it": JUDGEMENT,
        "H written: that `m` again, `-` on N's line although it is judged": X,
        "H as written: the approval unchanged": X,
        "H as written: the judgement unchanged": JUDGEMENT,
        "H with its `m` cleared: the match withdrawn": COPY_HIDES,
        "H with its `m` cleared: the judgement kept": JUDGEMENT,
        "J written: no `m`, and `u` on N's line": X,
        "J with that `u` cleared: the judgement ended": JUDGEMENT,
    },
    "C36": {"`u` on an FX-held row: recorded, the status unchanged": JUDGEMENT},
    "C39": {"a second copy of the judged entry: one line, `-`": JUDGEMENT},
    "C44": {
        "as written, a create: nothing recorded": STAGING_ONLY,
        "as written, a `search` match: nothing recorded": X,
        "as written, a `chosen` match: nothing recorded": PRE_MARK,
    },
    "C45": {
        "`m` on X: the `chosen` match approved again": REASSERT,
        "`a` on the create: approved again in U1's record": ex(
            "test_c45_an_unverified_create_is_reapproved"
        ),
        "`m` on X and on M: both approved again": REASSERT,
    },
    "C46": {
        "`s` on the create: nothing recorded": STAGING_ONLY,
        "the row of a match deleted: it keeps the match": ex(
            "test_c46_an_unverified_match_left_out_stays"
        ),
        "`a` once the gate's result is another: left out and reported": ex(
            "test_c46_an_unverified_create_whose_gate_result_changed_is_left_out"
        ),
    },
    "C48": {
        "`a` on the row rejected since: exit 3": ex(
            "test_c48_a_review_older_than_a_rejection_reapproves_nothing"
        ),
        "`resolve --reject` records the rejection": WRITER,
    },
    "C49": {
        "never `a`": SPECIAL_ROWS + NEVER_MARKED,
        "a no-create comment above each": SPECIAL_ROWS,
        "the offers `no_create` and `no_create_multi`": EACH_OFFER + KEEPS,
    },
    "C50": {"`a` on an FX-held row: exit 5": KEEPS},
    "C51": {
        "`a` with an account typed over, rule-excluded: exit 5": ex(
            "test_c51_a_typed_account_opens_no_create_on_a_rule_excluded_row"
        ),
    },
    "C52": {"`a` with an account typed over, `out_of_scope`: exit 5": X},
    "C53": {"`a`, no candidate: a create over an empty set": X},
    "C54": {
        "`m` on a rule-excluded row: `approved`, a `chosen` match, nothing created": COPY_HIDES,
    },
    "C55": {"the EUR and the GBP row, one entry: both recorded": CONVERSION_LINES},
    "C57": {"`s` on a rule-excluded row: exit 5": X_REFUSED + KEEPS},
    "C59": {
        "`s` on a rule-excluded row of a multi-currency source: accepted": X_REFUSED,
        "the row is `skipped`, nothing created": X,
    },
    "C60": {"the comment deleted, `s`: exit 5 all the same": X},
    "C62": {"the offer `full`": X},
    "C63": {
        "the ID of a line of kind `m`": MATCHED_ENTRY + SPECIAL_ROWS,
        "the ID of a line of kind `e`": DESTINATION + SPECIAL_ROWS,
    },
    "C64": {"`(split)`, then every posting in its order": OWN_POSTINGS + SPECIAL_ROWS},
    "C65": {"an edited description of a candidate: not compared": X},
    "C66": {"the amount of a posting line edited: exit 5": CANDIDATE_LINES},
    "C67": {
        "`a` with `u` on the match and on another entry: exit 5": ex(
            "test_c67_c68_a_create_over_a_trade_match_takes_no_u_but_the_one_on_it"
        ),
    },
    "C68": {
        "`a` with `u` on the other entry only: exit 5": ex(
            "test_c67_c68_a_create_over_a_trade_match_takes_no_u_but_the_one_on_it"
        ),
    },
    "C70": {
        "a line of kind `e` with its amount in GBP": X,
        "the entry is in `shown.settlement`": X,
        "the command finds it on the settlement screen": JUDGEMENT,
    },
    "C71": {"`m` on that line, where the offer `full` allows `m`: exit 5": X},
    "C72": {"`lines` holds `GBP` and the GBP movement": X},
    "C73": {
        "`(split)` as amount and account, `.0` and `.1`, null in `lines`": UNITS,
        "`postings` in `lines` holds every posting": X,
        "the command finds it on the settlement screen": JUDGEMENT,
    },
    "C74": {
        "one object: `offer`, `lines`, `shown`; `approved`, `unrelated` null": EACH_OFFER,
    },
    "C75": {
        "`shown.exact` is there and empty": X,
        "`shown` has no `settlement`": X,
    },
    "C76": {
        "`units` is the string `0.125`": UNITS,
        "no amount in the record is a float": UNITS
        + tf("test_money_is_integer_cents_and_a_split_sums_exactly"),
    },
    "C77": {
        "the offer `no_create`, not `full`": EACH_OFFER,
        "the no-create comment above it": SPECIAL_ROWS,
        "its fee entry in `shown.settlement`": X,
        "the command finds that entry on the settlement screen": JUDGEMENT,
    },
    "C78": {"`a` on that rule-excluded row: exit 5": KEEPS},
    "C79": {"`u` on the fee: recorded, the status unchanged": JUDGEMENT},
    "C80": {"`s` with `u` on the evidence: `skipped`, and recorded": JUDGEMENT},
    "C81": {"an amount typed over `(split)`: exit 5": X},
    "C82": {
        "one line of kind `e`, no destination comment": X,
        "its amount, `(split)` and the three posting lines": X,
        "the offer `full`": X,
        "the entry in `shown.settlement` and in `shown.exact`": X,
        "the command finds it on the settlement screen": JUDGEMENT,
    },
    "C83": {"`u` recorded under the settlement account, the status unchanged": JUDGEMENT},
    "C84": {
        "a line of kind `e` with the entry's own amount": OTHER_AMOUNT,
        "its account column": X,
        "the offer `no_chosen_match`": X,
        "`lines` holds the entry": tc(
            "test_a_validated_claim_hides_an_entry_from_the_transfer_screen"
        ),
        "`shown.transfer` holds it under the source account": OTHER_AMOUNT,
    },
    "C85": {
        "a record holds an entry that no line shows, `a`: exit 5": ex(
            "test_c85_an_entry_the_record_holds_and_no_line_shows_is_not_approved"
        ),
    },
    "C86": {"an evidence line holds the exact sum as `units`": X},
    "C87": {
        "two candidate lines of kind `m`": AMBIGUOUS,
        "the offer `no_chosen_match`": AMBIGUOUS,
    },
    "C88": {"`m` on one of them: exit 5": AMBIGUOUS},
    "C89": {
        "one line of kind `e`, its comment names both accounts": TWO_DESTINATIONS,
        "its amount: the movement in the first of them": TWO_DESTINATIONS,
        "`(split)` and the three posting lines": X,
        "the offer `no_chosen_match`": X,
        "`lines` holds it once: its amount, `account` null, its postings": X,
        "`shown.exact` holds it under both, and an empty source": TWO_DESTINATIONS,
    },
    "C90": {
        "`a`: a create bound to it under both accounts": X,
        "the amount of its line edited: exit 5": X,
    },
    "C91": {
        "an own account not searched typed over: the edit kept, no approval": tc(
            "test_an_account_that_was_not_searched_keeps_the_edit_and_says_so"
        ),
        "the same where settlement evidence gives the row the offer `full`": X,
    },
    "C92": {
        "a record holds one occurrence more than the line, `a`: exit 5": ex(
            "test_c92_an_occurrence_no_line_shows_is_not_approved"
        ),
    },
    "C93": {
        "the two agree, `a`: a create bound to that `shown`": OTHER_AMOUNT,
    },
    "C94": {"a candidate line of an FX-held row twice, once at `u`: exit 5": KEEPS},
    "C95": {"a posting line of a candidate twice: exit 5": X},
    "C96": {
        "the accounts of two parts exchanged: both edits kept, no approval": ex(
            "test_c96_exchanged_accounts_of_a_split_are_not_approved"
        ),
    },
    "C97": {
        "one line of kind `m`, `(split)`, both posting lines": SPECIAL_ROWS,
        "no no-create comment": SPECIAL_ROWS,
        "the offer `fx_confirmation`, `fx_offered` true": EACH_OFFER,
    },
    "C98": {"`m`: `approved`, a `chosen` match": CONVERSION},
    "C99": {"`u` on a rule-excluded row: recorded, the status unchanged": JUDGEMENT},
    "C100": {
        "the next review: the offer `no_chosen_match`, both lines `-`": X,
        "the judgement stays in its record, null in the new one": JUDGEMENT,
    },
    "C101": {
        "as written: accepted, the row still `pending`": X,
        "the judgement stays in force": JUDGEMENT,
    },
    "C102": {
        "`u` where the offer allows none: exit 5": X,
        "the judgement is unchanged": JUDGEMENT,
    },
    "C103": {
        "three lines of kind `m`": X,
        "the new line: its amount in EUR and `(split)`": OWN_POSTINGS,
        "its two posting lines, a price being no movement": OWN_POSTINGS,
        "`postings` holds just those two": OWN_POSTINGS,
        "the offer `fx_confirmation`, `fx_offered` on that line alone": X,
    },
    "C104": {"`m` on a line that is not offered: exit 5": CONVERSION},
    "C105": {"`m` on the offered line: `approved`, a `chosen` match": CONVERSION},
    "C106": {"`a`: an approved create, all three entries in its `shown.exact`": X},
    "C107": {
        "the offer `full`": HELD_LEG,
        "`fx_offered` false": HELD_LEG,
        "`a`, the account unchanged: exit 5": ex(
            "test_c107_a_possible_fx_leg_with_a_candidate_cannot_be_created"
        ),
    },
    "C108": {
        "as `review-file` wrote it: P's line `-`, F's `u`, the row line `?`": X,
        "as written: the judgement covers P and F, in this record alone": JUDGEMENT,
    },
    "C109": {"F's `u` cleared: it covers P only": JUDGEMENT},
    "C110": {"`a` on a rule-excluded row of a multi-currency source: exit 5": KEEPS},
    "C111": {"`a` with a `u` that the review wrote: exit 5": X},
    "C112": {
        "that `u` cleared: an approved create": X,
        "the judgement ends: `unrelated` null in both records": JUDGEMENT,
    },
    "C113": {
        "three lines of kind `m`": X,
        "the new line: one account, no posting lines": X,
        "the offer `fx_confirmation`": X,
        "`fx_offered` on that line alone, its `postings` null": X,
    },
    "C114": {"`m` on that line: `approved`, a `chosen` match": X},
    "C115": {"`m` under `full`, `fx_offered` false: a `chosen` match": HELD_LEG},
    "C116": {
        "`b8d1c4`: `no_chosen_match`, `held_match` names P with `search`": X,
        "the two rows of the other account: `full`, null": X,
    },
    "C117": {
        "as written: the marked row a confirm, the others `pending`": ex(
            "test_c117_the_file_as_written_confirms_the_match_it_marks_alone"
        ),
        "`apply --from` reads the same confirm": WRITER,
    },
    "C119": {
        "`s`, then `m` on Q: `skipped`, no approval, then a `chosen` match": ex(
            "test_c119_a_skipped_row_takes_an_m"
        ),
    },
    "C120": {
        "`m` on Q after the `s`, claimed by another row since: exit 5": X,
    },
    "C122": {
        "`s`: `skipped`, no approval, the match cleared, a new revision": ex(
            "test_c122_an_s_gives_a_lost_chosen_match_up"
        ),
        "`a`: exit 5": LOST_GIVEN_UP,
        "`m` on R: exit 5": LOST_GIVEN_UP,
        "`?`: `pending`, no approval, the match cleared, a new revision": LOST_GIVEN_UP,
    },
    "C124": {
        "a copy of Q: exit 5, the confirm not recorded either": ex(
            "test_c124_a_copy_of_one_match_refuses_the_whole_file"
        ),
        "P2 booked since: a confirm of P": X,
        "`apply` then queues that row": WRITER,
    },
    "C125": {
        "`?` on one row: `pending`, no approval, Q released": RELEASED,
        "`m` on the other: `approved`, a `chosen` match on Q": RELEASED,
    },
    "C126": {
        "`a`, `m` on Q, again, `m` on R, `a`, `?`: each replaces the last": ex(
            "test_c126_each_decision_replaces_the_one_before_it"
        ),
    },
    "C127": {
        "`pending`, written: the row line `?`": tf(
            "test_a_search_match_alone_on_its_line_is_pre_marked_a"
        ),
        "`pending`, written: one line with the number 2, marked `-`": X,
        "`pending`, written: `held_match` null": NOT_OFFERED,
        "`pending`, as written: unchanged": X,
        "`pending`, `a`: exit 5": NOT_OFFERED,
        (
            "`approved`: the same, null; `a`: exit 5; as written `pending`, no approval, the"
            " match kept"
        ): ex("test_c127_a_copy_ends_the_confirm_and_keeps_the_match"),
    },
    "C128": {
        "`s`, then `a`: `skipped`, then a create, the match cleared": ex(
            "test_c128_an_a_after_an_s_creates_beside_the_copies"
        ),
    },
    "C129": {
        "F4, an own account typed over: `--check` says the edit is kept": HAS_A_COPY,
        "F4 so recorded: `pending`, the edit and the match kept": X,
        "F4, an expense typed over: a create, its approval, the match cleared": NOT_OFFERED,
        "F1, an expense typed over: a create, its approval, no confirm": td(
            "test_a_on_an_account_typed_over_creates_to_it_and_confirms_no_match"
        )
        + tr("test_c129_a_over_a_match_shown_as_an_ordinary_one_is_a_create"),
    },
    "C132": {
        "`m` on the confirmed match: `chosen`, with the approval": ex(
            "test_c132_an_m_makes_a_confirmed_match_a_chosen_one"
        ),
    },
    "C134": {
        (
            "`?`, no row, `?` after P's edit: `pending`, no approval, the match kept, no new"
            " revision"
        ): ex("test_c134_a_confirm_is_withdrawn_and_the_match_stays"),
    },
    "C136": {
        "`m` on Q: a `chosen` match": CHOSEN_RECORDED,
        "that file again once Q has a copy: exit 5": X,
        "`m` on Autobook's entry: `matched_entry` is its `autobook-id`": GIVEN_UP_BY_S,
        "that file again once that entry was edited: exit 5": X,
    },
    "C141": {
        "`s` on either row or the confirm: released, no approval; again: nothing changes": ex(
            "test_c141_an_s_releases_the_match_and_a_second_changes_nothing"
        ),
    },
    "C142": {
        "a closed account typed over: exit 5": ABORTS + CANDIDATE_LINES,
        "a closed clearing account: that row queued, no approval, the rest recorded": td(
            "test_a_trade_line_whose_clearing_account_closed_is_queued_alone"
        ),
    },
    "C143": {
        "F1 after the `s`: a confirm, its claim taken again": ex(
            "test_c143_a_confirm_after_an_s_takes_the_claim_again"
        ),
        "C7's file with its `u` cleared: the same": X,
    },
    "C144": {
        (
            "an own account over it: `pending`, no approval, edit and match kept; after `s`:"
            " the edit alone"
        ): ex("test_c144_an_own_account_typed_over_is_kept_and_creates_nothing"),
    },
    "C150": {
        "F4's `a` over the applied confirm: exit 5": ex(
            "test_c150_a_file_with_no_held_match_cannot_create_an_applied_confirm"
        ),
    },
    "C151": {
        "C7's file again: nothing changes": JUDGEMENT,
        "C6's file over the applied create: exit 5": X,
    },
    "C152": {
        "F1 with `?` or no rows: both stay `applied`; with `s`: exit 5": ex(
            "test_c152_an_applied_row_keeps_its_match_once_the_entry_was_edited"
        ),
        (
            "a later review: `?`, `-` on lines with new IDs, both offers, null; as written"
            " nothing, else exit 5"
        ): ex("test_c152_a_review_after_the_edits_decides_no_applied_row"),
        "the next `apply` returns both rows to `pending`": WRITER,
    },
    "C168": {
        "C6's file again: a confirm; then the later review's `a`: exit 5": ex(
            "test_c168_a_create_over_a_match_confirmed_after_the_review_is_refused"
        ),
    },
    "C174": {"an own account typed over, `a`, `s` or `?`: exit 5": X},
    "C175": {
        "an expense typed over, `?`: exit 5": tn(
            "test_an_edit_on_an_unverified_row_is_refused"
        ),
        "the same with `s`: exit 5": X,
        "the same with `a`: exit 5": td(
            "test_an_unverified_row_is_reapproved_only_as_it_stands"
        ),
        "`m` on X with an expense typed over its row: exit 5": X,
    },
    "C177": {
        "`m` on Y, `a`, and `m` on N under `no_chosen_match`: exit 5": ex(
            "test_c177_an_unverified_match_takes_no_other_decision"
        ),
    },
    "C179": {
        "`m` on T: a reapproval, now a `chosen` match": ex(
            "test_c179_m_on_the_search_match_reapproves_it_as_chosen"
        ),
        "`a`: the confirm approved again; once T is edited: exit 5": ex(
            "test_c179_a_reapproves_the_confirmed_search_match",
            "test_c179_a_reapproval_needs_the_matched_entry",
        ),
        "W1's `a` after U1's `m`: exit 5": ex(
            "test_c179_a_stale_confirm_is_not_the_match_the_row_holds"
        ),
    },
    "C180": {
        "X edited, `m` on X: exit 5 under G2": NEVER_LOOKED_UP,
        "X edited, `m` on Y: exit 5": X,
        "X edited, as written: nothing recorded": PRE_MARK,
        "X edited, `s`: nothing recorded": PRE_MARK,
        "X edited, `a`: exit 5": X,
        "T edited, `a` on its row: exit 5": ex(
            "test_c179_a_reapproval_needs_the_matched_entry"
        ),
    },
    "C187": {
        "U1 and U2 written: every row line `?`": X,
        "U1 and U2 written: every candidate line `-`": PRE_MARK,
        "`held_match` of a `chosen` match: its line, `chosen`": PRE_MARKED,
        "`held_match` of a `search` match, and null for a create": X,
        "U2 as written: nothing recorded": PRE_MARK,
        "U2 without the rows or with v1's marks: nothing recorded, U1 keeps both approvals": ex(
            "test_c187_a_later_review_leaves_the_approval_in_the_earlier_one"
        ),
    },
    "C188": {
        "U2: exit 3; U5 without the row: nothing recorded, no approval": ex(
            "test_c188_a_row_proposed_again_and_left_out_stays_unapproved"
        ),
        "U5 written: the row line `?`": X,
        "U5 written: both candidate lines `-`": PRE_MARK,
        "U5's `held_match`: M's line, `chosen`": PRE_MARKED,
        "U5 as written: nothing recorded": PRE_MARK,
    },
    "C189": {
        "`m` on M: a reapproval, in U5's record": REASSERT,
        "`apply --from` records the same and writes no entry for it": WRITER,
    },
    "C190": {
        "with the copy: one line for both, `-`": HELD_UNVERIFIED,
        "with the copy: the comment names `autobook resolve --reject`": HELD_UNVERIFIED,
        "with the copy: the number 2, N's line `-`, the row line `?`": X,
        "with the copy: `held_match` null": COPY_HELD,
        "with the copy, as written and without the row: nothing recorded": COPY_HELD,
        "with the copy, `m` on their line: exit 5": HELD_UNVERIFIED,
        "the copy removed: no such comment": HELD_UNVERIFIED,
        "the copy removed: both lines `-`": PRE_MARK,
        "the copy removed: `held_match` names M's line, `chosen`": PRE_MARKED,
        "the copy removed, as written: nothing recorded": PRE_MARK,
        "the copy removed, `m` on M: a reapproval": REASSERT,
    },
    "C191": {
        "`u` on Z: a judgement, the row still `unverified`": JUDGEMENT,
        "the review after it: `-` on F's line": PRE_MARK,
        "the review after it: `-` on Z's line, though it is judged": X,
        "it as written, or with `s`: nothing recorded": PRE_MARK,
        "it with `m` on F: a reapproval": REASSERT,
        "after each of the three the judgement covers Z": JUDGEMENT,
    },
    "C192": {
        "one line with the number 2, `-`; the row line `?`": X,
        "the offer `full`, `held_match` null": X,
        "`u` on that line: a judgement of T and its copy": JUDGEMENT,
        "the next review: `?`, `u` on that line, `held_match` null": X,
        "that one as written: the judgement unchanged": JUDGEMENT,
    },
    "C193": {"`u` on F, the row's own entry, with `?` or `s`: exit 5": JUDGEMENT},
    "C194": {
        "both lines `-` and of kind `e`": X,
        "the offer `full`, `held_match` null, both in `shown.settlement`": X,
        "the command finds both on the settlement screen": JUDGEMENT,
        "`u` on D, the row's own entry: exit 5": JUDGEMENT,
        "`u` on Z: a judgement, the row still `unverified`": JUDGEMENT,
    },
    "C195": {
        "the review after D has lost its `autobook-id`: both lines `-`": X,
        "`u` on D there, `hand.bean` changed or not: exit 5": JUDGEMENT,
        "`u` on Z there: a judgement, or exit 5 where that file changed": JUDGEMENT,
        "`u` on Z before; U6 and U7 written: `-` on D, `u` on Z": X,
        "U6 as written: the judgement moves to its record": JUDGEMENT,
        "U7 with the `u` cleared: the judgement ends": JUDGEMENT,
        "U6 again: judged again, or exit 5 where that file changed": JUDGEMENT,
        "the review after that: `u` or `-` on Z accordingly": JUDGEMENT,
    },
    "C196": {
        "F edited, U3 with `u` on Z: exit 5, in both variants": JUDGEMENT,
        "the review then: a line for F' and one for Z, both `-`": X,
        "the row line `?`, the offer `full`, `held_match` null": X,
        "that review with `u` on F' or on Z: exit 5, in both variants": JUDGEMENT,
    },
    "C197": {"`m` on M: a fresh reapproval, in U1's record": REASSERT},
    "C198": {
        "`a`, both candidate lines `-`: exit 5": X,
        "`a` with `m` on M: exit 5": X,
        "`m` on M: a reapproval": REASSERT,
    },
    "C199": {
        "M edited, `m` on M in U1: exit 5 under G2": NEVER_LOOKED_UP,
        "the review then: M' under a new ID and N, both `-`; `?`; `held_match` null": X,
        "it as written: nothing recorded, the match and its claim kept": X,
        "it with `m` on M': exit 5": X,
        "M is Autobook's, the review then: its line `-`": PRE_MARK,
        "M is Autobook's: `held_match` names that line, `chosen`": X,
        "M is Autobook's, `m` on it: a reapproval": REASSERT,
    },
    "C200": {
        "a second copy of Q, F10 as written: exit 5": tc(
            "test_a_match_seen_again_is_refused_once_the_ledger_no_longer_fits"
        ),
        "Q edited or deleted, F10 as written or without the row: exit 5": ex(
            "test_c200_a_held_match_is_not_kept_once_its_entry_is_gone"
        ),
    },
    "C204": {
        "written: the entry and its copy on one line, the number 2, `-`": COPY_HIDES,
        "the comment of a held match, above the no-create comment": COPY_HIDES,
        "`held_match` in the held form, with `chosen`": COPY_HIDES,
        "the offer `no_create`": COPY_HIDES,
        "`-` on the other line": X,
        "`u` on another line: exit 5": X,
        "the copy removed: the later review marks the `m`": COPY_HIDES,
        "that `m` cleared: `pending`, the match cleared": COPY_HIDES,
        "no approval is left": COPY_HIDES,
    },
    "C205": {
        "Q released by `m` on R, then F10 or no row; by `s` or `?`, then no row: exit 5": ex(
            "test_c205_a_held_match_does_not_undo_a_later_decision"
        ),
        "a review written then shows the row as it is": X,
    },
    "C206": {
        "the `m` moved to R: a `chosen` match; then F7 as written: exit 5": ex(
            "test_c206_a_pre_marked_m_does_not_undo_a_later_choice"
        ),
        "F7 as written: the approval, the match on Q unchanged": SEEN_AGAIN,
        "F7 as written once more: the same": X,
        "`apply --from` F7 books the match": WRITER,
        "F7 as written on the `applied` row: nothing changes": X,
    },
    "C209": {
        "A and B on one line, the number 2, `-`; the row line `?`": X,
        "its `entries`: two identities, `count` 1 each": X,
        "the offer `no_create_multi`": X,
        "the comment of a held match, above the no-create comment": SPECIAL_ROWS,
        "`held_match` in the held form, with A's `count` 1": X,
        "as written: A kept, the approval in that review's record": X,
        "A copied with its ID, as written again: exit 5": X,
    },
    "C210": {
        "written: all three candidate lines `-`": PRE_MARK,
        "the offer `fx_confirmation`, `fx_offered` on the new line alone": X,
        "`held_match` names M's line, `chosen`": X,
        "`m` on M: a reapproval": REASSERT,
        "`m` on N: exit 5": X,
        "`m` on the new entry: exit 5": X,
    },
    "C211": {
        "written: three candidate lines, all `-`; the row line `?`": X,
        "`held_match` null": X,
        "as written: nothing recorded": X,
        "`m` on M: exit 5": X,
        "the ID off the copy: `held_match` names M's line, `chosen`": X,
        "the ID off the copy, `m` on M: a reapproval": REASSERT,
    },
    "C212": {
        "the copy gone: `held_match` names T's line with `search`": X,
        "the copy gone, `m` on T: a reapproval, now a `chosen` match": X,
        "C192's file as written: exit 5": JUDGEMENT,
        "C192's file with its `u` cleared: accepted, the row as it was": X,
        "the copy back: one line for both, the number 2, `-` though judged": X,
        "the copy back: the comment names `autobook resolve --reject`": HELD_UNVERIFIED,
        "the copy back: `held_match` null": COPY_HELD,
        "the copy back, as written: nothing recorded": COPY_HELD,
        "after each accepted file the judgement still covers both": JUDGEMENT,
        "the copy back, `u` on their line: exit 5": JUDGEMENT,
    },
    "C213": {
        "T and its copy deleted, as written: accepted, the row as it was": COPY_HELD,
        "both edited alike, as written: accepted, the row as it was": COPY_HELD,
        "the `autobook-id` off both, as written: accepted, the row as it was": COPY_HELD,
        "both deleted, C192's file, its `u` cleared: the row as it was": X,
        "after each of the four the judgement is unchanged": JUDGEMENT,
        "both put back, the review then: one line, `-`": X,
        "T put back alone, the row rejected and proposed: `?`, `u` on the line": JUDGEMENT,
    },
    "C214": {
        "`u` on the fee: the judgement covers T, its copy and the fee": JUDGEMENT,
        "the next review: `-` on the line of T and its copy": X,
        "the next review: `u` on the fee's line": COPY_HELD,
        "both deleted, as written: the judgement still covers all three": JUDGEMENT,
        "both deleted, the fee's `u` cleared: accepted, the row as it was": COPY_HELD,
        "both deleted, the fee's `u` cleared: it covers T and its copy": JUDGEMENT,
    },
    "C221": {
        "`pending`, P edited, F1 as written: exit 5": CHANGED_SINCE,
        "`pending`, Q edited, `m` on Q: exit 5": CHANGED_SINCE,
        "recorded, then P or Q edited or Q deleted, the file again: exit 5": ex(
            "test_c221_a_recorded_match_is_not_repeated_once_its_entry_is_gone"
        ),
    },
    "C222": {
        "`?`, both `-`, `full`, null; as written or left out: withdrawn, a new revision": ex(
            "test_c222_a_review_after_the_edit_withdraws_the_match"
        ),
        "the line of Q' has an ID of its own": X,
        "`m` on Q': exit 5": ex("test_c222_the_edited_entry_is_not_chosen_over_the_lost_match"),
        "Q deleted: the line of R alone, `-`, the rest the same": X,
    },
    "C223": {
        "`m` on a row queued for a trade candidate: a `chosen` match": X,
        "the later review: `no_chosen_match`, `?`, `m` and `-`": EACH_OFFER + SPECIAL_ROWS,
        "its `held_match` names the marked line, `chosen`": EACH_OFFER,
        "as written: the approval moves to that review's record": X,
        "the `m` moved: exit 5": X,
        "the `m` cleared, `s`: `skipped`, the match cleared": GIVEN_UP_BY_S,
        "no approval is left; then as written: exit 5": X,
    },
    "C224": {
        "three candidate lines, `fx_confirmation`, one of them offered": X,
        "`m` on the line not offered, which `held_match` names, `chosen`": X,
        "as written: the approval moves to that review's record": X,
        "the `m` on the line neither marked nor offered: exit 5": X,
        "the `m` on the offered line: a `chosen` match on it": X,
        "then as written: exit 5": X,
    },
    "C225": {
        (
            "P edited: `?`, `-`, `no_chosen_match`, null; as written `pending`, no approval,"
            " the match kept"
        ): ex("test_c225_a_review_after_the_edit_keeps_the_match_and_no_approval"),
        "P edited: `a` as shown or with an expense typed, `m`: exit 5": ex(
            "test_c225_the_edited_entry_is_neither_confirmed_nor_chosen"
        ),
        "the line of P' has an ID of its own": X,
        "an own account typed over: the edit, the match and its claim kept": X,
        "`s`: `skipped`, the claim released; then `a`: exit 3": X,
        "after `propose`: `held_match` names P', and `a` confirms it": X,
        "P moved to a multi-currency account: `?`, `-`, an ID, offered, the offer, null": X,
        "P moved, as written: the row unchanged": X,
        "P moved, `m`, or `a`: exit 5": X,
        "P moved, with a copy: two lines, P's offered; `fx_confirmation`; the copy's held": X,
        "P moved, with a copy, `a`: a confirm of the copy": X,
        "P moved, with a copy, `m` on it: a `chosen` match on P as moved": X,
        "P deleted: no candidate line": tc("test_a_lost_match_is_not_said_to_be_in_the_ledger"),
        "P deleted: the row line `?`; as written: the row unchanged": X,
    },
    "C226": {
        "two of one ID: `?`, `-`, `no_create_multi`, null; `m` exit 5; as written cleared": ex(
            "test_c226_an_id_that_two_entries_carry_names_no_match"
        ),
        "the no-create comment directly above the row": ex(
            "test_c226_an_id_that_two_entries_carry_names_no_match"
        ),
        "the copy outside the window: A's line alone, `m`, held `chosen`, the rest the same": X,
        "the copy outside the window, as written: exit 5": X,
        "the copy outside the window, the `m` cleared: withdrawn": X,
    },
    "C227": {
        "C222's file recorded, then as written once more: exit 3": X,
        "then with `a` on another row too, or `m` on Q': exit 3": X,
        "then with an unknown row ID above that row's line: exit 5": X,
        "without the row, `a` on another: a create, the row not decided": X,
        "`apply --from` while a file changes: recorded, then exit 4": WRITER,
        "the same command again: exit 3; without the row: booked": WRITER,
        "`apply --from` with no change: booked; again: exit 3": WRITER,
        "a later review, `m` on Q': a `chosen` match with the approval": X,
    },
    "C228": {
        "`s`: `skipped`, the match released; then `m` on Q': exit 3": ex(
            "test_c228_an_s_after_the_edit_gives_the_lost_match_up"
        ),
        "after `propose`, `m` on Q': a `chosen` match with the approval": X,
        "`a`, the account as shown: exit 5": ex(
            "test_c228_a_review_after_the_edit_cannot_create_over_the_lost_match"
        ),
        "the same where R has a copy: exit 5": X,
        "C223's row, an own account typed over: the edit kept, no match": X,
        "then `m` on the edited entry: exit 3": X,
        "`pending` with a lost `chosen` match: written as C222's": X,
        "`pending`, as written: the row unchanged, its match kept": X,
        "`pending`, `m` on Q': exit 5": X,
        "`pending`, `s`: `skipped`, the match cleared": PENDING_SKIP,
        "`pending`, then the `m`: exit 3": X,
        "`pending`, after `propose`, `m` on Q': a `chosen` match": X,
        "the claim gone before the review, `s`: the match cleared too": PENDING_SKIP,
        "the claim gone before the review, then the `m`: exit 3": X,
        "C6's row, `m` on S, S edited, then `a`: exit 5": X,
    },
    "C229": {
        "the offer `full`, the row line `?`, `held_match` null": X,
        "`m` on P': exit 5, also after the file as written": X,
        "as written: the row unchanged, its `search` match kept": X,
        "`s`: `skipped`, the claim released, a new revision": X,
        "then the `m`: exit 3": X,
        "C7's file after the edit, its account open or closed: exit 5": JUDGEMENT,
        "after `propose`, that `m` once more: exit 3": X,
        "a review written then: the offer `full`, `m` a `chosen` match": X,
    },
    "C230": {
        "the row line `?`, G's line `-`; `fx_confirmation`, null": tf(
            "test_a_search_match_on_a_line_section_7_offers_stays_for_m"
        ),
        "`fx_offered` true, and G's four posting lines": tc(
            "test_an_offered_match_is_shown_with_how_to_confirm_it"
        ),
        "the comment: `m` on G's line confirms it, `a` books again": tc(
            "test_a_creates_over_an_offered_match_it_did_not_show_as_proposed"
        ),
        "G in `shown.exact`": tc(
            "test_a_creates_over_an_offered_match_it_did_not_show_as_proposed"
        ),
        "G in `shown.transfer`": X,
        "`a`: an approved create bound to that `shown`, the match cleared": tc(
            "test_a_creates_over_an_offered_match_it_did_not_show_as_proposed"
        ),
        "the create of `Q7M9KD` is recorded too": X,
        "the same marks without the comment lines: the same": X,
        "as written: the row unchanged": X,
        "`m` on G: a `chosen` match with the approval": M_CONFIRMS,
        "confirmed before the edit: the same lines, comment and record": X,
        "confirmed before, `a`: the same create": X,
        "confirmed before, as written: `pending`, the match kept": X,
        "confirmed before, `m`: the same `chosen` match": X,
        "applied before the edit: the row line `?`, no such comment": X,
        "applied before, `a`: exit 5": X,
    },
    "C231": {
        "`?`; one line, `-`, the own account in its column, no posting lines": X,
        "`fx_confirmation`, `fx_offered`, null, H in `shown.exact`; the comment": X,
        "`a`: an approved create, the match cleared": X,
        "proposed to the own account: `?`, `full`, null, the gate's result": STORED_GATE,
        "proposed to the own account: the comment": X,
        "proposed to the own account, `a`: exit 5": STORED_GATE,
        "proposed to the own account, an expense typed over: the edit kept": X,
        "no account proposed: `?`, `(none)`, `fx_confirmation`, null": X,
        "no account proposed: the comment": X,
        "no account proposed, `a`: exit 5": X,
        "no account proposed, an expense typed: an approved create": X,
        "no account proposed, an own account typed: the edit kept": X,
        "a split proposed: `?`, `(split)`, `full`, null, the gate's result": STORED_GATE,
        "a split proposed: the comment names the part": X,
        "a split proposed, `a`: exit 5": STORED_GATE,
        "a split proposed, an expense typed on that part: the edit kept": X,
        "an expense typed over `(split)`: exit 5": X,
        "each edit kept: `pending`, the `search` match and its claim kept": X,
    },
    "C232": {
        "the line of H': its own ID, `(split)`, `fx_offered`": X,
        "`fx_confirmation`, `held_match` null, no comment of an offer": X,
        "`a`, the row `pending` or `approved` before the edit: exit 5": X,
    },
    "C233": {
        "an identical copy: one line with the number 2; `a`: a create": X,
        "a copy with another narration: two offered lines; `a`: a create": X,
        "a copy as before the edit: one line not offered; `a`: exit 5": UNOFFERED_LINE,
        "a copy of another amount: a line `e`; `a`: a create": UNOFFERED_LINE,
        "a copy to C238's account, no longer only offered; `a`: exit 5": tr(
            "test_c233_one_offered_entry_that_is_a_regular_match_is_enough"
        ),
        "a copy outside the window: one line; `a`: a create": X,
        "a copy without the ID: one line of two; `a`: a create": tc(
            "test_the_exception_holds_on_a_line_that_the_match_shares"
        ),
        "what `shown.exact` and `shown.transfer` hold of each": X,
        "`m` on G, its line shared: exit 5": X,
        "`m` on G, a copy outside the window: exit 5": tc(
            "test_an_offered_match_with_a_copy_elsewhere_is_not_sent_to_m"
        ),
        "`m` on G beside the second to the fifth copy: exit 5": X,
        "the comment says to remove the copy: amount, window, no ID": UNOFFERED_LINE
        + tc(
            "test_an_offered_match_with_a_copy_elsewhere_is_not_sent_to_m",
            "test_the_exception_holds_on_a_line_that_the_match_shares",
        ),
        "the comment beside the first, the second and the fifth copy": X,
        "beside the copy as before the edit: no comment of an offered match": UNOFFERED_LINE,
        "`held_match` null and `fx_confirmation` each time": X,
    },
    "C234": {
        "the edit undone and confirmed, C230's `a`: a create, the match cleared": tr(
            "test_c234_a_beside_an_entry_changed_since_the_review_is_a_create"
        ),
        "that create is bound to G as it was when edited": X,
        "`apply` then queues the row and books nothing": WRITER,
        "G deleted, C230's `a`: exit 5": ex(
            "test_c234_no_create_once_the_offered_entry_is_deleted"
        ),
    },
    "C235": {
        "no candidate line, no comment of an offer, null": tc(
            "test_a_match_whose_entry_no_longer_fits_has_a_comment"
        ),
        "`shown.exact` and `shown.transfer` there and empty": X,
        "`?`, `no_chosen_match`; `a`: exit 5": tc(
            "test_a_match_whose_entry_no_longer_fits_has_a_comment"
        ),
        "with J: `?`, J's line alone, offered, in `shown.exact`; no comment; offer, null": X,
        "with J, `a`: exit 5": X,
        "`approved` before: the same, and the row stays `approved`": X,
    },
    "C236": {
        "the new review's `a`: a confirm of H": X,
        "C231's `a` after it: exit 5, the confirm stays": X,
        "the same with the version gate: exit 3": VERSION_GATE,
    },
    "C237": {
        "`?`; two lines `-`, G's offered and K's not; `fx_confirmation`, null": X,
        "the comment names G's line and not K's": NAMED_ALONE,
        "G and K in `shown.exact`, G alone in `shown.transfer`": X,
        "`a`: an approved create bound to that `shown`, the match cleared": NAMED_ALONE,
        "`approved` before the edit: the same": X,
    },
    "C238": {
        "`?`; one line, `-`, the own account in its column, no posting lines": X,
        "`fx_offered` true": STILL_OFFERED,
        "`fx_confirmation`, null, the comment, H in `shown.exact`": X,
        "`a` while it names both: a create bound to `shown`, the match cleared": STILL_OFFERED,
        "`a` once it names EUR alone: exit 5": tc(
            "test_the_exception_ends_once_section_7_no_longer_only_offers"
        ),
        "a new review's `a`, then the first's: exit 5, the confirm stays": tr(
            "test_c365_a_after_a_confirm_is_refused"
        ),
        "all of it where the directive names no currency": X,
    },
    "C239": {
        "`?`; one line, `-`, `(split)`, G's six posting lines; the comment": X,
        "`full`, `fx_offered`, null, G in both screens of `shown`": X,
        "`a`, queued or on a trade line, no `u`: a create, the claim gone": ex(
            "test_c239_a_creates_over_a_match_shown_as_only_offered"
        ),
        "`a` with `u` on G: exit 5": X,
        "`approved` before the edits: `a` a create, with `u` exit 5": X,
        "the trade line: `?`, T's line `-`, Z's `u`, the offer and the record": X,
        "the trade line: the comment says to clear the `u` first": X,
        "the trade line, `a` or `m` beside the `u` as written: exit 5": X,
        "the trade line, the `u` cleared, `m` on T: a `chosen` match": ex(
            "test_c239_m_confirms_the_match_of_the_trade_line"
        ),
        "a judgement in force writes that `u` and ends when it is cleared": JUDGEMENT,
        "`(none)`: `?`, T's line, the offer `full`, null": X,
        "`(none)`: the comment does not say that `a` needs an account": TRADE_COMMENT,
        "`(none)`, `a`: exit 5": X,
        "`(none)`, `a` with an account typed over it: exit 5": TRADE_NONE,
        "`(none)`, `m` on T: a `chosen` match": X,
    },
    "C240": {
        "under each of the five offers, no match held: exit 5, one fixed text": X_REFUSED
        + tn("test_one_x_refuses_the_whole_file"),
        "on `b8d1c4` and on `Q7M2XB`, which hold a `search` match: exit 5": X,
    },
    "C241": {
        "`x` on an `approved`, `skipped` or `applied` create: exit 5": X_REFUSED,
        "`x` on a row that was so left with its match: exit 5": X,
    },
    "C242": {
        "`x` on an `unverified` create: exit 5": X_REFUSED,
        "`x` on an `unverified` `chosen` match: exit 5": X,
        "`x` on either with the create's account typed over: exit 5": X,
    },
    "C243": {"an own account typed over an `unverified` row, `?`: exit 5": X},
    "C244": {
        "no row line, no candidate line, nothing in the record": REJECTED_ROW,
        "the same after the next `propose`; the row stays `rejected`": REJECTED_ROW,
    },
    "C245": {
        "`m` on Q: `approved`, a `chosen` match": CHOSEN_RECORDED,
        "then an earlier review's `?`: `pending`, the match cleared": RELEASED,
        "no approval is left in either review": RELEASED,
    },
    "C246": {
        "`rejected`, no candidate, the next `propose`: no row line": X,
        "K booked, the next `propose`: the row back, a new revision, K's line `-`": WRITER,
        "its offer `no_chosen_match`, `held_match` K's line with `search`": WRITER,
    },
    "C247": {
        "the row back `?`, a new revision, X's line alone, `-`; `full`, null": WRITER,
        "as written: nothing recorded": WRITER,
        "`m` on X: a `chosen` match": WRITER,
        "`2c3d4e` back: its entry offered under `no_create`": WRITER,
    },
    "C248": {
        "`?`, the booked destination, no comment, `no_chosen_match`, `[]`": WRITER,
        "no line for V, and nothing of its account in `shown`": WRITER,
        "`a` as written: a reapproval": WRITER,
        "the new account typed over, `a`: exit 5": WRITER,
    },
    "C249": {
        "F1 changed between the checks, a journal there: exit 4": WRITER,
        "the same with `--check`: exit 5": WRITER,
    },
    "C250": {
        "a row line twice under another version: exit 5": VERSION_GATE,
        "F1 as written under another version: exit 3": VERSION_GATE,
        "C142's file under another version: exit 5": VERSION_GATE,
        "the multi-currency account typed over: exit 5": VERSION_GATE,
    },
    "C251": {
        "D has lost its `autobook-id`, U4 with `u` on D: exit 5": JUDGEMENT,
        "Z edited too, U4 with `u` on Z: exit 5": JUDGEMENT,
        "F edited, U3 with `u` on F: exit 5": JUDGEMENT,
    },
    "C252": {
        "listed, `?`, with the booked destination, no comment and no line": WRITER,
        "`no_chosen_match`, `[]`, its source in `shown.exact`, empty": WRITER,
        "`a`: a reapproval": WRITER,
    },
    "C253": {
        "`?` with the booked destination, one `FX gate:` comment, recorded too": WRITER,
        "both lines `-`, V's an `e` with its comment; in `shown`; `no_chosen_match`": WRITER,
        "`a`: a reapproval": WRITER,
    },
    "C254": {
        "`?` with the booked destination, one `FX gate:` comment, recorded too; `full`": WRITER,
        "`a`: exit 5": WRITER,
        "`s` or `?`: nothing recorded": WRITER,
        "without a candidate: listed all the same, `no_chosen_match`": WRITER,
    },
    "C255": {
        "`a` on a row whose gate result is another: left out, reported": RESULT_CHANGED,
        "that row stays `pending`, no approval": RESULT_CHANGED,
        "the rest of the file is recorded": RESULT_CHANGED,
    },
    "C256": {
        "the same `a` before: it stays `approved`, as it was, and is reported": tg(
            "test_an_approved_row_whose_result_changed_says_how_to_withdraw_it"
        ),
        "`s` before: it stays `skipped`, and is reported": tg(
            "test_a_skipped_row_whose_result_changed_is_not_sent_to_a_new_review"
        ),
        "a split edited at the account that changes: approved, then `pending`, reported": tg(
            "test_an_approved_split_goes_only_where_the_file_books_another"
        ),
        "edited at the other account, as in the case: the same, and no approval is left": X,
        "each time, the rest of the second file is recorded": X,
    },
    "C300": {
        "a byte order mark, or CRLF: exit 5 at line 1": ABUSES,
        "a tab, or bytes that are not UTF-8: exit 5 at their line": ABUSES,
        "a NUL or U+202E in a description: exit 5 at its line": X,
        "no final LF: exit 5 at the last line": ABUSES,
        "a comment line of 8193 bytes: exit 5 at it": ABUSES,
        "a file far over 4,194,304 bytes: exit 5 at the line that crosses it": ABUSES,
        "a file one byte over it: the same": X,
    },
    "C301": {
        "a comment line of exactly 8192 bytes: the same decisions": X,
        "a file of exactly 4,194,304 bytes: the same decisions": X,
    },
    "C302": {
        "the line at most 4096 bytes, `…` after a whole character": td(
            "test_a_long_description_round_trips"
        ),
        "as written: accepted": td("test_a_long_description_round_trips"),
    },
    "C303": {
        "a file over 4 MiB: exit 2, nothing written or recorded": td(
            "test_a_review_too_large_to_read_back_is_not_written"
        ),
        "a rule ID too long for its comment line: the same": X,
    },
    "C304": {
        "without line 1, or an unrecorded review: exit 3": NOT_CURRENT,
        "a ULID in lower case, two spaces before it, a word after it: exit 3": X,
        "an empty file: exit 3": X,
    },
    "C305": {
        "three spaces after the ULID: the same decisions": X,
        "without line 2: the same decisions": X,
    },
    "C306": {
        "line 1 is `# autobook-review ` and the review's ID, no proposal ID": COMMAND,
        "line 2 names the columns": GOLDEN,
        "`version_tuple` is `NULL`": COMMAND,
    },
    "C307": {
        "the lines in reverse order: the same decisions": td(
            "test_reordered_and_deleted_rows_parse_to_the_same_decisions_by_id"
        ),
    },
    "C308": {
        "the IDs are lengthened until they tell the rows apart": tf(
            "test_row_ids_are_lengthened_until_they_tell_the_rows_apart"
        ),
        "that file as written: the five rows decided as E7's": X,
    },
    "C309": {
        "`khpv4y`, `HPV4Y`, `.01`, `.10000`, a line `.m12`: malformed, exit 5": ABUSES,
        "`8KHPV4Y`, a longer ending of the row's own ID: unknown, exit 5": ABUSES,
        "`ZZZZZZ`: unknown, exit 5": ABORTS,
    },
    "C310": {
        "a row line twice: exit 5 at the second": ABORTS,
        "a posting line twice: exit 5 at the second": ABORTS,
        "the postings without their row line: exit 5 at `.0`": ABORTS,
    },
    "C311": {
        "a row that the review does not list: exit 3": NOT_CURRENT,
        "a row proposed again since: exit 3": NOT_CURRENT,
    },
    "C312": {
        "the row proposed again, left out: not decided": td(
            "test_a_re_proposed_row_the_file_omits_is_not_decided"
        ),
        "the other rows are decided": X,
    },
    "C313": {
        "a file character by character, its rows handed over in any order": GOLDEN,
        "rows of one date stand by proposal ID": X,
        "an empty name: the line ends with `(none)`": X,
    },
    "C314": {
        "by date, then the line of kind `e` before that of kind `m`": X,
        "the posting lines of each directly below it": X,
    },
    "C315": {
        "every run of spaces pulled together to one: the same decisions": X,
        "four spaces between each number and its currency: the same": X,
        "spaces at the start and the end of a line: the same": X,
        "a blank line, a line of spaces and a line `# note`: the same": X,
        "without any description: the same": X,
    },
    "C316": {
        "a no-break space after a row ID: exit 5, a malformed ID": ABUSES,
        "a space before `# note`: exit 5, a malformed ID": X,
    },
    "C317": {
        "`-42.90`, `+42,90`, `42,90`, `-42,9`, `-42,900` on a row: exit 5": X,
        "its currency as `eur`: exit 5": X,
        "`-1.189,00` on the split row: exit 5": X,
        "a word after a part's account: exit 5": X,
    },
    "C318": {
        "a split the user writes: a create of it": td(
            "test_a_split_the_user_writes_is_recorded_as_saved"
        ),
        "a part with one decimal, or in USD: exit 5 at it": WRITTEN_ABORTS,
        "a part as `030,00`, `+30,00` or `30.00`: exit 5 at it": X,
    },
    "C319": {
        "one row on one line, U+FFFD in place of the line break": tf(
            "test_hostile_staged_text_renders_its_row_on_one_line"
        ),
        "as written: one row, and none that the memo names": td(
            "test_a_memo_with_an_injected_row_round_trips_as_one_row"
        ),
    },
    "C320": {
        "a Greek letter in the account, at `a`: exit 5, no such account": ABUSES,
        "a Cyrillic one, at `a`: exit 5": X,
        "either at `?` or `s`: exit 5": X,
    },
    "C321": {
        "U+FFFD in place of both characters in the account column": X,
        "the same in the `knn:` comment": X,
        "the name keeps its two spaces": X,
    },
    "C322": {
        "a destination with U+202E, every gate passed: `?`": ex(
            "test_c322_an_account_that_escaping_changes_is_never_marked_a"
        ),
        "one named `(none)` or `(split)`, every gate passed: `?`": NEVER_MARKED,
    },
    "C323": {
        "the account left as shown: a create to the staged one, no correction": td(
            "test_an_untouched_account_column_records_the_staged_account"
        ),
    },
    "C324": {
        "`a`, the split as proposed: to the staged accounts": td(
            "test_an_untouched_account_column_records_the_staged_account"
        ),
        "`a`, only the amounts changed: still to the staged accounts": tr(
            "test_c324_an_untouched_part_of_an_edited_split_keeps_its_staged_account",
            "test_c324_the_ledger_opens_the_account_of_an_untouched_part",
        ),
        "also where the ledger has an account spelled as it is shown": tr(
            "test_c324_an_untouched_part_of_an_edited_split_keeps_its_staged_account"
        ),
    },
    "C325": {
        "`(none)` over a row's account, at `?`: undecided": X,
        "`(none)` over a row's account, at `a`: exit 5": ABORTS,
        "`(none)` over the account of a part: exit 5": tr(
            "test_c325_none_typed_over_the_account_of_a_part_still_aborts"
        ),
        "an account over `(split)`: exit 5": ABORTS,
    },
    "C326": {
        "`rule`, `queued:` and `FX gate:`, directly above the row": X,
        "with a no-create offer: `rule`, `queued:`, the no-create comment": X,
        "with an offered match: those three, then its comment": X,
    },
    "C327": {"one annotation line with both notes, the number first": X},
    "C328": {
        "the two accounts in the order given": X,
        "one account with the score 1: `1.00`": X,
    },
    "C329": {
        "the hint below the method and above the queue reason": DOC_HINT,
        "no document content in the file, staging, the logs or an error": DOC_HINT,
    },
    "C330": {
        "no comment line but line 1: the same decisions": X,
        "a line `#   doc 4711` added, then changed: the same decisions": X,
    },
    "C331": {
        "C300, C309, C316 and C320, as `ABUSES` has them: line and reason": ABUSES,
        "C309, C310, C325, C335, C336 and C344, as `ABORTS` has them": ABORTS,
        "C318, C335, C336, C348 to C350, on a split the user writes": WRITTEN_ABORTS,
        "C304, without line 1 or an unrecorded review, and C311": NOT_CURRENT,
        "C360, C361 and C372": ROW_PLACEHOLDER + PART_PLACEHOLDER + SHOWN_PLACEHOLDER,
        "C364 to C370, and C376 where it is G5": tr(
            "test_c364_a_with_an_account_typed_over_is_refused",
            "test_c365_a_after_a_confirm_is_refused",
            "test_c366_a_after_s_is_refused",
            "test_c367_a_create_recorded_while_offered_is_not_recorded_again",
            "test_c368_a_after_the_match_was_given_up_is_refused",
            "test_c369_a_that_would_only_queue_the_row_is_refused",
            "test_c370_a_beside_an_offered_entry_the_row_was_not_matched_to_is_refused",
            "test_c376_each_entry_of_an_offered_line_counts",
            "test_c376_g5_is_reported_where_g3_refuses_too",
            "test_c376_g4_is_reported_where_g5_refuses_too",
        ),
        "C353": PREVIOUS_SPLIT,
        "C317, C332, C338 to C342, C345, C351, C359, C373, C376 where it is G4": X,
        "each other refused file of those cases that is `untested` there": X,
    },
    "C332": {
        "no line 1, and a tab in the last line: exit 5, the tab": X,
        "a tab, and a line of 8193 bytes after it: exit 5, the long line": X,
        "an unknown ID above a row proposed again: exit 5, the unknown ID": X,
        "a row proposed again above an unknown ID: exit 3, that row": X,
        "an unknown account above a line that is there twice: the second line": X,
        "an unknown account below another date: exit 5, the date": X,
    },
    "C333": {
        "no row to list: exit 1, nothing written or recorded": tf(
            "test_with_no_pending_rows_there_is_nothing_to_do"
        ),
        "a row it cannot show: exit 2, the proposal ID and nothing else": tf(
            "test_a_row_that_cannot_be_shown_is_named_by_its_proposal_id"
        ),
        "a proposal ID that is not a valid one is not named": tf(
            "test_a_row_that_cannot_be_shown_records_nothing_and_names_nothing"
        ),
    },
    "C334": {
        "a line over 4096 bytes: its columns whole, `…` as the description": X,
        "as written: accepted": X,
    },
    "C335": {
        "the source account typed over a row's, at `a`: exit 5 at it": ABORTS,
        "the source account typed over a row's, at `?` or `s`: exit 5": X,
        "the source account typed over a proposed part's, at each: exit 5": X,
        "a written part to the source account, at `a`: exit 5 at it": WRITTEN_ABORTS,
        "a written part to the source account, at `?` or `s`: exit 5": X,
        "a written part to an Equity account, at `a`: exit 5 at it": WRITTEN_ABORTS,
        "a written part to an Equity account, at `?` or `s`: exit 5": X,
        "a row proposed to its source account is shown `?`": NEVER_MARKED,
        "that row as written: undecided; with `a`: exit 5": X,
    },
    "C336": {
        "a line `.0` added to a plain row: exit 5 at it": ABORTS,
        "a written split, the account left on the row line: exit 5": X,
        "`(split)` with no posting line: exit 5": X,
        "a written split without `.0`: exit 5": X,
        "a written split without `.2`, so of one part: exit 5 at the row": WRITTEN_ABORTS,
        "a written split with `.2` as `.3`: exit 5 at it": WRITTEN_ABORTS,
    },
    "C337": {
        "standard output fails part-way: exit 2, nothing of the row named": X,
        "the review is recorded all the same": X,
        "what was written is the first part of the file": X,
    },
    "C338": {
        "`8KHPV4Y`, which ends an unlisted row's ID too: exit 3": X,
        "E7 as written beside that row: accepted, `KHPV4Y` is the listed one": X,
    },
    "C339": {
        (
            "written `a`; as written and to another account: the proposed split; `42,91 EUR`:"
            " exit 5 at the row line; as two parts: the split the user wrote"
        ): ex("test_c339_a_split_of_one_part_is_approved_only_as_it_was_proposed"),
    },
    "C340": {
        "as written, at `?` and `s`: the parser takes it": tr(
            "test_c340_a_split_left_as_written_is_refused_only_at_a"
        ),
        "those files recorded: undecided, and `skipped`": X,
        "as written, at `a`: exit 5, at the row line or at `.1`": tr(
            "test_c340_a_split_left_as_written_is_refused_only_at_a"
        ),
        "the amounts changed, at each, an Equity account too: exit 5 at `.1`": tr(
            "test_c340_an_untouched_part_of_an_edited_split_is_checked_at_every_status"
        ),
    },
    "C341": {
        "as written, the row's account gone: exit 5 at it": X,
        "`?` on that row: accepted": X,
        "`s` on that row: accepted": X,
        "the row applied before, as written: nothing changes": X,
    },
    "C342": {
        "the offer `fx_confirmation`: exit 5": tg(
            "test_an_fx_gated_row_takes_no_split_of_the_users"
        ),
        "the offer `no_create_multi`, at `?`: exit 5": X,
        "a recognised trade line: exit 5": X,
        "`m` on the candidate line: exit 5": X,
        "the offer `full`, `a` and `-`: read as a create of the split": tg(
            "test_a_row_with_another_ground_for_a_match_takes_a_split"
        ),
        "that create recorded: `approved`, the split as written": X,
        "a possible FX leg, no search on record: an approved create": tg(
            "test_a_split_written_on_a_row_the_gate_queued_is_approved"
        ),
        "beside a candidate and a `shown`: read as not to be approved": tg(
            "test_a_split_written_beside_a_shown_candidate_is_kept_and_not_approved"
        ),
        "that file recorded: `pending`, the edit kept": X,
        "a part to the account of two currencies: exit 5 at the row line": tg(
            "test_a_part_into_an_account_of_two_currencies_refuses_the_file"
        ),
        "a part of unknown currency: `pending`, the edit kept, the rest recorded": X,
    },
    "C344": {
        "as written: accepted, undecided": X,
        "another account typed over, at `a` or `?`: exit 5 at it": ABORTS,
        "another account typed over, at `s`: exit 5": X,
        "`(none)` typed over, at each: exit 5": X,
    },
    "C345": {
        "a line that ends before its account: exit 5": X,
        "only the account deleted: exit 5, the ledger has no such account": X,
    },
    "C346": {
        "the source account closed: every `a` queued, no approval": td(
            "test_a_create_whose_source_account_changed_since_staging_is_queued"
        ),
        "its `open` names no currency: the same": td(
            "test_a_create_whose_source_account_changed_since_staging_is_queued"
        ),
    },
    "C347": {
        "the posting line of a part: the whole account, no `…`": td(
            "test_a_split_to_a_very_long_account_round_trips"
        ),
        "that file as written, and with `a`: accepted, then `approved`": td(
            "test_a_split_to_a_very_long_account_round_trips"
        ),
        "a row line without a name ends with the account": td(
            "test_a_long_line_without_a_description_is_not_marked_as_cut"
        ),
        "a candidate's posting line: written the same, read as undecided": td(
            "test_a_candidates_long_posting_line_is_not_marked_as_cut"
        ),
        "that file recorded: accepted, the row undecided": X,
        "a candidate line without a narration ends with the account": td(
            "test_a_long_line_without_a_description_is_not_marked_as_cut"
        ),
    },
    "C348": {
        "`-42,91 EUR` on `.0`: exit 5 at it": WRITTEN_ABORTS,
        "`-42,90 USD`, or another account, on `.0`: exit 5 at it": WRITTEN_ABORTS,
    },
    "C349": {"a part of `0,00 EUR`: exit 5 at it": WRITTEN_ABORTS},
    "C350": {"the parts one cent off: exit 5 at the row line": WRITTEN_ABORTS},
    "C351": {
        "the account of a part closed: exit 5 at the row line": X,
        "the account of a part open for USD alone: exit 5 at the row line": X,
    },
    "C352": {
        "`no_chosen_match`, no candidate line, both accounts in `shown`": PREVIOUS_SPLIT,
        "the two comments, `?` and `(split)`, the earlier parts unchanged": PREVIOUS_SPLIT,
        "parts that do not sum to the row's amount: the same": PREVIOUS_SPLIT,
    },
    "C353": {
        "as written: exit 5 at the row line": PREVIOUS_SPLIT,
        "with `a`: exit 5 at the row line": PREVIOUS_SPLIT,
        "with `s`: exit 5 at the row line": PREVIOUS_SPLIT,
    },
    "C354": {
        "`.1` corrected, `a`: an approved create": PREVIOUS_SPLIT,
        "`.2` corrected, `a`: `pending`, the edit kept": PREVIOUS_SPLIT,
        "then `a` in the next review: an approved create": PREVIOUS_SPLIT,
        "the row and its posting lines deleted: undecided": PREVIOUS_SPLIT,
    },
    "C355": {
        "`a`: an approved create of the split as proposed": PREVIOUS_SPLIT,
        "as written: undecided": PREVIOUS_SPLIT,
    },
    "C356": {
        "beside two entries: not shown, each on a line, `-`": PREVIOUS_SPLIT,
        "an account of it closed: not shown": PREVIOUS_SPLIT,
        "over a lost `search` match: not shown": PREVIOUS_SPLIT,
        "two postings in the source account by now: not shown": PREVIOUS_SPLIT,
        "each of the four as written: undecided, the match kept": PREVIOUS_SPLIT,
        "in a later review of the approved row: not shown": PREVIOUS_SPLIT,
        "that one as written: the approval withdrawn": PREVIOUS_SPLIT,
    },
    "C357": {
        "three amounts typed over, one sum: an approved create": PREVIOUS_SPLIT,
        "two, so that the sum changes: `pending`, the edit kept": PREVIOUS_SPLIT,
    },
    "C358": {
        "a part added: `.1` and `.2` read as staged, `.3` as typed": tr(
            "test_c358_an_untouched_part_keeps_its_staged_account_beside_an_added_one"
        ),
        "an account typed over `.1`: read as typed": tr(
            "test_c358_an_account_typed_on_a_part_of_an_edited_split_is_judged_as_typed"
        ),
        "both files recorded: `approved`, with those accounts": X,
    },
    "C359": {
        "two parts shown alike, one deleted or only amounts changed: exit 5": tr(
            "test_c359_parts_shown_alike_are_read_as_text"
        ),
        "two parts to one such account: both read as the staged account": tr(
            "test_c359_parts_shown_alike_of_one_account_keep_it"
        ),
        "that file recorded: `approved`, with that account twice": X,
    },
    "C360": {
        "the account column holds `(none)`": ROW_PLACEHOLDER,
        "as written: undecided": ROW_PLACEHOLDER,
        "`a`: exit 5, no such account": ROW_PLACEHOLDER,
        "`a` with an account typed over: an approved create": ROW_PLACEHOLDER,
    },
    "C361": {
        "the part's account column holds `(none)`": PART_PLACEHOLDER,
        "as written: undecided": PART_PLACEHOLDER,
        "`a`: exit 5, no such account": PART_PLACEHOLDER,
        "`a` with an account typed over that part: an approved create": PART_PLACEHOLDER,
    },
    "C362": {
        "9999 parts: written, and accepted with `a`": tr(
            "test_c362_a_split_of_10000_posting_lines_is_written_and_read"
        ),
        "10,000 parts: exit 2, the proposal ID and nothing else": tr(
            "test_c362_a_split_of_10001_posting_lines_is_not_written"
        ),
    },
    "C363": {
        "10,000 postings: written, and accepted as written and with `a`": tr(
            "test_c363_a_candidate_of_10000_posting_lines_is_written_and_read"
        ),
        "10,001 postings: exit 2, the proposal ID and nothing else": tr(
            "test_c363_a_candidate_of_10001_posting_lines_is_not_written"
        ),
    },
    "C364": {
        "`a` with an expense typed over: exit 5, take a new review": tr(
            "test_c364_a_with_an_account_typed_over_is_refused"
        ),
        "that review: H not offered, and `a` a confirm of it": tr(
            "test_c364_a_with_an_account_typed_over_is_refused"
        ),
        "that review's `held_match` names H with `search`": X,
        "`a`, an own account typed over: no approval, the edit and the match kept": tr(
            "test_c364_an_edit_that_changes_a_search_is_kept_and_creates_nothing"
        ),
    },
    "C365": {
        "`a` after a confirm, with `m` or `a`: exit 5, the confirm stays": tr(
            "test_c365_a_after_a_confirm_is_refused"
        ),
        "as the message says: the approval withdrawn, the row listed again, H not offered": tr(
            "test_c365_a_after_a_confirm_is_refused"
        ),
    },
    "C366": {
        "`a` after `s`: exit 5, run `autobook propose` first": tr(
            "test_c366_a_after_s_is_refused"
        ),
        "after it a new review lists the row": tr("test_c366_a_after_s_is_refused"),
    },
    "C367": {
        "the create recorded while H was only offered stays": tr(
            "test_c367_a_create_recorded_while_offered_is_not_recorded_again"
        ),
        "the same file again: exit 5, as for an `approved` row": tr(
            "test_c367_a_create_recorded_while_offered_is_not_recorded_again"
        ),
    },
    "C368": {
        "`m`, given up again, then `a`: exit 5": tr(
            "test_c368_a_after_the_match_was_given_up_is_refused"
        ),
    },
    "C369": {
        "`a` where L1 would only queue the row: exit 5": tr(
            "test_c369_a_that_would_only_queue_the_row_is_refused"
        ),
    },
    "C370": {
        "`decide --check` accepts the `a` while H is only offered": tr(
            "test_c370_a_beside_an_offered_entry_the_row_was_not_matched_to_is_refused"
        ),
        "that `a` once H is a regular match: exit 5": tr(
            "test_c370_a_beside_an_offered_entry_the_row_was_not_matched_to_is_refused"
        ),
        "`a` from a new review: accepted": tr(
            "test_c370_a_beside_an_offered_entry_the_row_was_not_matched_to_is_refused"
        ),
        "H deleted: an approved create": tr(
            "test_c370_a_beside_an_offered_entry_that_is_gone_is_a_create"
        ),
    },
    "C371": {
        "the row's column holds `(none)`, and `a` needs an account": NONE_SHOWN,
        "on a split: an account on `.1`, another account on `.2`": tr(
            "test_c371_the_comment_tells_the_parts_of_a_split_apart"
        ),
        "beside a match that has a copy: an account too": tr(
            "test_c371_the_comment_of_a_match_with_a_copy_asks_for_an_account"
        ),
        "with those accounts typed over, `a`: an approved create": NONE_SHOWN
        + tr("test_c371_the_comment_tells_the_parts_of_a_split_apart"),
    },
    "C372": {
        "as written: undecided": SHOWN_PLACEHOLDER,
        "`a`: exit 5, no such account": SHOWN_PLACEHOLDER,
        "`a` with an account typed over: an approved create": SHOWN_PLACEHOLDER,
    },
    "C373": {
        "`.1` deleted and the rest renumbered, at each: exit 5 at `.1`": tr(
            "test_c373_a_part_under_another_number_is_read_as_text"
        ),
    },
    "C374": {
        "the user's split on a row named `(split)`: an approved create": tr(
            "test_c374_a_split_written_on_a_row_whose_account_is_named_split_is_read"
        ),
        "the same from a review that shows the name itself": X,
    },
    "C375": {
        "left out, `?`, `s`, an own account typed over: nothing created": tr(
            "test_c375_a_decision_that_creates_nothing_is_recorded"
        ),
        "a part whose gate result is new: left out, or its edit kept": tr(
            "test_c375_an_a_whose_gate_result_is_new_is_recorded"
        ),
        "an `applied` or `unverified` row: accepted, the row as it was": tr(
            "test_c375_an_a_on_a_row_already_booked_is_recorded"
        ),
        "the `unverified` one is approved again in that review's record": X,
        "`a` over a ledger that cannot be searched: exit 2": tr(
            "test_c375_an_a_that_would_create_is_not_recorded_unsearched"
        ),
        "`m` on H: a `chosen` match on H": tr("test_c375_m_on_the_entry_is_a_match"),
        "`a` on a row matched to another entry: a confirm of that one": tr(
            "test_c375_an_a_that_confirms_another_entry_is_a_confirm"
        ),
    },
    "C376": {
        "H and its copy on one line, either deleted: exit 5 under G5": tr(
            "test_c376_each_entry_of_an_offered_line_counts"
        ),
        "C233's third copy: G3 alone, then G5": tr(
            "test_c376_g5_is_reported_where_g3_refuses_too"
        ),
        "matched to another entry, an account typed over: G5": tr(
            "test_c376_g4_is_reported_where_g5_refuses_too"
        ),
        "that other entry deleted: G4": tr("test_c376_g4_is_reported_where_g5_refuses_too"),
    },
}
