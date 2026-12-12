"""The probe must never be able to move a motor, and the one that does moves only its own.

These are real blinds in an occupied home. The allowlist in probe_uai is the
only thing standing between a typo and a room full of shades slamming shut, so
it gets a test that fails loudly rather than a comment saying we were careful.
probe_irismo_stop.py moves one blind, and `vet()` checks every command it is
about to send: the method, and the node ID the command actually carries. These
run on fakes: no table, socket or gateway is touched.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import probe_irismo_stop
from probe_uai import UnsafeMethodError, assert_read_only

MUTATING_METHODS = [
    "sdn.move.up",
    "sdn.move.down",
    "sdn.move.stop",
    "sdn.move.to",
    "sdn.move.ip",
    "sdn.group.move.up",
    "sdn.set.position",
    "sdn.ctrl.moveto",
    "move.up",
]

UNKNOWN_METHODS = [
    "",
    "anything.else",
    "sdn.status.pingg",
    "SDN.STATUS.PING",  # case must not slip through
]

READ_ONLY_METHODS = [
    "sdn.status.ping",
    "sdn.status.info",
    "sdn.status.position",
    "sdn.group.get",
]


@pytest.mark.parametrize("method", MUTATING_METHODS)
def test_mutating_methods_are_refused(method: str) -> None:
    with pytest.raises(UnsafeMethodError):
        assert_read_only(method)


@pytest.mark.parametrize("method", UNKNOWN_METHODS)
def test_unknown_methods_fail_closed(method: str) -> None:
    """Anything not explicitly allowed is refused, rather than assumed safe."""
    with pytest.raises(UnsafeMethodError):
        assert_read_only(method)


@pytest.mark.parametrize("method", READ_ONLY_METHODS)
def test_read_only_methods_are_permitted(method: str) -> None:
    assert_read_only(method)


# -- probe_irismo_stop.py: one blind, three methods ----------------------------

#: Placeholders for the real IDs: TARGET's, and another motor's.
TARGET_REAL, OTHER_REAL = "AAA111", "BBB222"


@pytest.fixture
def stop_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    """The table, faked: TARGET is AAA111. Anything else isn't in it."""

    def fake_real_ids(made_up: list[str]) -> dict[str, str]:
        assert list(made_up) == [probe_irismo_stop.TARGET]
        return {probe_irismo_stop.TARGET: TARGET_REAL}

    monkeypatch.setattr(probe_irismo_stop, "real_ids", fake_real_ids)


class _FakeWriter:
    def __init__(self) -> None:
        self.sent: list[bytes] = []

    def write(self, data: bytes) -> None:
        self.sent.append(data)

    async def drain(self) -> None:
        return None


def _session(address: str) -> tuple[probe_irismo_stop.Session, _FakeWriter]:
    session = probe_irismo_stop.Session("192.168.1.50", 23, "user", "password", address)
    writer = _FakeWriter()
    session.writer = writer  # type: ignore[assignment]
    return session, writer


@pytest.mark.parametrize("method", sorted(probe_irismo_stop.PERMITTED))
def test_the_stop_probe_sends_its_three_methods_to_its_own_blind(
    stop_probe: None, method: str
) -> None:
    probe_irismo_stop.vet(method, TARGET_REAL)
    session, writer = _session(TARGET_REAL)
    asyncio.run(session.command(method, 5001))
    sent = json.loads(writer.sent[0].decode("ascii"))
    assert sent == {"method": method, "params": [{"targetID": TARGET_REAL}], "id": 5001}


@pytest.mark.parametrize("address", [OTHER_REAL, "aaa111", "AA.A1.11", "", "*"])
def test_the_stop_probe_refuses_any_other_node(stop_probe: None, address: str) -> None:
    """vet() checks the ID the command carries, not the made-up name it was given."""
    with pytest.raises(RuntimeError) as raised:
        probe_irismo_stop.vet("sdn.move.stop", address)
    message = str(raised.value)
    assert probe_irismo_stop.TARGET in message
    assert TARGET_REAL not in message and OTHER_REAL not in message, "it named a real ID"


def test_a_session_built_for_another_node_sends_nothing(stop_probe: None) -> None:
    session, writer = _session(OTHER_REAL)
    with pytest.raises(RuntimeError):
        asyncio.run(session.command("sdn.move.down", 5001))
    assert writer.sent == []
    assert session.log == []


@pytest.mark.parametrize("method", [*MUTATING_METHODS[3:], "sdn.status.ping", ""])
def test_the_stop_probe_refuses_any_other_method(stop_probe: None, method: str) -> None:
    session, writer = _session(TARGET_REAL)
    with pytest.raises(RuntimeError, match="refusing"):
        asyncio.run(session.command(method, 5001))
    assert writer.sent == []


if __name__ == "__main__":
    # Standalone runner so this is checkable before pytest is installed.
    failures = 0
    for m in MUTATING_METHODS + UNKNOWN_METHODS:
        try:
            assert_read_only(m)
            print(f"  !! LEAKED: {m!r}")
            failures += 1
        except UnsafeMethodError:
            print(f"  refused : {m!r}")
    for m in READ_ONLY_METHODS:
        try:
            assert_read_only(m)
            print(f"  allowed : {m!r}")
        except UnsafeMethodError:
            print(f"  !! WRONGLY BLOCKED: {m!r}")
            failures += 1
    print(f"\n{'FAIL' if failures else 'PASS'}: {failures} problem(s)")
    raise SystemExit(1 if failures else 0)
