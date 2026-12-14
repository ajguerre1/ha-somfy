"""Transport tests against an in-process fake UAI+.

A fake gateway that speaks the real dialect over a real socket is used rather
than mocking `asyncio.open_connection`. That way the auth handshake, the
line framing, and id correlation are genuinely exercised -- these are precisely
the parts that break against real hardware, so stubbing them out would test
nothing worth testing.

The fake reproduces the gateway's actual quirks: prompts without newlines, a
NUL in the success banner, inconsistent whitespace, and errors as bare ints.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import json
from collections.abc import AsyncIterator, Callable

import pytest

from custom_components.ha_somfy.uai.client import (
    UaiAuthError,
    UaiClient,
    UaiConnectionError,
)
from custom_components.ha_somfy.uai.models import Capability
from custom_components.ha_somfy.uai.protocol import MAX_REQUEST_ID, MIN_REQUEST_ID

USER = "homeassistant"
PASSWORD = "hunter2"

try:  # pragma: no cover - depends on which extras are installed
    from pytest_socket import enable_socket
except ImportError:  # local runs without the Home Assistant harness
    enable_socket = None


@pytest.fixture(autouse=True)
def _allow_loopback_socket() -> None:
    """Re-enable sockets for this module.

    pytest-homeassistant-custom-component pulls in pytest-socket, which blocks
    all socket use so that unit tests cannot reach the network. These tests
    deliberately open a loopback socket to a fake gateway running in-process --
    that is the whole point, since mocking the connection would leave the
    handshake and framing untested. Only this module is exempted.
    """
    if enable_socket is not None:
        enable_socket()


# Type strings mirror the real bus; node IDs are made-up stand-ins for its real ones.
SONESSE_50 = "FA0025"
SONESSE_30 = "FA000A"  # the one that answers position with `false`
IRISMO = "FA002C"


class FakeGateway:
    """Minimal UAI+ emulator: auth handshake plus canned method replies."""

    def __init__(
        self,
        *,
        accept_auth: bool = True,
        drop_after: int | None = None,
        responder: Callable[[str, dict, int], str | None] | None = None,
    ) -> None:
        self.accept_auth = accept_auth
        self.drop_after = drop_after
        self.responder = responder or self.default_responder
        self.requests: list[dict] = []
        self.connections = 0
        #: The user name and password each login read, in order.
        self.logins: list[tuple[str, str]] = []
        #: How many logins, from the next one on, to hold at the password prompt.
        self.hold_logins = 0
        #: Set once a login is being held.
        self.login_held = asyncio.Event()
        #: How many connections, from the next one on, to hold before their first prompt, until
        #: `release_prompt` is set.
        self.hold_prompts = 0
        #: Set once a connection is being held before its first prompt.
        self.prompt_held = asyncio.Event()
        self.release_prompt = asyncio.Event()
        self._writers: set[asyncio.StreamWriter] = set()
        self._server: asyncio.Server | None = None

    @property
    def port(self) -> int:
        assert self._server is not None
        return self._server.sockets[0].getsockname()[1]

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    def hang_up(self) -> None:
        """Close every open connection from the gateway's side."""
        for writer in self._writers:
            writer.close()

    def broadcast(self, data: bytes) -> None:
        """Send something unasked on every open connection, as the gateway sends other sessions'
        replies."""
        for writer in self._writers:
            writer.write(data)

    @staticmethod
    def default_responder(method: str, params: dict, msg_id: int) -> str | None:
        target = params.get("targetID")
        if method == "sdn.status.ping":
            return json.dumps({"result": [SONESSE_50, SONESSE_30, IRISMO], "id": msg_id})
        if method == "sdn.status.info":
            info = {
                SONESSE_50: {"name": "RoomE Bed B/O", "type": "Sonesse 50DC"},
                SONESSE_30: {"name": "RoomB SH 2", "type": "Sonesse 30"},
                IRISMO: {"name": "RoomI SH 1", "type": "SDN Module"},
            }[target]
            # Reproduce the gateway's irregular spacing.
            return (
                f'{{ "result" : {{ "name" : "{info["name"]}",'
                f'"type":"{info["type"]}"}},"id":{msg_id}}}'
            )
        if method == "sdn.status.position":
            if target == IRISMO:
                return json.dumps({"error": -32600, "id": msg_id})
            if target == SONESSE_30:
                return json.dumps({"result": False, "id": msg_id})
            return json.dumps({"result": 100, "id": msg_id})
        if method == "sdn.group.get":
            return json.dumps({"result": ["01010A"], "id": msg_id})
        if method.startswith("sdn.move."):
            return json.dumps({"result": True, "id": msg_id})
        return json.dumps({"error": -32601, "id": msg_id})

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        self._writers.add(writer)
        try:
            if self.hold_prompts > 0:
                # Say nothing at first, as a gateway slow to answer a new connection would.
                self.hold_prompts -= 1
                self.prompt_held.set()
                await self.release_prompt.wait()

            writer.write(b"User:")
            await writer.drain()
            user = await reader.readline()

            writer.write(b"Password:")
            await writer.drain()
            password = await reader.readline()
            self.logins.append((_text(user), _text(password)))

            if self.hold_logins > 0:
                # Take the password and say nothing more, as a gateway slow to check it would,
                # until the client hangs up.
                self.hold_logins -= 1
                self.login_held.set()
                await reader.read()
                return

            if not self.accept_auth or self.logins[-1] != (USER, PASSWORD):
                # The real gateway hangs up on bad credentials rather than saying so.
                writer.close()
                return

            # The real banner carries a trailing NUL.
            writer.write(b"Connected:\n\x00")
            await writer.drain()

            served = 0
            while True:
                line = await reader.readline()
                if not line:
                    return
                text = line.decode("ascii", errors="replace").strip()
                if not text or not text.startswith("{"):
                    continue
                request = json.loads(text)
                self.requests.append(request)

                flat: dict = {}
                for item in request.get("params", []):
                    flat.update(item)

                reply = self.responder(request["method"], flat, request["id"])
                if reply is not None:
                    writer.write(reply.encode("ascii") + b"\r\n")
                    await writer.drain()

                served += 1
                if self.drop_after is not None and served >= self.drop_after:
                    writer.close()
                    return
        except (ConnectionResetError, BrokenPipeError, asyncio.IncompleteReadError):
            return
        finally:
            self._writers.discard(writer)
            with contextlib.suppress(Exception):
                writer.close()


