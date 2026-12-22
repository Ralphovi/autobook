"""The paperless read client (`autobook.pipeline.paperless`) and its fake.

No Docker and no network beyond loopback: the tests start HTTP servers on 127.0.0.1
that answer in the shapes of paperless-ngx's REST API v10, with synthetic data only
(`tests/fakes/paperless_world.py`). What the real 3.3.0 does is checked in
`tests/live/test_paperless_client.py`.

The module under test and the fake are imported inside the test bodies, so that
without them each test fails on its own instead of the module failing to collect.
"""

# The imports of the code under test sit in the test bodies and their helpers (below).
# ruff: noqa: PLC0415

from __future__ import annotations

import dataclasses
import datetime
import decimal
import json
import logging
import socket
import threading
import time
import traceback
import urllib.parse
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from tests.fakes import paperless_world as world

TOKEN = "synthetic-token-0123456789abcdef"  # noqa: S105 - invented
TITLE = "SYNTHETIC-TITLE"
CONTENT = "SYNTHETIC-CONTENT"
# What no exception and no log record may ever hold.
FORBIDDEN = (TOKEN, TITLE, CONTENT)
ACCEPT = "application/json; version=10"
BILL_TYPES = ("Rechnung", "Gutschrift")
ALLOWED_TYPES = ("Rechnung", "Gutschrift", "Kontoauszug")
FIRST = datetime.date(2026, 1, 1)
LAST = datetime.date(2026, 2, 28)


# --- the loopback paperless -------------------------------------------------------


@dataclass
class Reply:
    status: int = 200
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)
    raw: bytes | None = None  # sent as it is, instead of an HTTP response
    delay: float = 0.0


def _json_reply(value: object) -> Reply:
    return Reply(body=json.dumps(value).encode(), headers={"Content-Type": "application/json"})


@dataclass(frozen=True)
class Request:
    method: str
    path: str
    query: dict[str, str]
    headers: dict[str, str]


class _Server(ThreadingHTTPServer):
    loopback: Loopback


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def _serve(self) -> None:
        url = urllib.parse.urlsplit(self.path)
        query = dict(urllib.parse.parse_qsl(url.query, keep_blank_values=True))
        request = Request(self.command, url.path, query, dict(self.headers.items()))
        loopback = self.server.loopback
        loopback.requests.append(request)
        reply = loopback.override(request) or loopback.paperless(request)
        time.sleep(reply.delay)
        if reply.raw is not None:
            self.wfile.write(reply.raw)
            self.close_connection = True
            return
        self.send_response(reply.status)
        for name, value in reply.headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(reply.body)))
        self.end_headers()
        self.wfile.write(reply.body)

    # Every method is recorded, so a request that is not a GET cannot go unseen.
    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = _serve

    def log_message(self, format: str, *args: Any) -> None:
        pass


class Loopback:
    """A paperless-ngx over the synthetic world, on a free port of 127.0.0.1."""

    page_size = 7  # small, so the bill query needs two pages

    def __init__(self) -> None:
        self.requests: list[Request] = []
        self.override: Callable[[Request], Reply | None] = lambda request: None
        self.audit_log_enabled = True
        self.prefix = ""
        self._server = _Server(("127.0.0.1", 0), _Handler)
        self._server.loopback = self
        self.port = self._server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )
        self._thread.start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()

    def paperless(self, request: Request) -> Reply:
        api = f"{self.prefix}/api/"
        route = request.path.removeprefix(api) if request.path.startswith(api) else ""
        reply = Reply(404)
        match route.strip("/").split("/"):
            case ["document_types"]:
                reply = self._named(request, dict(world.DOCUMENT_TYPES), {})
            case ["custom_fields"]:
                ids = {name: number for name, (number, _) in world.CUSTOM_FIELDS.items()}
                kinds = {
                    name: {"data_type": kind} for name, (_, kind) in world.CUSTOM_FIELDS.items()
                }
                reply = self._named(request, ids, kinds)
            case ["documents"]:
                reply = self._documents(request)
            case ["documents", number, "metadata"]:
                reply = self._metadata(int(number))
            case ["documents", number, "history"]:
                reply = self._history(int(number))
        return reply

    def _named(
        self, request: Request, ids: dict[str, int], more: dict[str, dict[str, str]]
    ) -> Reply:
        wanted = request.query.get("name__iexact", "").casefold()
        results = [
            {"id": number, "name": name, **more.get(name, {})}
            for name, number in ids.items()
            if not wanted or name.casefold() == wanted
        ]
        return _json_reply({"count": len(results), "next": None, "results": results})

    def _documents(self, request: Request) -> Reply:
        query = request.query
        found = sorted(world.DOCUMENTS, key=lambda document: document.id)
        if "document_type__id__in" in query:
            wanted = {int(n) for n in query["document_type__id__in"].split(",")}
            found = [d for d in found if d.document_type in wanted]
        if "document_type__id__none" in query:
            unwanted = {int(n) for n in query["document_type__id__none"].split(",")}
            found = [d for d in found if d.document_type not in unwanted]
        if "created__gte" in query:
            first = datetime.date.fromisoformat(query["created__gte"])
            found = [d for d in found if d.created >= first]
        if "created__lte" in query:
            last = datetime.date.fromisoformat(query["created__lte"])
            found = [d for d in found if d.created <= last]
        size = min(int(query.get("page_size", "25")), self.page_size)
        page = int(query.get("page", "1"))
        link = None
        if page * size < len(found):
            following = urllib.parse.urlencode({**query, "page": str(page + 1)})
            link = f"{self.url}{request.path}?{following}"
        rows = []
        for document in found[(page - 1) * size : page * size]:
            row: dict[str, object] = {
                "id": document.id,
                "title": f"{TITLE}-{document.id}",
                "content": f"{CONTENT}-{document.id}",
                "created": document.created.isoformat(),
                "correspondent": document.correspondent,
                "document_type": document.document_type,
                "tags": list(document.tags),
                "custom_fields": [
                    {"field": world.CUSTOM_FIELDS[name][0], "value": value}
                    for name, value in document.amounts.items()
                ],
            }
            if "fields" in query:
                row = {key: row[key] for key in query["fields"].split(",")}
            rows.append(row)
        return _json_reply({"count": len(found), "next": link, "results": rows})

    def _metadata(self, number: int) -> Reply:
        for document in world.DOCUMENTS:
            if document.id == number:
                return _json_reply(
                    {
                        "original_checksum": document.original_checksum,
                        "original_filename": f"{TITLE}-{number}.pdf",
                    }
                )
        return Reply(404)

    def _history(self, number: int) -> Reply:
        if not self.audit_log_enabled:
            return Reply(400, b"Audit log is disabled")
        for document in world.DOCUMENTS:
            if document.id != number:
                continue
            if not document.history_allowed:
                return Reply(403, b"Insufficient permissions")
            return _json_reply(
                [
                    {
                        "id": position,
                        "timestamp": when,
                        "action": "update",
                        "changes": {"title": [TITLE, TITLE], "content": [CONTENT, CONTENT]},
                        "actor": None if actor is None else {"id": 2, "username": actor},
                    }
                    for position, (when, actor) in enumerate(document.history)
                ]
            )
        return Reply(404)


