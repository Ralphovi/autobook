---
created: 14.10.2026 23:50
type: architecture
status: living
tags:
  - architecture
  - security
  - threat-model
---
# 14. Threat model

> Living document, **v0**. Hardens as surfaces are built. The reporting process
> and scope are in [`SECURITY.md`](../../../SECURITY.md); this chapter is the model
> behind it. The design it models is
> [proposal 0005](../proposals/draft/0005-beancount-ledger.md).

Autobook's threat model is unusual for a small tool: most of the harm it can do
needs **no attacker**. A converter bug, a bank changing its memo format, a
careless rule pack, an overconfident model or an editor with unsaved changes can
each produce a wrong ledger without anyone intending it. Those are treated as
threats here, alongside the conventional ones.

Terms: the **ledger** is the user's Beancount plain-text ledger, a main file and
the files it includes. The **owned file** is the one included file Autobook may
write. The **driver** is the separate program that gets statements, converts
them to OFX and calls Autobook's commands. A **statement** is one OFX file the
driver hands over.

## 14.1 Assets

| Asset | Why it matters |
|-------|----------------|
| The ledger's integrity: the main file and every file it includes | A wrong booking misreports silently for years and may reach a tax filing. Autobook reads all of these files and must change none of them |
| The owned file | The only file Autobook writes. It holds every entry Autobook created, and the user or Fava may edit it too |
| Bank statements and memos | Counterparty names, IBANs, employers, Art. 9 special-category data. They reach Autobook as OFX files |
| Bills and invoices in paperless | Same, in more detail: line items, addresses, medical and legal providers |
| Staging store and review files | Derived from both of the above |
| User rules and correspondent associations | Encode who the user pays — personal data |
| The chart of accounts | Account names such as `Kirchensteuer` are Art. 9 data themselves |
| Credentials | paperless token, model API key |
| Shared rule packs | Influence what is written to every user's ledger |

## 14.2 Trust boundaries

- **The user's machine** — Autobook (one process), the ledger files, staging,
  configuration. Trusted.
- **The driver and the converter plugins** — a separate project that runs
  ofxstatement and hands over OFX files and an optional producer string. Trusted
  code that Autobook does not control and cannot inspect: Autobook checks a
  statement for consistency, not for how it was produced.
- **Statement content** — untrusted: a memo is arbitrary text written by a
  counterparty.
- **The ledger's other writers** — the user's editor, Fava, and any Beancount
  plugin the ledger loads. Trusted, but concurrent: there is no lock, and a
  plugin may change entries at load time.
- **paperless-ngx** — the user's own service, but its metadata may be
  model-generated. Trusted for availability and storage, **not** for the
  correctness of extracted fields.
- **The model backend** — local by default; a remote one is opt-in. Untrusted
  for confidentiality (remote) and for output correctness (any).
- **Rule packs** — third-party data; untrusted until pinned or signed and
  validated against local history.
- **Dependencies** — imported libraries must be licence-compatible with GPLv2,
  because Beancount is GPL-2.0-only (Autobook is GPL-2.0-or-later, ADR-0005).

## 14.3 Threats and mitigations