def _text(line: bytes) -> str:
    return line.decode("ascii", errors="replace").strip()


@pytest.fixture
async def gateway() -> AsyncIterator[FakeGateway]:
    gw = FakeGateway()
    await gw.start()
    yield gw
    await gw.stop()


@pytest.fixture
async def client(gateway: FakeGateway) -> AsyncIterator[UaiClient]:
    c = UaiClient("127.0.0.1", gateway.port, USER, PASSWORD)
    await c.async_connect()
    yield c
    await c.async_disconnect()


# ---------------------------------------------------------------------------
# Connection and authentication
# ---------------------------------------------------------------------------


async def test_connects_and_completes_the_handshake(gateway: FakeGateway) -> None:
    c = UaiClient("127.0.0.1", gateway.port, USER, PASSWORD)
    await c.async_connect()
    assert c.connected is True
    await c.async_disconnect()
    assert c.connected is False


async def test_rejected_auth_raises_auth_error(gateway: FakeGateway) -> None:
    gateway.accept_auth = False
    c = UaiClient("127.0.0.1", gateway.port, USER, "wrong")
    with pytest.raises(UaiAuthError):
        await c.async_connect()


async def test_unreachable_host_raises_connection_error() -> None:
    # Port 1 on loopback: reliably closed, and fails fast.
    c = UaiClient("127.0.0.1", 1, USER, PASSWORD, timeout=2.0)
    with pytest.raises(UaiConnectionError):
        await c.async_connect()


# ---------------------------------------------------------------------------
# Requests
# ---------------------------------------------------------------------------


async def test_ping_all_returns_every_node(client: UaiClient) -> None:
    assert await client.async_ping_all() == [SONESSE_50, SONESSE_30, IRISMO]


async def test_request_uses_the_list_params_shape(client: UaiClient, gateway: FakeGateway) -> None:
    await client.async_get_info(SONESSE_50)
    sent = gateway.requests[-1]
    assert sent["params"] == [{"targetID": SONESSE_50}]


async def test_info_parses_irregular_whitespace(client: UaiClient) -> None:
    info = await client.async_get_info(SONESSE_50)
    assert info == ("RoomE Bed B/O", "Sonesse 50DC")


async def test_numeric_position(client: UaiClient) -> None:
    assert await client.async_get_position(SONESSE_50) == 100


async def test_false_position_reads_as_unknown(client: UaiClient) -> None:
    """`false` means 'position unknown right now', not position 0."""
    assert await client.async_get_position(SONESSE_30) is None


async def test_unsupported_position_reads_as_unknown(client: UaiClient) -> None:
    assert await client.async_get_position(IRISMO) is None


async def test_position_supported_distinguishes_false_from_error(client: UaiClient) -> None:
    """The capability probe must tell the two apart.

    A Sonesse replying `false` is still position-capable; an Irismo replying
    `error` is not. Conflating them is what puts a dead slider on an Irismo.
    """
    assert await client.async_position_supported(SONESSE_30) is True
    assert await client.async_position_supported(IRISMO) is False