@pytest.fixture
def server() -> Iterator[Loopback]:
    loopback = Loopback()
    yield loopback
    loopback.close()


@pytest.fixture
def elsewhere() -> Iterator[Loopback]:
    """A second origin, which must never be sent the token."""
    loopback = Loopback()
    yield loopback
    loopback.close()


# --- helpers; the production code is imported inside them, from test bodies -------


def _client(url: str, **options: Any) -> Any:
    from autobook.pipeline.paperless import PaperlessClient

    return PaperlessClient(url, TOKEN, **options)


def _bills(reader: Any, **changes: Any) -> Any:
    arguments: dict[str, Any] = {
        "document_types": BILL_TYPES,
        "created_from": FIRST,
        "created_to": LAST,
        "total_field": "Betrag",
    }
    return reader.bills(**(arguments | changes))


def _expected_bills() -> tuple[Any, ...]:
    from autobook.pipeline.paperless import Bill

    def bill(
        number: int,
        cents: int,
        currency: str,
        created: str,
        correspondent: int | None,
        document_type: int,
        checksum: str,
        tags: tuple[int, ...] = (),
    ) -> Bill:
        return Bill(
            document_id=number,
            total_cents=cents,
            currency=currency,
            created=datetime.date.fromisoformat(created),
            correspondent_id=correspondent,
            document_type_id=document_type,
            tag_ids=tags,
            original_checksum=checksum * 64,
        )

    return (
        bill(3, 4290, "EUR", "2026-01-02", 2, 2, "3", (7, 9)),
        bill(4, 5900, "EUR", "2026-01-01", 3, 2, "4"),
        bill(5, 5900, "EUR", "2026-01-01", 3, 2, "4"),
        bill(6, 5900, "EUR", "2026-02-14", None, 2, "6"),
        bill(7, 490, "EUR", "2026-01-05", 2, 3, "7"),
        bill(10, 1000, "USD", "2026-02-28", 2, 2, "a"),
    )


def _expected_world() -> Any:
    from autobook.pipeline.paperless import SkipReason
    from tests.fakes.paperless_contract import ExpectedWorld

    return ExpectedWorld(
        bill_types={name: world.DOCUMENT_TYPES[name] for name in BILL_TYPES},
        total_field="Betrag",
        created_from=FIRST,
        created_to=LAST,
        bills=_expected_bills(),
        skipped={SkipReason(reason): count for reason, count in world.EXPECTED_SKIPS.items()},
        history_document=world.BILL_MARKET.id,
        history_actors=frozenset({"admin", "autobook", None}),
        allowed_types=ALLOWED_TYPES,
        outside_allowed=2,  # the unowned `Privat` document and the one with no type
    )


def _chain(error: BaseException) -> list[BaseException]:
    """``error`` and every exception reachable from it, a suppressed context included."""
    found: list[BaseException] = []
    pending: list[BaseException | None] = [error]
    while pending:
        current = pending.pop()
        if current is None or any(current is seen for seen in found):
            continue
        found.append(current)
        pending += [current.__cause__, current.__context__]
    return found


def _assert_leaks_nothing(error: BaseException, caplog: pytest.LogCaptureFixture) -> None:
    # `from None` only hides the context from a traceback: it stays on `__context__`, and
    # a decode error holds the secret, a JSON error the body. So nothing may be chained.
    assert error.__cause__ is None
    assert error.__context__ is None
    text = "".join(traceback.format_exception(error)) + caplog.text
    text += "".join(repr(record.__dict__) for record in caplog.records)
    for linked in _chain(error):
        text += repr(linked) + repr(linked.args) + repr(vars(linked))
    for forbidden in FORBIDDEN:
        assert forbidden not in text


def _assert_never_sent_the_token(loopback: Loopback) -> None:
    assert not [r for r in loopback.requests if "Authorization" in r.headers]
    assert loopback.requests == []


# --- (1) the bill query ------------------------------------------------------------


def test_bill_query_returns_the_planted_records_from_both_pages(server: Loopback) -> None:
    result = _bills(_client(server.url))

    assert sorted(result.bills, key=lambda b: b.document_id) == list(_expected_bills())
    assert all(type(bill.total_cents) is int for bill in result.bills)
    pages = [r.query.get("page", "1") for r in server.requests if r.path == "/api/documents/"]
    assert pages == ["1", "2"]
    # Checksums are read from each bill's metadata, at the current version, and only
    # for a document that becomes a record.
    metadata = [r for r in server.requests if r.path.endswith("/metadata/")]
    assert sorted(int(r.path.split("/")[3]) for r in metadata) == [3, 4, 5, 6, 7, 10]
    assert all(r.query == {} for r in metadata)


def test_bill_query_resolves_names_ignoring_case(server: Loopback) -> None:
    result = _bills(
        _client(server.url + "/"),
        document_types=("rechnung", "GUTSCHRIFT"),
        total_field="betrag",
    )

    assert len(result.bills) == len(_expected_bills())


def test_a_base_url_with_a_path_prefix_keeps_it(server: Loopback) -> None:
    server.prefix = "/paperless"

    result = _bills(_client(f"{server.url}/paperless/"))

    assert len(result.bills) == len(_expected_bills())
    assert all(r.path.startswith("/paperless/api/") for r in server.requests)


# --- (2) totals that are not guessed -----------------------------------------------


