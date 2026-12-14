"""What a setup leaves behind when it fails after connecting (#16, #22).

The gateway sends every reply to every open telnet session, so a link that a failed setup leaves
open goes on receiving the traffic of the one the next attempt opens. Home Assistant runs an
entry's on-unload callbacks after a setup that didn't succeed, but none of this integration's
closes the client, and it doesn't call `async_unload_entry` for an entry that never loaded. So the
setup closes the link itself, whatever ends it after the connect.

For the same reason nothing else removes the coordinator the setup stores in `hass.data` for the
platforms to find. So the setup removes it too when it fails, a cancellation included (#22).
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.ha_somfy import async_setup_entry
from custom_components.ha_somfy.const import DOMAIN
from custom_components.ha_somfy.uai.client import UaiConnectionError

from .conftest import ENTRY_DATA


@pytest.fixture
def entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(domain=DOMAIN, data=ENTRY_DATA, entry_id="test_entry")
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
def client(mock_client: AsyncMock) -> Iterator[AsyncMock]:
    """The setup's telnet client is the mock, and its two web reads find nothing."""
    integration = "custom_components.ha_somfy"
    with (
        patch(f"{integration}.UaiClient", return_value=mock_client),
        patch(f"{integration}.async_fetch_group_names", new=AsyncMock(return_value={})),
        patch(f"{integration}.async_fetch_gateway_info", new=AsyncMock(return_value={})),
    ):
        yield mock_client


async def _set_up(hass: HomeAssistant, entry: MockConfigEntry) -> bool:
    loaded = await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return loaded


async def test_a_setup_that_works_leaves_the_link_open_until_unload(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock
) -> None:
    assert await _set_up(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    client.async_disconnect.assert_not_awaited()

    assert await hass.config_entries.async_unload(entry.entry_id)
    client.async_disconnect.assert_awaited_once()


async def test_a_ping_that_fails_closes_the_link_once_and_retries_later(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock
) -> None:
    client.async_ping_all.side_effect = UaiConnectionError("no answer")

    assert not await _set_up(hass, entry)
    client.async_disconnect.assert_awaited_once()
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_a_bus_with_no_motors_closes_the_link_once_and_retries_later(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock
) -> None:
    client.async_discover_nodes.return_value = []

    assert not await _set_up(hass, entry)
    client.async_disconnect.assert_awaited_once()
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_a_discovery_that_fails_closes_the_link_and_retries_later(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock
) -> None:
    # The coordinator reports the client's error as UpdateFailed, not as a UaiError.
    client.async_discover_nodes.side_effect = UaiConnectionError("the link dropped")

    assert not await _set_up(hass, entry)
    client.async_disconnect.assert_awaited_once()
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_an_error_after_the_first_refresh_closes_the_link(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock
) -> None:
    with patch(
        "custom_components.ha_somfy.async_fetch_gateway_info",
        new=AsyncMock(side_effect=RuntimeError("unexpected")),
    ):
        assert not await _set_up(hass, entry)
    client.async_disconnect.assert_awaited_once()
    assert entry.state is ConfigEntryState.SETUP_ERROR


async def test_an_unexpected_error_closes_the_link_and_is_raised_as_it_was(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock
) -> None:
    client.async_discover_nodes.side_effect = ValueError("unexpected")

    with pytest.raises(ValueError, match="unexpected"):
        await async_setup_entry(hass, entry)
    client.async_disconnect.assert_awaited_once()


async def test_a_setup_cancelled_after_the_connect_closes_the_link_and_ends_cancelled(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock
) -> None:
    pinging = asyncio.Event()

    async def ping_that_hangs() -> list[str]:
        pinging.set()
        await asyncio.Event().wait()
        return []

    client.async_ping_all.side_effect = ping_that_hangs
    setting_up = asyncio.create_task(async_setup_entry(hass, entry))
    await asyncio.wait_for(pinging.wait(), timeout=5)
    setting_up.cancel()
    await asyncio.wait([setting_up], timeout=5)

    assert setting_up.cancelled(), "the setup swallowed its caller's cancellation"
    client.async_disconnect.assert_awaited_once()


async def _forward_that_hangs(forwarding: asyncio.Event) -> None:
    forwarding.set()
    await asyncio.Event().wait()


def _stored(hass: HomeAssistant, entry: MockConfigEntry) -> object | None:
    return hass.data.get(DOMAIN, {}).get(entry.entry_id)


async def test_a_setup_cancelled_while_forwarding_the_platforms_leaves_nothing_in_hass_data(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock
) -> None:
    forwarding = asyncio.Event()
    stored_while_forwarding: list[object | None] = []

    async def forward(*_args: object) -> None:
        stored_while_forwarding.append(_stored(hass, entry))
        await _forward_that_hangs(forwarding)

    # The setup is called directly, so it can be cancelled; the first refresh runs only while Home
    # Assistant is setting the entry up.
    entry.mock_state(hass, ConfigEntryState.SETUP_IN_PROGRESS)
    with patch.object(
        hass.config_entries, "async_forward_entry_setups", new=AsyncMock(side_effect=forward)
    ):
        setting_up = asyncio.create_task(async_setup_entry(hass, entry))
        await asyncio.wait_for(forwarding.wait(), timeout=5)
        setting_up.cancel()
        await asyncio.wait([setting_up], timeout=5)

    assert stored_while_forwarding[0] is not None, "the platforms had no coordinator to find"
    assert setting_up.cancelled(), "the setup swallowed its caller's cancellation"
    client.async_disconnect.assert_awaited_once()
    assert _stored(hass, entry) is None, "the cancelled setup left its coordinator in hass.data"


async def test_a_setup_cancelled_again_while_it_disconnects_still_leaves_nothing_in_hass_data(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock
) -> None:
    forwarding = asyncio.Event()
    disconnecting = asyncio.Event()

    async def forward(*_args: object) -> None:
        await _forward_that_hangs(forwarding)

    async def disconnect_that_hangs() -> None:
        disconnecting.set()
        await asyncio.Event().wait()

    client.async_disconnect.side_effect = disconnect_that_hangs
    entry.mock_state(hass, ConfigEntryState.SETUP_IN_PROGRESS)
    with patch.object(
        hass.config_entries, "async_forward_entry_setups", new=AsyncMock(side_effect=forward)
    ):
        setting_up = asyncio.create_task(async_setup_entry(hass, entry))
        await asyncio.wait_for(forwarding.wait(), timeout=5)
        setting_up.cancel()
        # The setup is closing the link: cancel it again there.
        await asyncio.wait_for(disconnecting.wait(), timeout=5)
        assert not setting_up.done()
        setting_up.cancel()
        await asyncio.wait([setting_up], timeout=5)

    assert setting_up.cancelled()
    assert _stored(hass, entry) is None, "a second cancellation left the coordinator in hass.data"


async def test_a_forward_that_fails_closes_the_link_and_leaves_nothing_in_hass_data(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock
) -> None:
    # Home Assistant raises out of the forward when it can't load a platform. A platform that
    # fails to set up is caught and logged inside the forward instead.
    with patch.object(
        hass.config_entries,
        "async_forward_entry_setups",
        new=AsyncMock(side_effect=ImportError("no cover platform")),
    ):
        assert not await _set_up(hass, entry)
    client.async_disconnect.assert_awaited_once()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert _stored(hass, entry) is None, "the failed setup left its coordinator in hass.data"