async def test_group_membership(client: UaiClient) -> None:
    assert await client.async_get_groups(IRISMO) == ["01010A"]


async def test_concurrent_requests_correlate_by_id(client: UaiClient) -> None:
    """Replies must reach the right waiter even when requests overlap."""
    results = await asyncio.gather(
        client.async_get_info(SONESSE_50),
        client.async_get_info(SONESSE_30),
        client.async_get_info(IRISMO),
    )
    assert [r[1] for r in results] == ["Sonesse 50DC", "Sonesse 30", "SDN Module"]


async def test_ids_are_not_reused_within_a_session(client: UaiClient, gateway: FakeGateway) -> None:
    for _ in range(5):
        await client.async_get_info(SONESSE_50)
    ids = [r["id"] for r in gateway.requests]
    assert len(ids) == len(set(ids))


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


async def test_discovery_assigns_capability_from_type(client: UaiClient) -> None:
    nodes = await client.async_discover_nodes()
    by_id = {n.node_id: n for n in nodes}

    assert by_id[SONESSE_50].capability is Capability.POSITIONAL
    assert by_id[SONESSE_30].capability is Capability.POSITIONAL
    assert by_id[IRISMO].capability is Capability.NON_POSITIONAL


async def test_discovery_uses_the_second_name_read(gateway: FakeGateway) -> None:
    """The gateway's first info reply can be a group-derived placeholder.

    On the reference bus every Irismo node first answered with its group's name
    plus a position index ("RoomI SH 1"), and only a second read returned
    the device's real label ("RoomI Shades"). Entity IDs come from the name
    and are assigned once, so taking the first answer would bake in a wrong ID.
    """
    reads: dict[str, int] = {}

    def responder(method: str, params: dict, msg_id: int) -> str:
        if method == "sdn.status.ping":
            return json.dumps({"result": [SONESSE_50], "id": msg_id})
        if method == "sdn.status.info":
            target = params["targetID"]
            reads[target] = reads.get(target, 0) + 1
            # First read: group-derived placeholder. Second: the real label.
            name = "RoomI SH 1" if reads[target] == 1 else "RoomI Shades"
            return json.dumps({"result": {"name": name, "type": "Sonesse 50DC"}, "id": msg_id})
        if method == "sdn.status.position":
            return json.dumps({"result": 0, "id": msg_id})
        return json.dumps({"result": [], "id": msg_id})

    gateway.responder = responder
    c = UaiClient("127.0.0.1", gateway.port, USER, PASSWORD)
    await c.async_connect()
    try:
        nodes = await c.async_discover_nodes()
    finally:
        await c.async_disconnect()

    assert nodes[0].name == "RoomI Shades"
    assert reads[SONESSE_50] == 2


async def test_http_label_overrides_the_telnet_name(client: UaiClient) -> None:
    """The gateway's HTTP label was authoritative on every node it served."""
    nodes = await client.async_discover_nodes({SONESSE_50: "RoomE Bed Blackout"})
    by_id = {n.node_id: n for n in nodes}
    assert by_id[SONESSE_50].name == "RoomE Bed Blackout"
    # Nodes the override does not cover keep their settled telnet name.
    assert by_id[IRISMO].name == "RoomI SH 1"


async def test_blank_override_does_not_erase_a_name(client: UaiClient) -> None:
    """A missing or empty HTTP label must not blank out a working name."""
    nodes = await client.async_discover_nodes({SONESSE_50: ""})
    by_id = {n.node_id: n for n in nodes}
    assert by_id[SONESSE_50].name == "RoomE Bed B/O"


async def test_discovery_does_not_demote_a_motor_that_replied_false(
    client: UaiClient,
) -> None:
    """CAP-06. Capability comes from the type string, so a bad reading must not
    change the entity's feature set between polls."""
    nodes = await client.async_discover_nodes()
    sonesse_30 = next(n for n in nodes if n.node_id == SONESSE_30)
    assert sonesse_30.capability is Capability.POSITIONAL
    assert sonesse_30.position is None