def test_documents_without_a_usable_total_are_counted_by_reason(server: Loopback) -> None:
    from autobook.pipeline.paperless import SkipReason

    result = _bills(_client(server.url))

    unusable = {number for number, _ in world.UNUSABLE_TOTALS}
    assert not unusable & {bill.document_id for bill in result.bills}
    assert result.skipped == {
        SkipReason.MISSING: 3,
        SkipReason.NO_CURRENCY: 1,
        SkipReason.UNPARSEABLE: 1,
        SkipReason.TOO_MANY_DECIMALS: 1,
        SkipReason.NOT_POSITIVE: 2,
    }
    assert sum(result.skipped.values()) == len(unusable)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("EUR42.90", (4290, "EUR")),
        ("EUR59", (5900, "EUR")),
        ("EUR4.9", (490, "EUR")),
        ("USD10.00", (1000, "USD")),
        ("CHF0.01", (1, "CHF")),
        ("EUR999999999999999.99", (99999999999999999, "EUR")),
    ],
)
def test_a_prefixed_total_becomes_exact_cents(value: str, expected: tuple[int, str]) -> None:
    from autobook.pipeline.paperless import parse_total

    with decimal.localcontext(prec=3):  # a caller's context must not round the cents
        assert parse_total(value) == expected


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        (None, "missing_total"),
        ("", "missing_total"),
        ("42.90", "no_currency"),
        ("-5", "no_currency"),
        ("EUR1.005", "too_many_decimals"),
        ("EUR1.500", "too_many_decimals"),
        ("EUR-5.00", "not_positive"),
        ("EUR0", "not_positive"),
        ("EUR-0.00", "not_positive"),
        ("EUR", "unparseable_total"),
        ("EUR 42.90", "unparseable_total"),
        ("EUR42,90", "unparseable_total"),
        ("EUR1_000", "unparseable_total"),
        ("EUR1e3", "unparseable_total"),
        ("EURNaN", "unparseable_total"),
        ("EURInfinity", "unparseable_total"),
        ("eur42.90", "unparseable_total"),
        ("42.90 EUR", "unparseable_total"),
        ("EUR42.90\n", "unparseable_total"),
        ("EUR٤٢", "unparseable_total"),  # Arabic-Indic digits
        (42, "unparseable_total"),
    ],
)
def test_a_total_that_would_have_to_be_guessed_is_a_reason(value: object, reason: str) -> None:
    from autobook.pipeline.paperless import SkipReason, parse_total

    assert parse_total(value) is SkipReason(reason)


# --- (3) read-only, and bound to one origin ----------------------------------------


