import asyncio

import pytest

from lxi_host.event_log import EventLog
from lxi_host.events import EventSender
from lxi_host.trigger_bus import ChannelSettings, TriggerBus

INPUT = ChannelSettings(is_input=True)
OUTPUT = ChannelSettings(is_output=True)


class Hardware:
    def __init__(self) -> None:
        self.settings: dict[int, ChannelSettings] = {}
        self.signals: list[tuple[int, bool]] = []

    async def configure(self, channel: int, settings: ChannelSettings) -> None:
        self.settings[channel] = settings

    def drive(self, channel: int, is_on: bool) -> None:
        self.signals.append((channel, is_on))


def test_channels_are_disabled_at_first() -> None:
    async def run() -> None:
        hardware = Hardware()
        bus = TriggerBus(hardware)
        await bus.start()
        assert hardware.settings == dict.fromkeys(range(8), ChannelSettings())
        assert not bus.send(0, True)
        await bus.configure(0, OUTPUT)
        assert bus.settings == (OUTPUT, *[ChannelSettings()] * 7)
        assert hardware.settings[0] == OUTPUT
        assert bus.send(0, True)
        assert hardware.signals == [(0, True)]

    asyncio.run(run())


def test_signals_from_the_bus(caplog: pytest.LogCaptureFixture) -> None:
    async def run() -> None:
        signals = []
        log = EventLog()
        bus = TriggerBus(Hardware(), log=log)

        async def record(is_on: bool) -> None:
            signals.append(is_on)

        async def fail(_: bool) -> None:
            raise RuntimeError("broken")

        for channel in (0, 1, 3):
            await bus.configure(channel, INPUT)
        for channel in (0, 2, 3):
            bus.on(channel, record)
        bus.on(1, fail)
        bus.on(3, None)
        bus.receive(0, True)
        bus.receive(1, True)
        bus.receive(2, True)  # Not an input
        bus.receive(3, True)
        bus.receive(0, False)
        await asyncio.sleep(0.01)
        assert signals == [True, False]
        assert [entry.split(" ", 1)[1] for entry in log.read()] == [
            "Received LXI0 on",
            "Received LXI1 on",
            "Received LXI3 on",
            "Received LXI0 off",
        ]

    asyncio.run(run())
    assert "The response to the trigger channel LXI1 failed" in caplog.text


@pytest.mark.parametrize(
    ("settings", "is_driven"),
    [
        (ChannelSettings(is_output=True), True),
        (ChannelSettings(is_output=True, is_wired_or=True), False),
        (ChannelSettings(is_wired_or=True, has_bias=True), True),
    ],
)
def test_drive_mode(settings: ChannelSettings, is_driven: bool) -> None:
    assert settings.is_driven == is_driven


@pytest.mark.parametrize("channel", [-1, 8])
def test_channel_that_does_not_exist(channel: int) -> None:
    with pytest.raises(ValueError, match="channels 0 to 7"):
        TriggerBus(Hardware()).receive(channel, True)


def test_events_on_the_bus() -> None:
    async def run() -> None:
        hardware = Hardware()
        bus = TriggerBus(hardware)
        await bus.configure(7, OUTPUT)
        sender = EventSender(["127.0.0.1"], trigger_bus=bus)
        # With only one state, the channel would never turn off
        sender.set_output("Settling", "/LXI7", only_state=True)
        await sender.start()
        sender.send("Settling", True)
        sender.send("Settling", False)
        assert hardware.signals == [(7, True), (7, False)]
        for name in ("/LXI8", "/LAN0"):
            with pytest.raises(ValueError, match="has no output"):
                sender.set_output("Settling", name)
        await sender.close()

    asyncio.run(run())