async def test_unknown_type_is_resolved_by_probing(gateway: FakeGateway) -> None:
    """Unrecognised hardware gets its capability measured, never assumed."""

    def responder(method: str, params: dict, msg_id: int) -> str:
        if method == "sdn.status.ping":
            return json.dumps({"result": ["AAAAAA", "BBBBBB"], "id": msg_id})
        if method == "sdn.status.info":
            return json.dumps(
                {"result": {"name": "Mystery", "type": "Totally New Motor"}, "id": msg_id}
            )
        if method == "sdn.status.position":
            # AAAAAA answers with a number, BBBBBB refuses.
            if params.get("targetID") == "AAAAAA":
                return json.dumps({"result": 42, "id": msg_id})
            return json.dumps({"error": -32600, "id": msg_id})
        return json.dumps({"result": [], "id": msg_id})

    gateway.responder = responder
    c = UaiClient("127.0.0.1", gateway.port, USER, PASSWORD)
    await c.async_connect()
    try:
        nodes = {n.node_id: n for n in await c.async_discover_nodes()}
        assert nodes["AAAAAA"].capability is Capability.POSITIONAL
        assert nodes["BBBBBB"].capability is Capability.NON_POSITIONAL
    finally:
        await c.async_disconnect()


async def test_discovery_skips_the_all_group(client: UaiClient, gateway: FakeGateway) -> None:
    def responder(method: str, params: dict, msg_id: int) -> str:
        if method == "sdn.group.get":
            return json.dumps({"result": ["010101", "01010A"], "id": msg_id})
        return FakeGateway.default_responder(method, params, msg_id)

    gateway.responder = responder
    nodes = await client.async_discover_nodes()
    for node in nodes:
        assert "010101" not in node.groups


# ---------------------------------------------------------------------------
# Resilience
# ---------------------------------------------------------------------------


async def test_reconnects_after_the_gateway_drops_the_link(gateway: FakeGateway) -> None:
    gateway.drop_after = 1
    c = UaiClient("127.0.0.1", gateway.port, USER, PASSWORD, timeout=3.0)
    await c.async_connect()
    try:
        assert await c.async_ping_all() == [SONESSE_50, SONESSE_30, IRISMO]
        gateway.drop_after = None
        # The link is gone; the next call must transparently reconnect.
        assert await c.async_get_position(SONESSE_50) == 100
        assert gateway.connections >= 2
    finally:
        await c.async_disconnect()


# ---------------------------------------------------------------------------
# Disconnecting when the caller is cancelled
#
# Home Assistant cancels an unload or a shutdown step that takes too long. A
# disconnect cancelled part-way must still close the link and drop its
# references, and must then end cancelled itself: one that swallows the
# cancellation lets its caller carry on as if nothing had happened.
# ---------------------------------------------------------------------------

#: How long the slow stand-ins below take to finish.
WIND_DOWN = 0.2


class SlowToStopReader:
    """A stream reader whose `readline` takes a moment to give up once cancelled.

    The real one gives up on the next turn of the event loop, which leaves a
    disconnect almost no time in which to be cancelled while it waits for the
    reader task to stop.
    """

    def __init__(self, reader: asyncio.StreamReader) -> None:
        self._reader = reader
        self.giving_up = asyncio.Event()

    async def readline(self) -> bytes:
        try:
            return await self._reader.readline()
        except asyncio.CancelledError:
            self.giving_up.set()
            await asyncio.sleep(WIND_DOWN)
            raise


class SlowToStopClient(UaiClient):
    """The real client, with its real reader loop reading through a SlowToStopReader."""

    async def _read_loop(self) -> None:
        self._reader = self.slow_reader = SlowToStopReader(self._reader)
        await super()._read_loop()


class SlowToCloseWriter:
    """A stream writer whose `wait_closed` takes a moment."""

    def __init__(self, writer: asyncio.StreamWriter) -> None:
        self._writer = writer
        self.closing = asyncio.Event()

    def write(self, data: bytes) -> None:
        self._writer.write(data)

    async def drain(self) -> None:
        await self._writer.drain()

    def close(self) -> None:
        self._writer.close()

    def is_closing(self) -> bool:
        return self._writer.is_closing()

    async def wait_closed(self) -> None:
        self.closing.set()
        await asyncio.sleep(WIND_DOWN)
        await self._writer.wait_closed()


def _assert_torn_down(
    c: UaiClient, writer: asyncio.StreamWriter | SlowToCloseWriter, reader_task: asyncio.Task
) -> None:
    assert writer.is_closing(), "the telnet link to the gateway was left open"
    assert reader_task.done(), "the reader task was left running"
    assert c._reader_task is None
    assert c._reader is None
    assert c._writer is None
    assert c.connected is False


async def test_a_cancelled_disconnect_ends_cancelled_and_still_cleans_up(
    gateway: FakeGateway,
) -> None:
    c = SlowToStopClient("127.0.0.1", gateway.port, USER, PASSWORD)
    await c.async_connect()
    assert await c.async_ping_all() == [SONESSE_50, SONESSE_30, IRISMO]
    writer, reader_task = c._writer, c._reader_task

    stopping = asyncio.create_task(c.async_disconnect())
    # The reader has been cancelled and is still finishing, so the disconnect
    # is waiting for it: cancel the disconnect there.
    await asyncio.wait_for(c.slow_reader.giving_up.wait(), timeout=5)
    stopping.cancel()
    await asyncio.wait([stopping], timeout=5)

    assert stopping.done()
    assert stopping.cancelled(), "the disconnect swallowed its caller's cancellation"
    _assert_torn_down(c, writer, reader_task)