def test_every_request_is_an_authenticated_get_for_metadata_only(
    server: Loopback, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    client = _client(server.url)

    results = (
        _bills(client),
        client.history(world.BILL_MARKET.id),
        client.count_outside_types(ALLOWED_TYPES),
    )

    assert len(server.requests) > 10
    for request in server.requests:
        assert request.method == "GET"
        assert request.headers["Authorization"] == f"Token {TOKEN}"
        assert request.headers["Accept"] == ACCEPT
    for request in server.requests:
        if request.path == "/api/documents/":
            fields = set(request.query["fields"].split(","))
            assert fields <= {
                "id",
                "created",
                "correspondent",
                "document_type",
                "custom_fields",
                "tags",
            }
    # Neither the records nor the log hold a title, content or the token.
    for forbidden in FORBIDDEN:
        assert forbidden not in repr(results)
        assert forbidden not in caplog.text


@pytest.mark.parametrize(
    "other_origin",
    [
        "http://127.0.0.1:{elsewhere}",  # another port
        "http://localhost:{server}",  # another host name
        "https://127.0.0.1:{server}",  # another scheme
        "//127.0.0.1:{elsewhere}",  # scheme-relative
        "http://127.0.0.1:{server}@127.0.0.1:{elsewhere}",  # looks like the origin
    ],
)
def test_a_next_link_to_another_origin_is_not_followed(
    server: Loopback,
    elsewhere: Loopback,
    other_origin: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from autobook.pipeline.paperless import PaperlessError

    caplog.set_level(logging.DEBUG)
    link = other_origin.format(server=server.port, elsewhere=elsewhere.port)

    def override(request: Request) -> Reply | None:
        if request.path != "/api/documents/":
            return None
        return _json_reply({"count": 2, "next": f"{link}/api/documents/?p=2", "results": []})

    server.override = override
    client = _client(server.url)

    with pytest.raises(PaperlessError) as raised:
        _bills(client)

    _assert_never_sent_the_token(elsewhere)
    assert [r.path for r in server.requests].count("/api/documents/") == 1
    _assert_leaks_nothing(raised.value, caplog)


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("path", ["/api/document_types/", "/metadata/", "/history/"])
def test_a_redirect_to_another_origin_is_not_followed(
    server: Loopback,
    elsewhere: Loopback,
    status: int,
    path: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from autobook.pipeline.paperless import PaperlessRefusedError

    caplog.set_level(logging.DEBUG)

    def override(request: Request) -> Reply | None:
        if not request.path.endswith(path):
            return None
        return Reply(status, headers={"Location": elsewhere.url + request.path})

    server.override = override
    client = _client(server.url)

    def call() -> object:
        if path == "/history/":
            return client.history(world.BILL_MARKET.id)
        return _bills(client)

    with pytest.raises(PaperlessRefusedError) as raised:
        call()

    assert raised.value.status == status
    _assert_never_sent_the_token(elsewhere)
    _assert_leaks_nothing(raised.value, caplog)


def test_proxy_variables_do_not_divert_the_token(
    server: Loopback, elsewhere: Loopback, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, elsewhere.url)
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)

    result = _bills(_client(server.url))

    assert len(result.bills) == len(_expected_bills())
    _assert_never_sent_the_token(elsewhere)


def test_pagination_that_loops_is_an_error(server: Loopback) -> None:
    from autobook.pipeline.paperless import PaperlessError

    def override(request: Request) -> Reply | None:
        if request.path != "/api/documents/":
            return None
        again = f"{server.url}{request.path}?{urllib.parse.urlencode(request.query)}"
        return _json_reply({"count": 1, "next": again, "results": []})

    server.override = override

    with pytest.raises(PaperlessError):
        _bills(_client(server.url))

    assert [r.path for r in server.requests].count("/api/documents/") == 1


def _page(server: Loopback, request: Request) -> dict[str, Any]:
    """What the loopback paperless would answer to ``request``, as JSON."""
    page: dict[str, Any] = json.loads(server.paperless(request).body)
    return page


def _link(server: Loopback, request: Request, **query: str) -> str:
    return f"{server.url}{request.path}?{urllib.parse.urlencode(query)}"


def test_every_page_keeps_the_field_selection(
    server: Loopback, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)

    def override(request: Request) -> Reply | None:
        if request.path != "/api/documents/":
            return None
        page = _page(server, request)
        if page["next"] is not None:
            # A continuation that drops the field selection and the filters.
            page["next"] = _link(
                server, request, page=str(int(request.query.get("page", "1")) + 1)
            )
        return _json_reply(page)

    server.override = override

    result = _bills(_client(server.url))

    assert sorted(result.bills, key=lambda b: b.document_id) == list(_expected_bills())
    pages = [r for r in server.requests if r.path == "/api/documents/"]
    assert [r.query.get("page", "1") for r in pages] == ["1", "2"]
    first = dict(pages[0].query)
    assert pages[1].query == first | {"page": "2"}
    for forbidden in FORBIDDEN:
        assert forbidden not in repr(result)
        assert forbidden not in caplog.text


def test_a_list_that_ignores_the_field_selection_is_an_error(
    server: Loopback, caplog: pytest.LogCaptureFixture
) -> None:
    from autobook.pipeline.paperless import PaperlessError

    caplog.set_level(logging.DEBUG)

    def override(request: Request) -> Reply | None:
        if request.path != "/api/documents/":
            return None
        request.query.pop("fields")  # as if paperless ignored it: title and content come
        return server.paperless(request)

    server.override = override

    with pytest.raises(PaperlessError) as raised:
        _bills(_client(server.url))

    assert not [r for r in server.requests if r.path.endswith("/metadata/")]
    _assert_leaks_nothing(raised.value, caplog)


def _rows(server: Loopback, numbers: list[int]) -> list[dict[str, Any]]:
    """Bill-shaped rows of the planted documents ``numbers``, as paperless lists them."""
    fields = "id,created,correspondent,document_type,custom_fields,tags"
    everything = Request("GET", "/api/documents/", {"fields": fields}, {})
    size, server.page_size = server.page_size, len(world.DOCUMENTS)
    try:
        found = {row["id"]: row for row in _page(server, everything)["results"]}
    finally:
        server.page_size = size
    return [found[number] for number in numbers]


@pytest.mark.parametrize(
    ("pages", "requests"),
    [
        # An empty page that is not the last: without a bound, page after page for ever.
        (lambda number: {"count": 1, "results": [], "next": number + 1}, 1),
        # Non-empty pages beyond the first page's count.
        (lambda number: {"count": 2, "results": [number + 2], "next": number + 1}, 3),
        # The same document on two pages.
        (lambda number: {"count": 2, "results": [3], "next": 2 if number == 1 else None}, 2),
        # The same document twice on one page.
        (lambda number: {"count": 2, "results": [3, 3], "next": None}, 1),
        # Fewer documents than the count says.
        (lambda number: {"count": 5, "results": [3], "next": None}, 1),
        # A `next` link that skips a page.
        (lambda number: {"count": 2, "results": [3 + number], "next": number + 2}, 1),
        # A `next` link to the same page.
        (lambda number: {"count": 2, "results": [3], "next": number}, 1),
    ],
    ids=[
        "empty-page",
        "beyond-count",
        "id-twice",
        "id-twice-on-a-page",
        "short",
        "skips-a-page",
        "same-page",
    ],
)
def test_pagination_is_bounded_and_yields_each_document_once(
    server: Loopback, pages: Callable[[int], dict[str, Any]], requests: int
) -> None:
    from autobook.pipeline.paperless import PaperlessError

    def override(request: Request) -> Reply | None:
        if request.path != "/api/documents/":
            return None
        number = int(request.query.get("page", "1"))
        page = pages(number)
        link = None if page["next"] is None else _link(server, request, page=str(page["next"]))
        if len(server.requests) > 50:  # the client runs away: stop it in any case
            return Reply(500)
        return _json_reply(
            {"count": page["count"], "next": link, "results": _rows(server, page["results"])}
        )

    server.override = override

    with pytest.raises(PaperlessError) as raised:
        _bills(_client(server.url))

    assert getattr(raised.value, "status", None) is None  # not the runaway stop
    assert [r.path for r in server.requests].count("/api/documents/") == requests
    # A document that comes back is never taken a second time.
    metadata = [r.path for r in server.requests if r.path.endswith("/metadata/")]
    assert len(metadata) == len(set(metadata))


@pytest.mark.parametrize(
    "next_path",
    [
        "/api/tags/?page=2",
        "/api/documents/?p=2",
        "/api/documents/?page=x",
        "/api/documents/?page=02",
        "/api/documents/?page=2&page=2",
    ],
)
def test_a_next_link_must_be_the_following_page_of_the_same_list(
    server: Loopback, next_path: str
) -> None:
    from autobook.pipeline.paperless import PaperlessError

    def override(request: Request) -> Reply | None:
        if request.path != "/api/documents/":
            return None
        if "page" in request.query:
            return Reply(500)
        rows = _rows(server, [3])
        return _json_reply({"count": 2, "next": server.url + next_path, "results": rows})

    server.override = override

    with pytest.raises(PaperlessError) as raised:
        _bills(_client(server.url))

    assert getattr(raised.value, "status", None) is None
    assert [r.path for r in server.requests].count("/api/documents/") == 1
    assert "/api/tags/" not in [r.path for r in server.requests]


def test_a_document_outside_the_query_is_an_error(server: Loopback) -> None:
    from autobook.pipeline.paperless import PaperlessError

    def override(request: Request) -> Reply | None:
        if request.path != "/api/documents/":
            return None
        request.query.pop("created__gte")  # as if paperless ignored the filter
        return server.paperless(request)

    server.override = override

    with pytest.raises(PaperlessError):
        _bills(_client(server.url), created_from=datetime.date(2026, 1, 2))


# --- (4) failures say what happened and leak nothing -------------------------------


def test_a_closed_port_is_unreachable(caplog: pytest.LogCaptureFixture) -> None:
    from autobook.pipeline.paperless import (
        PaperlessRefusedError,
        PaperlessUnreachableError,
    )

    caplog.set_level(logging.DEBUG)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    client = _client(f"http://127.0.0.1:{port}")

    calls: tuple[Callable[[], object], ...] = (
        lambda: _bills(client),
        lambda: client.history(3),
        lambda: client.count_outside_types(ALLOWED_TYPES),
    )
    for call in calls:
        with pytest.raises(PaperlessUnreachableError) as raised:
            call()
        assert not isinstance(raised.value, PaperlessRefusedError)
        _assert_leaks_nothing(raised.value, caplog)


@pytest.mark.parametrize(
    "broken",
    [
        Reply(raw=f"{TITLE} {CONTENT} {TOKEN} is not a status line\r\n\r\n".encode()),
        Reply(raw=b""),
        Reply(delay=1.0),
    ],
    ids=["not-http", "closed", "timeout"],
)
def test_no_usable_http_answer_is_unreachable(
    server: Loopback, broken: Reply, caplog: pytest.LogCaptureFixture
) -> None:
    from autobook.pipeline.paperless import PaperlessUnreachableError

    caplog.set_level(logging.DEBUG)
    server.override = lambda request: broken

    with pytest.raises(PaperlessUnreachableError) as raised:
        _bills(_client(server.url, timeout=0.2))

    _assert_leaks_nothing(raised.value, caplog)


@pytest.mark.parametrize("status", [400, 401, 403, 404, 500, 503])
@pytest.mark.parametrize("path", ["/api/custom_fields/", "/api/documents/", "/metadata/"])
def test_an_error_status_is_refused_and_named(
    server: Loopback, status: int, path: str, caplog: pytest.LogCaptureFixture
) -> None:
    from autobook.pipeline.paperless import (
        PaperlessRefusedError,
        PaperlessUnreachableError,
    )

    caplog.set_level(logging.DEBUG)
    echo = f"{TOKEN} {TITLE} {CONTENT}".encode()

    def override(request: Request) -> Reply | None:
        matches = request.path == path or (path == "/metadata/" and request.path.endswith(path))
        return Reply(status, echo) if matches else None

    server.override = override

    with pytest.raises(PaperlessRefusedError) as raised:
        _bills(_client(server.url))

    assert raised.value.status == status
    assert str(status) in str(raised.value)
    assert not isinstance(raised.value, PaperlessUnreachableError)
    _assert_leaks_nothing(raised.value, caplog)


@pytest.mark.parametrize("status", [200, 302, 403, 500])
@pytest.mark.parametrize("path", ["/api/documents/", "/history/"])
def test_a_body_that_breaks_off_keeps_the_status(
    server: Loopback, status: int, path: str, caplog: pytest.LogCaptureFixture
) -> None:
    from autobook.pipeline.paperless import PaperlessRefusedError, PaperlessUnreachableError

    caplog.set_level(logging.DEBUG)
    head = f"HTTP/1.1 {status} Whatever\r\nContent-Length: 4096\r\n"
    if status == 302:
        head += f"Location: {server.url}/api/documents/\r\n"
    raw = f"{head}\r\n{TITLE} {CONTENT} {TOKEN}".encode()

    def override(request: Request) -> Reply | None:
        return Reply(raw=raw) if request.path.endswith(path) else None

    server.override = override
    client = _client(server.url)

    def call() -> object:
        if path == "/history/":
            return client.history(world.BILL_MARKET.id)
        return _bills(client)

    with pytest.raises(
        PaperlessUnreachableError if status == 200 else PaperlessRefusedError
    ) as raised:
        call()

    if status != 200:
        assert getattr(raised.value, "status", None) == status
        assert not isinstance(raised.value, PaperlessUnreachableError)
    _assert_leaks_nothing(raised.value, caplog)


@pytest.mark.parametrize(
    "changes",
    [
        {"document_types": ("Rechnung", "Gibtsnicht")},
        {"document_types": ()},
        {"document_types": ("",)},
        {"total_field": "Gibtsnicht"},
        {"total_field": "Rechnungsdatum"},  # not a monetary field
    ],
)
def test_a_name_that_does_not_fit_is_a_configuration_error(
    server: Loopback, changes: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    from autobook.pipeline.paperless import PaperlessConfigurationError

    caplog.set_level(logging.DEBUG)

    with pytest.raises(PaperlessConfigurationError) as raised:
        _bills(_client(server.url), **changes)

    assert "/api/documents/" not in [r.path for r in server.requests]
    assert "Gibtsnicht" not in str(raised.value)  # located, never echoed
    _assert_leaks_nothing(raised.value, caplog)


@pytest.mark.parametrize(
    "body",
    [
        f"<html>{TITLE} {CONTENT} {TOKEN}</html>",
        json.dumps([TITLE, CONTENT]),
        json.dumps({"results": [{"id": TITLE}], "next": None}),
        json.dumps(
            {
                "results": [
                    {
                        "id": 3,
                        "created": CONTENT,
                        "correspondent": None,
                        "document_type": 2,
                        "tags": [],
                        "custom_fields": [],
                    }
                ],
                "next": None,
            }
        ),
    ],
    ids=["html", "not-a-page", "bad-id", "bad-date"],
)
def test_an_answer_that_is_not_v10_is_an_error_that_quotes_none_of_it(
    server: Loopback, body: str, caplog: pytest.LogCaptureFixture
) -> None:
    from autobook.pipeline.paperless import PaperlessError

    caplog.set_level(logging.DEBUG)

    def override(request: Request) -> Reply | None:
        return Reply(body=body.encode()) if request.path == "/api/documents/" else None

    server.override = override

    with pytest.raises(PaperlessError) as raised:
        _bills(_client(server.url))

    _assert_leaks_nothing(raised.value, caplog)


TOO_DEEP = b"[" * 200_000 + b"]" * 200_000


def test_an_answer_nested_too_deeply_is_an_error_that_chains_to_nothing(
    server: Loopback, caplog: pytest.LogCaptureFixture
) -> None:
    from autobook.pipeline.paperless import PaperlessError

    caplog.set_level(logging.DEBUG)
    # The decoder gives up on it with a `RecursionError`, which is not a `ValueError`.
    with pytest.raises(RecursionError):
        json.loads(TOO_DEEP)

    def override(request: Request) -> Reply | None:
        return Reply(body=TOO_DEEP) if request.path == "/api/documents/" else None

    server.override = override

    with pytest.raises(PaperlessError) as raised:
        _bills(_client(server.url))

    assert type(raised.value) is PaperlessError
    assert "v10 shape" in str(raised.value)
    assert _chain(raised.value) == [raised.value]  # no `__cause__`, no `__context__`
    _assert_leaks_nothing(raised.value, caplog)


NOT_JSON = f"{TITLE} {CONTENT} {TOKEN}"  # a JSON error keeps the whole of it


def _list_body(*rows: dict[str, Any]) -> str:
    return json.dumps({"count": len(rows), "next": None, "results": list(rows)})


@pytest.mark.parametrize(
    ("path", "body", "call"),
    [
        ("/api/custom_fields/", NOT_JSON, "bills"),
        ("/metadata/", NOT_JSON, "bills"),
        ("/history/", NOT_JSON, "history"),
        ("/api/document_types/", json.dumps({"count": TITLE, "next": None}), "bills"),
        ("/api/document_types/", _list_body({"id": 2, "title": TITLE}), "bills"),
        ("/api/custom_fields/", _list_body({"id": 1, "name": "Betrag"}), "bills"),
        (
            "/api/documents/",
            _list_body(
                {
                    "id": 3,
                    "created": CONTENT,  # a date error quotes the value
                    "correspondent": None,
                    "document_type": 2,
                    "tags": [],
                    "custom_fields": [],
                }
            ),
            "bills",
        ),
        ("/history/", json.dumps([{"timestamp": CONTENT, "actor": None}]), "history"),
        ("/api/documents/", json.dumps({"count": TITLE}), "probe"),
    ],
    ids=[
        "answer-list",
        "answer-metadata",
        "answer-history",
        "list-page",
        "name-lookup",
        "custom-field",
        "document-list",
        "document-history",
        "document-count",
    ],
)
def test_an_answer_that_is_not_v10_chains_to_nothing(
    server: Loopback, path: str, body: str, call: str, caplog: pytest.LogCaptureFixture
) -> None:
    from autobook.pipeline.paperless import PaperlessError

    caplog.set_level(logging.DEBUG)

    def override(request: Request) -> Reply | None:
        return Reply(body=body.encode()) if request.path.endswith(path) else None

    server.override = override
    client = _client(server.url)
    calls: dict[str, Callable[[], object]] = {
        "bills": lambda: _bills(client),
        "history": lambda: client.history(world.BILL_MARKET.id),
        "probe": lambda: client.count_outside_types(ALLOWED_TYPES),
    }

    with pytest.raises(PaperlessError) as raised:
        calls[call]()

    assert type(raised.value) is PaperlessError
    assert "v10 shape" in str(raised.value)
    _assert_leaks_nothing(raised.value, caplog)


ONE_METADATA = f"/api/documents/{world.BILL_MARKET.id}/metadata/"
# Answers to it that are JSON but give no usable checksum. What paperless sends along in
# them may not be repeated anywhere.
MALFORMED_METADATA = {
    "array": [TITLE, CONTENT],
    "string": TITLE,
    "missing": {"original_filename": TITLE},
    **{
        name: {"original_checksum": value, "original_filename": TITLE}
        for name, value in (("null", None), ("empty", ""), ("number", 42))
    },
}
USABLE_METADATA = {"original_checksum": "3" * 64, "original_filename": TITLE}
# Answers to it with status 200 that cannot be read as JSON.
UNREADABLE_METADATA = {
    "proxy-page": f"<html>{TITLE} {CONTENT} {TOKEN}</html>".encode(),
    "empty": b"",
    "nested-too-deeply": TOO_DEEP,
    "cut-short": json.dumps(USABLE_METADATA).encode()[:-1],
    "not-text": json.dumps(USABLE_METADATA).encode() + b"\x80",
    # With constants that JSON does not have, though `json.loads` takes them.
    **{
        name: json.dumps(USABLE_METADATA | {"size": float(value)}).encode()
        for name, value in (("nan", "nan"), ("infinity", "inf"), ("minus-infinity", "-inf"))
    },
}


def _without(bills: tuple[Any, ...], number: int) -> list[Any]:
    return [bill for bill in bills if bill.document_id != number]


def _skips(malformed: int) -> dict[Any, int]:
    """The skips of the planted totals, and ``malformed`` documents skipped for metadata."""
    from autobook.pipeline.paperless import SkipReason

    totals = {SkipReason(reason): count for reason, count in world.EXPECTED_SKIPS.items()}
    return totals | {SkipReason("malformed_metadata"): malformed}


@pytest.mark.parametrize("answer", MALFORMED_METADATA.values(), ids=MALFORMED_METADATA.keys())
def test_a_document_with_malformed_metadata_is_skipped_and_counted(
    server: Loopback, answer: object, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    server.override = lambda request: (
        _json_reply(answer) if request.path == ONE_METADATA else None
    )

    result = _bills(_client(server.url))

    assert list(result.bills) == _without(_expected_bills(), world.BILL_MARKET.id)
    assert result.skipped == _skips(malformed=1)
    said = repr(result) + caplog.text + repr([record.__dict__ for record in caplog.records])
    for forbidden in FORBIDDEN:
        assert forbidden not in said


def test_each_document_with_malformed_metadata_is_counted_once(server: Loopback) -> None:
    # Document 20 has no usable total either, and is counted for that alone.
    malformed = {f"/api/documents/{number}/metadata/" for number in (3, 10, 20)}
    server.override = lambda request: _json_reply({}) if request.path in malformed else None

    result = _bills(_client(server.url))

    assert [bill.document_id for bill in result.bills] == [4, 5, 6, 7]
    assert result.skipped == _skips(malformed=2)


@pytest.mark.parametrize("body", UNREADABLE_METADATA.values(), ids=UNREADABLE_METADATA.keys())
def test_metadata_that_cannot_be_read_as_json_stops_the_read(
    server: Loopback, body: bytes, caplog: pytest.LogCaptureFixture
) -> None:
    """Not skipped, though it is one document's: it may be a proxy's page, which comes for
    every document, and a read that skipped them all would look like a success."""
    from autobook.pipeline.paperless import PaperlessError

    caplog.set_level(logging.DEBUG)
    server.override = lambda request: Reply(body=body) if request.path == ONE_METADATA else None

    with pytest.raises(PaperlessError) as raised:
        _bills(_client(server.url))

    assert type(raised.value) is PaperlessError
    assert "v10 shape" in str(raised.value)
    assert [r.path for r in server.requests][-1] == ONE_METADATA
    _assert_leaks_nothing(raised.value, caplog)


@pytest.mark.parametrize(
    "broken",
    [
        Reply(raw=b""),
        Reply(raw=f"{TITLE} {CONTENT} {TOKEN} is not a status line\r\n\r\n".encode()),
        Reply(raw=f"HTTP/1.1 200 OK\r\nContent-Length: 4096\r\n\r\n{TITLE}".encode()),
        Reply(delay=3.0),
    ],
    ids=["closed", "not-http", "breaks-off", "timeout"],
)
def test_no_answer_for_one_document_s_metadata_stops_the_read(
    server: Loopback, broken: Reply, caplog: pytest.LogCaptureFixture
) -> None:
    """Not that document's fault: paperless was not heard, so nothing is skipped."""
    from autobook.pipeline.paperless import PaperlessUnreachableError

    caplog.set_level(logging.DEBUG)
    server.override = lambda request: broken if request.path == ONE_METADATA else None

    with pytest.raises(PaperlessUnreachableError) as raised:
        _bills(_client(server.url, timeout=1.0))

    assert [r.path for r in server.requests][-1] == ONE_METADATA
    _assert_leaks_nothing(raised.value, caplog)


def test_the_fake_skips_a_document_with_malformed_metadata() -> None:
    from autobook.pipeline.paperless import SkipReason
    from tests.fakes.paperless import FakePaperless

    others = (
        world.BILL_ENERGY,
        world.BILL_ENERGY_DUP,
        world.BILL_NO_CORR,
        world.CREDIT_NOTE,
        world.BILL_USD,
    )
    broken = dataclasses.replace(world.BILL_MARKET, original_checksum="")

    result = _bills(FakePaperless((broken, *others)))

    assert list(result.bills) == _without(_expected_bills(), world.BILL_MARKET.id)
    assert result.skipped == {SkipReason("malformed_metadata"): 1}

    # A document whose total is unusable too is counted once, under the total's reason:
    # the client never asks for its metadata.
    no_total = dataclasses.replace(broken, id=20, amounts={})

    both = _bills(FakePaperless((broken, no_total, *others)))

    assert both.bills == result.bills
    assert both.skipped == {
        SkipReason("malformed_metadata"): 1,
        SkipReason("missing_total"): 1,
    }


def test_a_list_that_changes_while_it_is_read_loses_no_bill(server: Loopback) -> None:
    """A list is asked for in paperless's largest page, so it is read in one request.

    Read in pages, it could lose a bill unseen: a document deleted from a page already
    read moves the next page's first row onto that page, and when another is added the
    count stays the same, so no check of the client can tell.
    """
    rechnung = world.DOCUMENT_TYPES["Rechnung"]
    betrag = world.CUSTOM_FIELDS["Betrag"][0]
    # More bills than the 100 a page the client asked for before.
    listed = list(range(1001, 1151))
    first = list(listed)

    def row(number: int) -> dict[str, Any]:
        return {
            "id": number,
            "created": "2026-01-15",
            "correspondent": None,
            "document_type": rechnung,
            "tags": [],
            "custom_fields": [{"field": betrag, "value": "EUR1.00"}],
        }

    def override(request: Request) -> Reply | None:
        if request.path.endswith("/metadata/"):
            return _json_reply({"original_checksum": "c" * 64})
        if request.path != "/api/documents/":
            return None
        # paperless's own page size rule: 25 unless asked, 100000 at most.
        size = min(int(request.query.get("page_size", "25")), 100_000)
        number = int(request.query.get("page", "1"))
        link = None
        if number * size < len(listed):
            link = _link(server, request, **(request.query | {"page": str(number + 1)}))
        rows = [row(n) for n in listed[(number - 1) * size : number * size]]
        reply = _json_reply({"count": len(listed), "next": link, "results": rows})
        # Before the next request, a bill already listed is deleted and a new one added.
        del listed[0]
        listed.append(listed[-1] + 1)
        return reply

    server.override = override

    result = _bills(_client(server.url))

    assert [bill.document_id for bill in result.bills] == first
    lists = [r for r in server.requests if r.path == "/api/documents/"]
    assert [r.query["page_size"] for r in lists] == ["100000"]
    names = {"/api/document_types/", "/api/custom_fields/"}
    assert {r.query["page_size"] for r in server.requests if r.path in names} == {"100000"}


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:1/my docs",
        "http://127.0.0.1:1/a\tb",  # `urlsplit` would drop the tab
        "http://127.0.0.1:1/\nx",
        " http://127.0.0.1:1",  # `urlsplit` would drop the space
        "http://127.0.0.1:1/dokumente/ä",
        "http://127.0.0.1:1/\x7f",
        "http://my host:1/",
    ],
    ids=["space", "tab", "newline", "leading-space", "non-ascii", "delete", "space-in-host"],
)
def test_a_url_http_client_would_refuse_is_a_configuration_error(
    url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Not an unreachable paperless: the URL is wrong, and no request is tried with it."""
    from autobook.pipeline.paperless import (
        PaperlessClient,
        PaperlessConfigurationError,
        lookup_token,
    )

    caplog.set_level(logging.DEBUG)
    ran = tmp_path / "ran"
    _stub_secret_tool(tmp_path, monkeypatch, f": > '{ran}'; printf '%s' '{TOKEN}'")

    with pytest.raises(PaperlessConfigurationError) as raised:
        PaperlessClient(url, TOKEN)
    _assert_leaks_nothing(raised.value, caplog)

    with pytest.raises(PaperlessConfigurationError) as raised:
        lookup_token(url)
    _assert_leaks_nothing(raised.value, caplog)
    assert not ran.exists()


@pytest.mark.parametrize(
    ("url", "token"),
    [
        ("ftp://127.0.0.1", TOKEN),
        ("paperless:8000", TOKEN),
        ("http://", TOKEN),
        ("http://127.0.0.1:99999", TOKEN),
        ("http://[", TOKEN),
        (f"http://user:{TOKEN}@127.0.0.1", TOKEN),
        (f"http://127.0.0.1/?token={TOKEN}", TOKEN),
        ("http://127.0.0.1", ""),
        ("http://127.0.0.1", f"{TOKEN}\n"),
        ("http://127.0.0.1", f"{TOKEN}\r\nX-Injected: 1"),
        ("http://127.0.0.1", f"{TOKEN} x"),
        ("http://127.0.0.1", f"{TOKEN}é"),
    ],
)
def test_an_unusable_url_or_token_is_refused_without_echo(
    url: str, token: str, caplog: pytest.LogCaptureFixture
) -> None:
    from autobook.pipeline.paperless import PaperlessClient, PaperlessConfigurationError

    caplog.set_level(logging.DEBUG)

    with pytest.raises(PaperlessConfigurationError) as raised:
        PaperlessClient(url, token)

    _assert_leaks_nothing(raised.value, caplog)


# --- (5) document history -----------------------------------------------------------


def test_history_keeps_the_order_and_names_the_actor_or_none(server: Loopback) -> None:
    from autobook.pipeline.paperless import HistoryEntry

    entries = _client(server.url).history(world.BILL_MARKET.id)

    utc = datetime.UTC
    assert entries == (
        HistoryEntry(datetime.datetime(2026, 12, 3, 20, 59, 18, 348718, utc), "admin"),
        HistoryEntry(datetime.datetime(2026, 12, 3, 20, 58, 43, 240684, utc), None),
        HistoryEntry(datetime.datetime(2026, 12, 3, 20, 58, 42, 751098, utc), "autobook"),
    )


def test_a_disabled_audit_log_is_not_a_refusal(
    server: Loopback, caplog: pytest.LogCaptureFixture
) -> None:
    from autobook.pipeline.paperless import AuditLogDisabledError, PaperlessRefusedError

    caplog.set_level(logging.DEBUG)
    server.audit_log_enabled = False

    with pytest.raises(AuditLogDisabledError) as raised:
        _client(server.url).history(world.BILL_MARKET.id)

    assert not isinstance(raised.value, PaperlessRefusedError)
    _assert_leaks_nothing(raised.value, caplog)


def test_forbidden_history_is_a_refusal_and_not_a_disabled_log(
    server: Loopback, caplog: pytest.LogCaptureFixture
) -> None:
    from autobook.pipeline.paperless import AuditLogDisabledError, PaperlessRefusedError

    caplog.set_level(logging.DEBUG)

    with pytest.raises(PaperlessRefusedError) as raised:
        _client(server.url).history(world.HISTORY_FORBIDDEN.id)

    assert raised.value.status == 403
    assert not isinstance(raised.value, AuditLogDisabledError)
    _assert_leaks_nothing(raised.value, caplog)


def test_another_bad_request_for_history_is_a_refusal(server: Loopback) -> None:
    from autobook.pipeline.paperless import PaperlessRefusedError

    server.override = lambda request: Reply(400, b'{"detail": "something else"}')

    with pytest.raises(PaperlessRefusedError) as raised:
        _client(server.url).history(world.BILL_MARKET.id)

    assert raised.value.status == 400


# --- (6) the visibility probe -------------------------------------------------------


def test_the_probe_counts_documents_of_other_types_and_of_none(server: Loopback) -> None:
    client = _client(server.url)

    # The unowned `Privat` document and the document with no type.
    assert client.count_outside_types(ALLOWED_TYPES) == 2
    assert client.count_outside_types((*ALLOWED_TYPES, "Privat")) == 1
    assert client.count_outside_types(()) == len(world.DOCUMENTS)


def test_the_probe_with_an_unknown_name_is_a_configuration_error(server: Loopback) -> None:
    from autobook.pipeline.paperless import PaperlessConfigurationError

    with pytest.raises(PaperlessConfigurationError):
        _client(server.url).count_outside_types((*ALLOWED_TYPES, "Gibtsnicht"))


# --- (7) the token from the Secret Service -------------------------------------------

PAPERLESS_URL = "http://paperless.invalid:8000"


def _stub_secret_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str | None
) -> Path:
    """Make ``PATH`` hold nothing but a stub ``secret-tool`` (or nothing at all)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    if script is not None:
        stub = bin_dir / "secret-tool"
        stub.write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
        stub.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))
    return bin_dir


@pytest.mark.parametrize("base_url", [PAPERLESS_URL, PAPERLESS_URL + "/"])
@pytest.mark.parametrize("newline", ["\\n", ""])
def test_the_token_is_looked_up_with_the_pinned_attributes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, base_url: str, newline: str
) -> None:
    from autobook.pipeline.paperless import lookup_token

    seen = tmp_path / "argv"
    script = f"""
for argument in "$@"; do printf '%s\\n' "$argument"; done > '{seen}'
[ "$#" -eq 5 ] && [ "$*" = 'lookup service autobook paperless {PAPERLESS_URL}' ] || exit 3
printf '%s{newline}' '{TOKEN}'
"""
    _stub_secret_tool(tmp_path, monkeypatch, script)

    assert lookup_token(base_url) == TOKEN
    assert seen.read_text(encoding="utf-8").splitlines() == [
        "lookup",
        "service",
        "autobook",
        "paperless",
        PAPERLESS_URL,
    ]