| Threat | Class | Mitigation |
|--------|-------|------------|
| Writing while an editor or Fava holds unsaved changes to the owned file: on save, the editor may overwrite the batch | Integrity, accidental | Not prevented — Beancount has no lock. Fava notices the change and reloads; an editor that does not warn overwrites. Detected afterwards: `autobook status` and the next run report proposal IDs that staging holds as applied and the ledger lacks; nothing is re-created silently. Residual, see 14.4 |
| A ledger file changes between Autobook's read and its replace | Integrity, accidental | The SHA-256 of every loaded file is taken at read and compared again before the replace; any difference stops the run with nothing written (exit 4) |
| Two Autobook runs write at once: both pass the compare, and the second replace discards the first batch | Integrity, accidental | `propose`, `apply`, `undo` and `decide` hold Autobook's own writer lock from before the first read until staging is updated; a run that cannot take it writes nothing (exit 4) |
| An editor or Fava saves the owned file between Autobook's last re-hash and its replace | Integrity, accidental | The replace is an atomic exchange (`renameat2` with `RENAME_EXCHANGE`), not a rename: what was swapped out is hashed, and if it is not the content the batch was rendered from, Autobook exchanges back and writes nothing (exit 4). The journal records where the swapped-out content is, so a crash right after the exchange is caught the same way on recovery. Exchanging back is checked too; a second save in between stops the run with every version kept as a file and the conflict reported. A displaced version is never deleted. Where the exchange is unavailable, `apply` refuses |
| A partial write: a crash or a full disk while the owned file is being written | Integrity, accidental | The new content goes to a temporary file in the same directory, is flushed to disk and exchanged with the owned file in one checked atomic exchange (never a plain rename), so no reader sees a half-written file; the previous content is kept as a pre-image, never deleted, and restored on any failure |
| An editor still holding the old owned file writes to it after the exchange | Integrity, accidental | That write lands in the swapped-out file, which is never deleted: it is the batch's pre-image from the start (the exchange's temporary file is given its unique final name beforehand), its hash is recorded in staging, and `autobook status` reports a pre-image whose content changed since |
| Memo text in the rule candidate file of `autobook trial mine` adds a line, a column or a candidate | Integrity, hostile counterparty | The match and every shown token are JSON strings, with control, format and line-separator characters escaped, the tokens of a stale rule's `disagrees` rows, from staging's raw memos, as well as the corpus's; candidates are read by ID, never by position; every measured column, the ID and the header's bars are bound by a check value (against a slip, not a forger); the command parses its own output before it replaces `--out` |
| The rule candidate file, which holds tokens, creditor IDs and accounts, leaks | Confidentiality | A new file, mode `0600`, moved over `--out`; nothing of it is printed. The one rule ID printed is that of a rule the command does not offer: a stale rule mining no longer finds, or a rule offered only flagged (a stale rule, or a rule review corrected that the rules file lacks) whose line the user rejected at the same held-out numbers, and only where it has the form of a mined rule's, `mined-` and a hash of its candidate, which shows no token, creditor ID or account; a stale rule whose ID is the user's own label is counted, never named |
| `trial mine --out` replaces the user's rules file or the staging store | Integrity, accidental | Refused before anything is written when `--out` leads to the same file (device and inode) as the rules file, the default rules file or the store |
| A mined rule reaches the rules file without the user's decision | Integrity, accidental or hostile counterparty | The only route is a line marked `a` in the candidate file that `autobook rules accept` takes back, checked as the review file is (§12) and refused whole on any bad line. The rule is `auto` only where the held-out numbers of that rule alone meet both bars, and never with an edited target. Memo text goes into the rules file as TOML strings with non-showing characters escaped, so a memo cannot add a table or a key, and a pattern is the literal form of its token. A saved offer of an accepted rule is refused. A rule review corrected since its acceptance loses `auto` without the file being edited (proposal 0004 §4): it is offered again only on a line flagged `stale:N:C`, bound by the check value to its acceptance count and its correction count, on numbers that count each correction as a miss; accepting it again appends nothing where the file holds the rule, lifts the suspension only where those numbers meet both bars and never raises a written `auto = false`. Such a line is refused where the rule has been accepted or corrected since it was written, was accepted and is no longer in the file, or differs there from the mined rule, where its target was edited, and where a bar in the file's header is below the one the rule's latest acceptance was held to, so a saved offer cannot recreate a deleted rule or lift a suspension on numbers that never saw a later correction, and bars lowered once a miss was seen cannot lift it either. An unflagged line of a rule review has corrected is refused whether or not the file holds the rule, so neither the replay that records a rule a kill left nor one that appends it again after the user took it out puts it in force on numbers that never saw the correction: such a rule is offered flagged `stale:0:C`, and appended from that line only where the file lacks it and it was never accepted. No acceptance of such a rule lifts its suspension, and one appended from that line is `auto = false`: with no acceptance record there were no bars to hold that line to, and each later acceptance is held to the bars of that one, which were chosen with the corrections in view, so bars lowered once a miss was seen cannot lift it in one step or two. The two messages of `rules accept` that name a rule, the notes that a rule written `auto = false` meets both bars and that a rule review corrected before any acceptance meets them but stays suspended, name a mined rule's ID, a hash only |
| An editor saves the rules file while `rules accept` appends to it | Integrity, accidental | One `O_APPEND` write, one call and never a second for the rest, never a rewrite or a rename; after it the descriptor is read with `pread` alone, so nothing but the write moves its offset. Before the write, the path must name the descriptor's file and hold the bytes read. Before the commit, the path is asked and then the content read in one `pread`, the last call on the file: a save in place before that read, or by rename before the path is asked, exits 2 and records nothing. A call that does not commit takes its write back, under the staging lock, only where the path still names the file it wrote to and that file holds exactly the bytes read and the part of the block the descriptor's offset says the write got in. Anything else is left: a save made after the write is never cut, and where the bytes are ambiguous the save wins. Four windows stay open, W1 to W4, and no planned mechanism closes them, see 14.4 |
| A second `rules accept`, a Ctrl-C, SIGTERM, SIGHUP or a kill leaves the rules file and staging out of step | Integrity, accidental | The write is inside one staging transaction, which a second run cannot take (exit 2), and each line is decided from the acceptance records read under its lock. `propose` reads the rules file it decides by under that lock, so no row is classified by the block of a call that still holds its transaction. It can read the block where the lock is gone and the block is not: after a full disk ended the transaction, until the lock is taken again, or where the block stays (a kill, a take-back that was not made). A record is committed only for a rule the final check found in the file. SIGTERM and SIGHUP are handled as Ctrl-C from just before the write until `COMMIT` has returned or the take-back has finished: the same take-back, `interrupted`, exit 128 and the signal's number; a further signal once a take-back has begun is dropped, and one handled after `COMMIT` returned changes nothing; one handled once the records and the final check are done, with `COMMIT` next, is held, never raised, so that it changes nothing where `COMMIT` returns and ends the call `interrupted` only once the take-back of a failed `COMMIT` is done. What can be left is a rule at the end of the file without a record, which the same candidate file records when run again, appending only the rules the file lacks, if each rule in the file equals the one it would append field for field; the exit-2 message says when rules of the block may have been left, from what the rules path names at the end, and says to fix or remove the end of the file first where it does not load. The append is taken back only under the staging lock: where an error such as a full disk ends the transaction and gives the lock up, the lock is taken again first, and where another run recorded one of the rules meanwhile, the append stays. The acceptance records are looked at before the rules are compared, so a saved offer of an accepted rule is refused as accepted, also after the user edited the rule. A kill no handler sees after the write (W3) can leave the start of a rule, written so that it does not load as a rule with a field missing (14.4) |
| A split row is approved with postings the user never saw | Integrity, accidental | Every posting of a `create_split` row is stored in staging and shown in the review file; the parser checks that all postings, the source posting included, sum to exactly zero |
| A written batch that does not load as intended | Integrity, accidental | Read-back: the ledger is loaded again and every created row's proposal ID must appear exactly once with the approved date, accounts and amounts, and every matched row's recorded entry must still be present; no new load error; no byte before the appended entries and no other file changed; balances moved by exactly the sum of the postings written. On failure the previous file is restored (exit 6) and nothing is marked applied |
| A row approved without the user seeing it | Integrity, accidental | Only rows marked `a` in the saved review file are written, as shown; large-language-model (LLM) rows are never pre-marked before their precision is measured |
| A crash after the replace leaves a batch in the ledger that never passed its checks, and a later run accepts it because its IDs are present | Integrity, accidental | The batch journal, written and made durable (`fsync` of file and directory) before the replace, holding the complete baseline (every file's hash, the first load's errors, every account's balance): the next run validates the interrupted batch against that baseline or restores the previous content, also when another file changed meanwhile; if the file matches neither recorded hash it touches nothing and reports |
| Duplicate or lost entries after a crash | Integrity, accidental | Proposal-ID idempotency through `autobook-id` for created rows, staged content hashes for matched rows; re-runnable batches (section 8.2) |
| A posting pair off by less than Beancount's tolerance (half a cent) | Integrity, accidental | Autobook's own exact-sum check on every row: whole cents, summing to exactly zero, every posting with an explicit amount |
| A line matches a posting with the same number in another currency, on an account that holds several | Integrity, accidental | `match_existing` requires amount and currency to be equal, in the candidate search and again in the read-back |
| A matched entry is moved outside the date window, or otherwise stops qualifying, between proposal and apply | Integrity, accidental | The search is run again at apply and in the read-back; exactly one candidate must remain and it must be the recorded entry, otherwise the row is queued — also when a second candidate appeared |
| A transfer booked twice across two batches | Integrity, accidental | Source-account `match_existing` before classification; `transfers_pending`; an unmatched second side queues. Where the FX-leg gate holds one side for moving money into an imported account, every line of that account in the match window that moves it the same way queues, in any currency (proposal 0005 §7) |
| A matched entry is edited afterwards, and a later line with the same amount and currency would match it as its only candidate | Integrity, accidental | While the statement is open, the row returns to `pending` and is searched again; two lines on one entry leave the account short, so its closing balance is not asserted and the statement cannot complete. An entry on or before the account's bookmark is never a candidate; after completion `autobook status` reports a changed reconciled period |
| A classifier (or an untrusted model backend) proposes the source account as the destination, so the row nets to zero and the bank movement is absent while every balance check passes | Integrity, accidental or hostile backend | A created row may not post to its source account except through the source posting: such a proposal is queued, the parser rejects such an edit (exit 5), apply queues the row, and the read-back requires exactly one posting in the source account |
| The exchange makes the private ledger world-readable: the scratch file's inode, created under a `022` umask, replaces the owned file | Confidentiality | The scratch file is created `0600` and given the owned file's mode before the exchange, checked with `fstat` with the owner; an owned file with an ACL or extended attributes is refused; journal and staging are `0600` in a `0700` directory |
| The review file shows a bare number and the user approves the wrong currency on an account that holds several | Integrity, accidental | Every review row shows its currency; the strict parser rejects a currency that differs from staging |
| Undo deletes an entry the user wrote | Integrity, accidental | Undo removes an entry only when its `autobook-id` is the proposal ID of a row staged as `create` or `create_split` in that batch **and** the entry is in the owned file; both are asserted first. Nothing is ever written to a matched entry |
| Autobook changes something the user wrote | Integrity, accidental | Structural: it writes transactions only, into the owned file only, by appending; on undo it removes exact spans; the assertion "no byte before the appended entries changed, and no other file changed" checks it on every apply |
| An OFX file that is wrong but self-consistent: the conversion dropped a line and the balances still add up, or the file states no balances | Integrity, accidental | Balance check on admission (chained from the previous statement) and the closing-balance assertion after writing, both only where the statement states a closing balance; the both-ways overlap match where an admitted statement covers the same day; for a dropped line that changes the sum, the recheck of a later admitted closing balance whose interval the file fills (it rejects the file and holds the source; a dropped pair that nets to zero is caught only by the overlap match); elsewhere only the user's own `balance` assertions. Autobook does not second-guess a well-formed statement. Residual, see 14.4 |
| A malformed or inconsistent OFX file | Integrity, accidental | Admission is all or nothing per statement: a parse failure, a line without date, amount or currency, an amount not in whole cents, an unknown account ID, an undeclared currency, a failed balance check or an unresolvable overlap rejects the statement and stages no line of it (exit 7) |
| A driver or converter plugin that rewrites memos | Integrity, accidental | The memo must arrive unmodified; Autobook cannot verify that. Coverage-drop and LLM-fallback drift gates, and the producer string in the version tuple, are the only defence |
| A file planted beside the main ledger file runs code when Autobook loads the ledger: Beancount's `load_file` unpickles `.<name>.picklecache` from that directory, and rewrites or deletes it | Integrity and confidentiality, hostile | The reader calls Beancount's uncached loader and never reads, writes or removes a cache file; a test plants one and checks the directory is unchanged. The private loader name is why `beancount` is held below 4 |
| A file the ledger includes makes the load start a program or import code from elsewhere: an encrypted include is decrypted by running `gpg`, and `insert_pythonpath` in an included file puts that file's directory first on the import path before the ledger's plugins are imported | Integrity and confidentiality, hostile | Before loading, the reader reads every file the load will parse once, resolving includes as Beancount does, and refuses an encrypted file, anything other than a regular file (a FIFO would block the load; a device is refused from a `stat` before it is opened), one file reached under two names (a symlink or hard link an include pattern also matches, which would be counted twice), `insert_pythonpath` outside the main file, and `insert_pythonpath` in a main file named through a symlink whose directory is not the one that holds it (Beancount would import a plugin from the link's directory). Beancount then parses those bytes, so a file changed in between cannot slip past the checks, and the file hashes are of what was loaded; when a file appears or is saved during the load, the include tree is walked again after it and the load is retaken, up to three times, then refused. A ledger file the snapshot does not hold stops the load before Beancount opens it. The owned-file check opens the owned file once, without following a link in its name, and judges the file it opened: by that file's identity and the directory entry it is reached through, never by following the name again or by another look at the main file. Decryption during the load is refused as well. Loads run one at a time, because the reader swaps two Beancount functions while it loads |
| A user's Beancount plugin rewrites entries at load, so an entry does not read back as written | Integrity and availability, accidental | The read-back fails and the batch rolls back: loud, nothing wrong persists, but booking is blocked until the user resolves it |
| Misread bill total links the wrong bill | Integrity, accidental | Exact-amount matching against the bank line; confirmed correspondent association; duplicate documents dropped by checksum; one-to-one only |
| A bill without a correspondent, or with an unconfirmed one, decides an account | Integrity, accidental | It can only be a weak match: a hint line in the review file, never input to a rule |
| AI-applied tag drives a document-keyed rule | Integrity, accidental | `auto: false` by default and shadow mode per rule; the document history's actor (`System` or none = machine; a user accepting a suggestion counts as human-accepted, still shadowed) |
| Malicious or careless pack entry | Integrity, supply chain | Pinning or signing; ambiguity flags; per-user validation against the user's history before enabling; packs only propose and never bypass review |
| Prompt injection via memo text into the LLM tail | Integrity | Only a normalised merchant token is sent; temperature 0; output constrained to the live account list minus accounts not open on the line's date, accounts whose `open` directive does not allow the line's currency, and accounts under the Equity root; LLM proposals are never pre-marked before measured |
| Raw memo, IBAN or document content sent to a model backend | Confidentiality | Redaction at the adapter by type; documents never reach the adapter; tested at the boundary |
| A novel counterparty (a doctor, a lawyer) or an account name sent to a remote backend | Confidentiality | Local backend by default; a remote one gets only tokens matching a rule-pack entry or the user's allowlist, otherwise the LLM abstains; accounts cross as numeric indices |
| Personal data in logs, crash reports or committed fixtures | Confidentiality | Logs carry IDs and counts; the review file is written to standard output and kept by the driver, which should hold it under `$XDG_RUNTIME_DIR`, mode `0600`, and remove it afterwards; synthetic fixtures only |
| Personal data in a contributed pack | Confidentiality | Contribution emits pattern + category only; counterparty IBANs excluded structurally; human review at both ends |
| Credential leakage | Confidentiality | Secret Service only; never in config or repo |
| Over-broad paperless access | Confidentiality | Dedicated paperless user meant to see bill documents only. **[OPEN]** until D0: unowned documents are visible to every paperless user, so this holds only if every other document has an owner |
| An Apache-2.0 or GPLv3 dependency slips in | Licence, not ledger | Autobook imports `beancount` (GPL-2.0-only) and therefore may import only GPLv2-compatible libraries; it never imports `ofxstatement` (GPLv3). `nox -s licences` in the gate checks every installed runtime distribution; what only a dependency requires may stand as a reviewed, pinned exception (ADR-0005, ADR-0007) |
| A refusal blocks the user's bookkeeping | Availability | A refusal writes nothing of its own (a refused `propose` records only the source holds its admission would raise, proposal 0005 §9.3; a journal recovery `apply` completed before refusing its review file stands and is reported, §12); the ledger is a text file and stays usable in any editor and in Fava; proposals stay pending |
| Prompt injection through issue text into the repository's triage bot (mislabel, abusive comment, spend) | Integrity of the issue tracker | The model gets no tools and no token; its answer is validated against the label sets and the priority computed by code; the work is split in two jobs: `classify` holds `contents: read`, `issues: read` and `id-token: write`, calls the model and can write nothing to GitHub, and hands its plan on as an artifact; `apply` holds `contents: read` and `issues: write`, runs no model, treats the plan as untrusted data (only labels from the scheme, at most one of each kind, only `needs-triage` removed, an assignee from the owner table, the bot's own comment), re-reads the issue and skips it if a human set a priority, another run triaged it or its text changed since, sets labels and comment straight again if a write fails, and calls just the label, assignee and comment endpoints; a back-fill's `dispatch` job holds `actions: write` only to start one run per issue, and runs no model; no job holds both `issues: write` and `id-token: write`; the Claude API token is federated, short-lived and accepted only from `main`; a workspace spending limit caps cost (ADR-0003) |
| Financial data pasted into a public issue repeated by the triage bot, or sent on to its model | Confidentiality | An issue with a checksum-valid IBAN, a credential of a known shape or an account path under a standard top-level account is not sent to the model; reasons that repeat the issue (word runs, numbers, amounts, identifier-like tokens) are withheld, and all reasons are when the model flags financial data; the bot asks for a made-up example (ADR-0003) |

## 14.4 Residual and accepted risks

- **Local compromise.** An attacker with the user's session can read the
  ledger, paperless and staging directly. Out of scope; Autobook adds no new
  exposure beyond what the ledger files and paperless already store.
- **An edit lost under an open editor.** Compare-before-write sees only what is
  on disk. Unsaved changes in an editor are invisible to Autobook, and what
  happens on save is the editor's decision. Accepted; reported after the fact,
  never repaired silently. What Fava and common editors do is measured in
  milestone B0.
- **A wrong but self-consistent statement.** Autobook sees only the OFX file.
  Where it states no closing balance, or its balance agrees, a missing line is
  detected only where an admitted statement covers the same day (the both-ways
  overlap match) or a later admitted closing balance spans the file's days
  (its recheck at admission, or its closing-balance assertion after writing,
  proposal 0005 §5 and §10.3 step 7); elsewhere only the user's own `balance`
  assertions can detect it. A whole statement missing from a periodless source's
  chain (proposal 0005 §5) goes undetected when its lines sum to zero.
- **A matched entry edited afterwards.** While its statement is open, the row
  is searched again; the closing balance is the guard, so a statement without
  one waits for the next statement whose balance covers it. After completion
  the edit is the user's, and the bookmark check only reports it.
- **Staging is not an audit trail.** A completed statement's rows are removed;
  what happened is in the ledger and the user's version control of it. A lost
  store loses work in progress, source holds and measurements, never a
  booking or a bookmark, which are in the ledger.
- **A bookmark the user edits is believed.** It is the user's ledger; the
  bookmark check reports a balance that disagrees, and an invalid directive
  does not count.
- **A remote model backend sees allowlisted business-name tokens, account
  indices, amounts and signs.** Accepted when the user opts in; shown to the
  user exactly; avoided by the default local backend or no-AI mode.
- **A save of the rules file, or a kill, next to `rules accept`.** No lock binds an
  editor, and no planned mechanism closes these four windows: the writer lock of #38 binds
  Autobook only, and editors and Fava do not know it. Chapter 5 (*`autobook rules
  accept`*) names the same four. Outside them a save before the final check is caught
  (exit 2, nothing recorded), a save made after the write is never cut, SIGTERM and
  SIGHUP are handled as Ctrl-C, and a rule left at the end of the file is recorded by the
  same candidate file run again.
  - W1: a save after the final check (by rename, after the path was asked; in place, after
    the content was read) and before the commit is a later edit of a rule already
    accepted: if it drops the rule, staging still records it.
  - W2: a save in place after the take-back's last read and before its cut loses its
    bytes beyond the bytes read.
  - W3: a kill no handler sees after the write and before the commit or the take-back
    (SIGKILL, power loss, or any signal the command does not catch, SIGQUIT say) leaves
    the block, or the start of it after a short write, at the end of the file.
  - W4: a save in place between the check before the write and the write puts the block,
    or the start of it a short write got in, behind the save, where it is left.

  Where W3 or W4 leaves a file that does not load (the start of a rule after a short
  write, or the block behind a save that does not load with it, one whose last line is
  `rule = []` say), the user fixes or removes the end of the rules file and runs the same
  command again; where the process lives to tell it, its message says so. The key order
  makes a start of the block fail to load rather than load as a rule with a field
  missing.
- **Accounts without statement balances** have no admission-time balance check;
  only the both-ways overlap match, where their statements overlap.
  Shown as unprotected in the coverage report (`autobook status`).
- **Issue text sent to the triage bot's model provider.** Title and description of
  each public issue go to Anthropic's API unless they hold a checksum-valid IBAN, a
  credential of a known shape or an account path under a standard top-level
  account; a memo, amount or payee a reporter pasted is the accepted residual
  exposure (ADR-0003, #57).
- **A mix of files that never was the ledger.** The reader walks the include tree before
  the load and again after it, reading one file at a time, so saves that fall between its
  reads can leave a walk with versions of the files that were never on disk together. The
  re-walk of 14.3 catches this whenever the two walks read something different: it
  compares each file's bytes, identity (device and inode) and resolved path, not when it
  was written. It cannot see a mix that both walks read alike. Suppose two files are saved
  in place between the first walk's reads of them, starting with the one already read;
  both are restored in place, in reverse order, before the second walk; and the same saves
  happen again, in the same order, between the second walk's reads. Both walks then read
  one file's old text and the other's new, a pair that was never on disk together, and the
  load passes. Accepted, and the window stays open: no lock binds an editor or Fava, and
  comparing file timestamps as well, which could catch their saves, is not planned. The
  writer's lock (build step 5b, #38; not built) will close it only to Autobook's own
  writes, and only for a load made under the same lock: `propose`, `apply`, `undo` and
  `decide` are to take it, `autobook export` is not.
- **A plugin's own load can use Beancount's cache.** A plugin that calls
  `loader.load_file` loads a ledger of its own, outside the reader's loader. If a readable
  `.<name>.picklecache` is beside that ledger, the call can unpickle it, so a file planted
  there runs code; the call may also write or remove one. This is a narrow exception to
  the pickle-cache row of 14.3, which still holds for the reader's own load. The reader
  leaves the caching and parsing of such a load to Beancount, on purpose, but still keeps
  the call from running `gpg`. It does not refuse an encrypted file loaded this way. When
  Beancount parses the file, it does so as if it were plain text, and the plugin gets
  errors in place of its entries; the reader's own load reports them only if the plugin
  does. When a current cache answers the call, nothing is parsed: the plugin gets the
  cached entries, and no parse error unless the cache holds one. Accepted: a plugin is the
  user's own code in the reader's process, and the call is its choice.
- **Glob expansion over a symlink cycle.** An include pattern with `**` follows
  symbolic links, so two or more links that lead back up the tree can make the expansion
  grow until memory runs out. Accepted, same as Beancount, which expands the pattern
  the same way. The run hangs or dies, and the reader has written nothing.
- **An absolute include is read.** The reader accepts one, as Beancount does. The
  writer's preflight is to refuse it, because the writer's snapshot copy could not
  redirect it (build step 5b, #38; not built). Whether the reader should refuse includes
  that lead outside the ledger directory is #134. Accepted until then: reading the file
  changes nothing, and the user's own ledger names it.
- **An include pattern that matches the writer's files.** The writer reserves
  `.autobook-tmp-*` and `.autobook-preimage-*` beside the owned file. A pattern that
  matches hidden files there, `.*` say, would load a scratch file or pre-image along
  with the owned file and count the same entries more than once. The reader does not
  refuse such a pattern. Today Autobook creates neither file, because the writer is not
  built (build step 5b, #38). Once it is, its preflight refuses such a pattern, but only
  when Autobook writes: no planned check makes `autobook export` refuse one. Pre-images
  are kept on disk and never deleted by Autobook, so a pattern added after a write can
  make `export` load a pre-image and count its entries again, until a write refuses the
  pattern and the user removes it. Accepted: the pattern is the user's own, and `export`
  writes no ledger file.

## 14.5 Gaps

- **[OPEN]** Pack signing: mechanism not chosen.
- Tag provenance through the paperless audit log: answered.
  `GET /api/documents/{id}/history/` gives the actor; it needs
  `PAPERLESS_AUDIT_LOG_ENABLED` (default true), which D0 confirms.
- **[OPEN]** Paperless permissions: whether every other document has an owner,
  checked in D0.
- Abuse-case tests for the review-file parser: built, in `tests/test_decide.py`
  (a file or line over the limit, malformed and duplicated IDs, posting numbers
  out of range, accounts not in the chart, encoding tricks, a split that does not
  sum to zero).
- **[OPEN]** Abuse-case tests for the adapter boundary, to be written with the
  component.
- **[OPEN]** Path handling for the owned file. The design requires the owned
  file to be among the files the main ledger loads, and refuses the run
  otherwise (exit 4). It does not say what happens when the configured path is
  a symbolic link, or resolves outside the directory tree the ledger includes.
  No mitigation is specified yet.
- Where the review file lives is the driver's decision. Autobook checks the
  file it is handed back (a regular file, owned by the user, no group or
  other permission or ACL, the file itself not a symbolic link, on a listed
  local file system type; proposal 0005 §12)
  but cannot see where it was kept or whether it is removed: a driver that
  keeps it in a synced folder leaks it. Residual, the driver's duty.
  The hand-back check is built for `decide`: the refusals of access by mode or
  ACL, of another owner, of a symbolic link, a FIFO or another non-regular file,
  of an unlisted file-system type, of a file changed or replaced between the
  check and the read, and of a file the check cannot be made of, are tested in
  `tests/test_review_file_privacy.py`. No writer lock is taken between the check
  and the read until #38.