async def test_a_plain_disconnect_still_completes(gateway: FakeGateway) -> None:
    c = SlowToStopClient("127.0.0.1", gateway.port, USER, PASSWORD)
    await c.async_connect()
    assert await c.async_ping_all() == [SONESSE_50, SONESSE_30, IRISMO]
    writer, reader_task = c._writer, c._reader_task

    stopping = asyncio.create_task(c.async_disconnect())
    await asyncio.wait([stopping], timeout=5)

    # The reader really did take its time, and its own CancelledError stayed
    # with it: the disconnect returned normally.
    assert c.slow_reader.giving_up.is_set()
    assert stopping.done()
    assert not stopping.cancelled()
    assert stopping.exception() is None
    _assert_torn_down(c, writer, reader_task)


async def test_a_disconnect_cancelled_while_the_link_closes_still_cleans_up(
    gateway: FakeGateway,
) -> None:
    c = UaiClient("127.0.0.1", gateway.port, USER, PASSWORD)
    await c.async_connect()
    assert await c.async_ping_all() == [SONESSE_50, SONESSE_30, IRISMO]
    c._writer = writer = SlowToCloseWriter(c._writer)
    reader_task = c._reader_task

    stopping = asyncio.create_task(c.async_disconnect())
    await asyncio.wait_for(writer.closing.wait(), timeout=5)
    stopping.cancel()
    await asyncio.wait([stopping], timeout=5)

    assert stopping.done()
    assert stopping.cancelled()
    _assert_torn_down(c, writer, reader_task)


# ---------------------------------------------------------------------------
# A login that doesn't finish (#11)
#
# The client stores the link before it logs in. Whatever ends the login early, the gateway
# turning it down, an unexpected error or the caller's cancellation, has to take that link with
# it. Left stored, it makes the client look connected with nothing reading the link, so later
# requests wait for replies that never come instead of reconnecting.
# ---------------------------------------------------------------------------


class LoginWatchingClient(UaiClient):
    """The real client, holding on to the link its last login ran on.

    With `slow_close` set, that link takes a moment to finish closing.
    """

    slow_close = False

    async def _authenticate(self) -> None:
        if self.slow_close:
            self._writer = SlowToCloseWriter(self._writer)
        self.login_writer = self._writer
        await super()._authenticate()


def _assert_login_torn_down(c: LoginWatchingClient) -> None:
    assert c.login_writer.is_closing(), "the telnet link of the unfinished login was left open"
    assert c._reader is None
    assert c._writer is None
    assert c._reader_task is None
    assert c.connected is False


async def test_a_login_cancelled_part_way_ends_cancelled_and_leaves_nothing_behind(
    gateway: FakeGateway,
) -> None:
    gateway.hold_logins = 1
    c = LoginWatchingClient("127.0.0.1", gateway.port, USER, PASSWORD, timeout=5.0)
    try:
        connecting = asyncio.create_task(c.async_connect())
        await asyncio.wait_for(gateway.login_held.wait(), timeout=5)
        connecting.cancel()
        await asyncio.wait([connecting], timeout=5)

        assert connecting.done()
        assert connecting.cancelled(), "the login swallowed its caller's cancellation"
        _assert_login_torn_down(c)

        # The next request opens a new link, logs in on it and gets its answer.
        assert await c.async_get_info(SONESSE_50) == ("RoomE Bed B/O", "Sonesse 50DC")
        assert gateway.connections == 2
        assert c.connected is True
    finally:
        await c.async_disconnect()


async def test_a_login_cancelled_again_while_its_link_closes_still_leaves_nothing_behind(
    gateway: FakeGateway,
) -> None:
    gateway.hold_logins = 1
    c = LoginWatchingClient("127.0.0.1", gateway.port, USER, PASSWORD, timeout=5.0)
    c.slow_close = True
    try:
        connecting = asyncio.create_task(c.async_connect())
        await asyncio.wait_for(gateway.login_held.wait(), timeout=5)
        connecting.cancel()
        # The teardown has closed the link and waits for it to finish closing: cancel the
        # login again there.
        closing = asyncio.create_task(c.login_writer.closing.wait())
        await asyncio.wait([connecting, closing], timeout=5, return_when=asyncio.FIRST_COMPLETED)
        closing.cancel()
        assert c.login_writer.closing.is_set(), "the cancelled login did not close its link"
        assert not connecting.done()
        connecting.cancel()
        await asyncio.wait([connecting], timeout=5)

        assert connecting.done()
        assert connecting.cancelled()
        _assert_login_torn_down(c)
    finally:
        await c.async_disconnect()