@pytest.mark.parametrize(
    "script",
    [
        "exit 1",  # no such entry
        "exit 0",
        f"printf '%s' '{TOKEN}' >&2; exit 1",
        f"printf '%s' '{TOKEN}'; exit 1",
        f"printf '\\377%s' '{TOKEN}'",  # not text
        f"printf '%s' '{TOKEN}'; exec /bin/sleep 5",
        None,  # secret-tool is not installed
    ],
    ids=["no-entry", "empty", "stderr", "stdout", "binary", "timeout", "not-installed"],
)
def test_a_token_that_cannot_be_read_is_an_error_without_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    script: str | None,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from autobook.pipeline import paperless

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(paperless, "_SECRET_TIMEOUT_SECONDS", 0.5)
    _stub_secret_tool(tmp_path, monkeypatch, script)

    with pytest.raises(paperless.PaperlessSecretError) as raised:
        paperless.lookup_token(PAPERLESS_URL)

    _assert_leaks_nothing(raised.value, caplog)


# --- (8) the fake keeps the live contract ---------------------------------------------


def test_the_fake_keeps_the_contract() -> None:
    from autobook.pipeline.paperless import PaperlessReader
    from tests.fakes.paperless import FakePaperless
    from tests.fakes.paperless_contract import assert_reader_contract

    fake: PaperlessReader = FakePaperless(world.DOCUMENTS)

    assert_reader_contract(fake, fake, _expected_world())


def test_the_live_client_keeps_the_same_contract(server: Loopback) -> None:
    from autobook.pipeline.paperless import PaperlessReader
    from tests.fakes.paperless_contract import assert_reader_contract

    client: PaperlessReader = _client(server.url)

    assert_reader_contract(client, client, _expected_world())


def test_the_fake_refuses_history_as_the_client_does() -> None:
    from autobook.pipeline.paperless import AuditLogDisabledError, PaperlessRefusedError
    from tests.fakes.paperless import FakePaperless

    with pytest.raises(PaperlessRefusedError) as raised:
        FakePaperless(world.DOCUMENTS).history(world.HISTORY_FORBIDDEN.id)
    assert raised.value.status == 403
    with pytest.raises(AuditLogDisabledError):
        FakePaperless(world.DOCUMENTS, audit_log_enabled=False).history(world.BILL_MARKET.id)