async def test_a_rejected_login_still_leaves_nothing_behind(gateway: FakeGateway) -> None:
    gateway.accept_auth = False
    c = LoginWatchingClient("127.0.0.1", gateway.port, USER, "wrong")
    try:
        with pytest.raises(UaiAuthError):
            await c.async_connect()
        _assert_login_torn_down(c)
    finally:
        await c.async_disconnect()


async def test_any_other_error_in_the_login_leaves_nothing_behind_and_is_raised_as_it_was(
    gateway: FakeGateway,
) -> None:
    # The login sends the password as ASCII, so one that isn't fails part-way, and not with a
    # UaiError.
    c = LoginWatchingClient("127.0.0.1", gateway.port, USER, "pässword")
    try:
        with pytest.raises(UnicodeEncodeError):
            await c.async_connect()
        _assert_login_torn_down(c)
    finally:
        await c.async_disconnect()


# ---------------------------------------------------------------------------
# A link that can't carry a request (#14)
#
# Two kinds of link nothing will answer on: one the gateway hung up, which asyncio keeps
# half-open after the reader has read its EOF, and one still logging in. A request must not go
# out on either. It reconnects at once after a hang-up, and it waits for a login another task
# has begun instead of writing into its prompts.
# ---------------------------------------------------------------------------

#: The client's timeout in these tests. A request that waits for it has waited too long.
LINK_TIMEOUT = 2.0

INFO_50 = ("RoomE Bed B/O", "Sonesse 50DC")


async def _until_the_hang_up_is_read(c: UaiClient) -> None:
    """Wait until the client's reader has read the gateway's hang-up and ended."""
    reader_task = c._reader_task
    assert reader_task is not None
    await asyncio.wait([reader_task], timeout=5)
    assert reader_task.done(), "the client never read the gateway's hang-up"


async def _end(*tasks: asyncio.Task | None) -> None:
    """Cancel whatever a failed test left running, and wait for it to end."""
    started = [task for task in tasks if task is not None]
    for task in started:
        task.cancel()
    if started:
        await asyncio.wait(started, timeout=5)
    for task in started:
        # A failed test may not have looked at how a task ended. Look, so asyncio doesn't log
        # its exception as never retrieved.
        if task.done() and not task.cancelled():
            task.exception()


async def test_a_link_the_gateway_hung_up_does_not_look_connected(gateway: FakeGateway) -> None:
    gateway.drop_after = 1
    c = UaiClient("127.0.0.1", gateway.port, USER, PASSWORD, timeout=LINK_TIMEOUT)
    await c.async_connect()
    try:
        assert await c.async_ping_all() == [SONESSE_50, SONESSE_30, IRISMO]
        await _until_the_hang_up_is_read(c)

        assert c.connected is False, "a link the gateway hung up still looks connected"
    finally:
        await c.async_disconnect()


async def test_a_request_after_the_gateway_hangs_up_reconnects_at_once(
    gateway: FakeGateway,
) -> None:
    gateway.drop_after = 1
    c = UaiClient("127.0.0.1", gateway.port, USER, PASSWORD, timeout=LINK_TIMEOUT)
    await c.async_connect()
    try:
        assert await c.async_ping_all() == [SONESSE_50, SONESSE_30, IRISMO]
        gateway.drop_after = None
        await _until_the_hang_up_is_read(c)

        loop = asyncio.get_running_loop()
        started = loop.time()
        assert await c.async_get_info(SONESSE_50) == INFO_50
        assert loop.time() - started < LINK_TIMEOUT / 2, "the request waited on the dead link"
        assert gateway.connections == 2
    finally:
        await c.async_disconnect()


async def test_a_request_made_during_another_tasks_login_waits_for_it(
    gateway: FakeGateway,
) -> None:
    gateway.hold_prompts = 1
    c = UaiClient("127.0.0.1", gateway.port, USER, PASSWORD, timeout=LINK_TIMEOUT)
    connecting = asyncio.create_task(c.async_connect())
    requesting = None
    try:
        await asyncio.wait_for(gateway.prompt_held.wait(), timeout=5)
        # The login has its link and waits for the first prompt. Another task asks for something
        # and gets every chance to write.
        requesting = asyncio.create_task(c.async_get_info(SONESSE_50))
        await asyncio.sleep(0.1)
        gateway.release_prompt.set()
        await asyncio.wait([connecting, requesting], timeout=5)

        assert gateway.logins == [(USER, PASSWORD)], "a request went into the login prompts"
        assert connecting.result() is None
        assert requesting.result() == INFO_50
        assert gateway.connections == 1
    finally:
        await _end(connecting, requesting)
        await c.async_disconnect()


async def test_a_request_held_up_while_the_link_drops_stays_out_of_the_next_login(
    gateway: FakeGateway,
) -> None:
    c = UaiClient("127.0.0.1", gateway.port, USER, PASSWORD, timeout=LINK_TIMEOUT)
    await c.async_connect()
    gateway.hold_prompts = 1
    connecting = requesting = None
    try:
        async with c._write_lock:
            # A request finds the link up, and waits for its turn to write.
            requesting = asyncio.create_task(c.async_get_info(SONESSE_50))
            await asyncio.sleep(0.05)
            # Meanwhile the gateway hangs up, and a poll starts logging in on a new link.
            gateway.hang_up()
            await _until_the_hang_up_is_read(c)
            connecting = asyncio.create_task(c.async_connect())
            await asyncio.wait_for(gateway.prompt_held.wait(), timeout=LINK_TIMEOUT)
        # The request may write now, while the login waits for its first prompt.
        await asyncio.sleep(0.1)
        gateway.release_prompt.set()
        await asyncio.wait([connecting, requesting], timeout=5)

        assert gateway.logins == [(USER, PASSWORD)] * 2, "a request went into the login prompts"
        assert connecting.result() is None
        assert requesting.result() == INFO_50
        assert gateway.connections == 2
    finally:
        await _end(connecting, requesting)
        await c.async_disconnect()


# ---------------------------------------------------------------------------
# A cancelled request (#15)
#
# A request cancelled while it waits, for its turn to write or for its reply, must leave no
# entry in the pending table. One left there that never went out has nothing to complete it,
# and when the next teardown fails it, nothing retrieves the error: asyncio then logs "Future
# exception was never retrieved" at ERROR once it collects the future.
# ---------------------------------------------------------------------------


def _never_answer(method: str, params: dict, msg_id: int) -> None:
    return None


async def test_a_cancelled_request_leaves_nothing_pending(gateway: FakeGateway) -> None:
    gateway.responder = _never_answer
    c = UaiClient("127.0.0.1", gateway.port, USER, PASSWORD, timeout=LINK_TIMEOUT)
    await c.async_connect()
    answering = queued = None
    try:
        # One request is cancelled while it waits for its reply...
        answering = asyncio.create_task(c.async_get_info(SONESSE_50))
        async with asyncio.timeout(5):
            while not gateway.requests:
                await asyncio.sleep(0.01)
        answering.cancel()
        # ...and one while it waits for its turn to write.
        async with c._write_lock:
            queued = asyncio.create_task(c.async_get_info(SONESSE_30))
            await asyncio.sleep(0.05)
            queued.cancel()
            await asyncio.wait([answering, queued], timeout=5)

        assert answering.cancelled()
        assert queued.cancelled()
        assert c._pending == {}, "a cancelled request left its entry in the pending table"
    finally:
        await _end(answering, queued)
        await c.async_disconnect()


async def test_a_request_cancelled_before_it_went_out_logs_no_error_at_the_next_disconnect(
    gateway: FakeGateway, caplog: pytest.LogCaptureFixture
) -> None:
    c = UaiClient("127.0.0.1", gateway.port, USER, PASSWORD, timeout=LINK_TIMEOUT)
    await c.async_connect()
    queued = None
    try:
        async with c._write_lock:
            queued = asyncio.create_task(c.async_get_info(SONESSE_30))
            await asyncio.sleep(0.05)
            queued.cancel()
            await asyncio.wait([queued], timeout=5)
        assert queued.cancelled()
    finally:
        await _end(queued)
        await c.async_disconnect()

    # asyncio logs an exception nobody retrieved when it collects the future that holds it.
    del queued
    gc.collect()
    assert "never retrieved" not in caplog.text


# ---------------------------------------------------------------------------
# A line over the reader's limit (#21)
#
# `StreamReader.readline()` raises ValueError for a line longer than the stream's limit, 64 KiB by
# default, which the client keeps. Nothing this gateway sends comes close: its longest reply, a
# ping of 49 nodes, is about half a kilobyte. A line that long means the stream has lost its
# framing, so it ends the link like any other read failure: a request waiting on it retries once
# on a new link, as after a hang-up, and fails with UaiConnectionError if that fails too; the next
# request reconnects. It must not leave the reader's ValueError for a request or a disconnect to
# raise, which is what the teardown that awaits the reader did with it.
# ---------------------------------------------------------------------------

#: One byte past asyncio's default stream limit, which `asyncio.open_connection` gives the client.
OVER_THE_LIMIT = 2**16 + 1


def _a_line_over_the_limit(msg_id: int | None = None) -> str:
    """A reply to `msg_id`, or chatter with no id, whose line runs past the reader's limit."""
    return json.dumps({"result": "x" * OVER_THE_LIMIT, "id": msg_id})


async def _until_the_reader_ends(c: UaiClient) -> None:
    reader_task = c._reader_task
    assert reader_task is not None
    await asyncio.wait([reader_task], timeout=5)
    assert reader_task.done(), "the client's reader went on reading"


async def test_a_line_over_the_limit_ends_the_link_and_the_next_request_reconnects(
    gateway: FakeGateway, caplog: pytest.LogCaptureFixture
) -> None:
    c = UaiClient("127.0.0.1", gateway.port, USER, PASSWORD, timeout=LINK_TIMEOUT)
    await c.async_connect()
    try:
        gateway.broadcast(_a_line_over_the_limit().encode("ascii") + b"\r\n")
        await _until_the_reader_ends(c)
        assert c.connected is False, "a link whose reader has stopped still looks connected"

        assert await c.async_get_info(SONESSE_50) == INFO_50
        assert gateway.connections == 2
        assert c.connected is True
        assert "longer than" in caplog.text, "the dropped link left no trace in the log"
    finally:
        await c.async_disconnect()


async def test_a_request_whose_reply_runs_over_the_limit_reconnects_once_and_gets_its_answer(
    gateway: FakeGateway,
) -> None:
    replies = 0

    def first_reply_too_long(method: str, params: dict, msg_id: int) -> str | None:
        nonlocal replies
        replies += 1
        if replies == 1:
            return _a_line_over_the_limit(msg_id)
        return FakeGateway.default_responder(method, params, msg_id)

    gateway.responder = first_reply_too_long
    c = UaiClient("127.0.0.1", gateway.port, USER, PASSWORD, timeout=LINK_TIMEOUT)
    await c.async_connect()
    try:
        assert await c.async_get_info(SONESSE_50) == INFO_50
        assert gateway.connections == 2
    finally:
        await c.async_disconnect()


async def test_a_request_whose_replies_keep_running_over_the_limit_fails_as_a_dropped_link(
    gateway: FakeGateway,
) -> None:
    gateway.responder = lambda method, params, msg_id: _a_line_over_the_limit(msg_id)
    c = UaiClient("127.0.0.1", gateway.port, USER, PASSWORD, timeout=LINK_TIMEOUT)
    await c.async_connect()
    try:
        with pytest.raises(UaiConnectionError):
            await c.async_get_info(SONESSE_50)
        assert c._pending == {}
    finally:
        await c.async_disconnect()


async def test_a_disconnect_after_a_line_over_the_limit_completes(gateway: FakeGateway) -> None:
    c = UaiClient("127.0.0.1", gateway.port, USER, PASSWORD, timeout=LINK_TIMEOUT)
    await c.async_connect()
    writer, reader_task = c._writer, c._reader_task
    gateway.broadcast(_a_line_over_the_limit().encode("ascii") + b"\r\n")
    await _until_the_reader_ends(c)

    await c.async_disconnect()

    _assert_torn_down(c, writer, reader_task)


# ---------------------------------------------------------------------------
# Request-id collision across telnet sessions (IRIS-09)
# ---------------------------------------------------------------------------


def test_request_ids_start_high_and_differ_per_connection() -> None:
    """The gateway broadcasts replies to EVERY open telnet session.

    Measured on the reference gateway: a connection that had sent only ids
    5001-5003 received fourteen replies carrying ids 8703-8716 -- another
    session's traffic, arriving on ours. Correlation is by id alone, because a
    reply echoes neither the method nor the target, so a reply whose id happens
    to match one of our pending requests would be accepted as ours and store
    one motor's position on another.

    A fixed base of 1000 made that inevitable rather than unlikely: polling 40
    motors a minute sweeps the counter straight through the range other clients
    use. Starting high and at an unpredictable point does not make collision
    impossible, but it moves it from "a few hours" to "effectively never".
    """
    bases = {UaiClient("host", 23, "", "")._msg_id for _ in range(25)}

    assert len(bases) > 1, "a fixed base collides with other sessions predictably"
    assert all(base >= MIN_REQUEST_ID for base in bases)
    assert all(base <= MAX_REQUEST_ID for base in bases)


def test_ids_still_increase_within_one_connection() -> None:
    """Whatever the base, ids must remain unique per connection."""
    client = UaiClient("host", 23, "", "")
    ids = [client._next_id() for _ in range(5)]

    assert ids == sorted(ids)
    assert len(set(ids)) == 5
