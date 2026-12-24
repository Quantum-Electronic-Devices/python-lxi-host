import asyncio

import pytest

from lxi_host.scpi import Context, Identity, Instrument, Number, Session, TcpServer

TIMEOUT = 10


@pytest.fixture
def voltages() -> list[float]:
    return []


@pytest.fixture
def instrument(voltages: list[float]) -> Instrument:
    instrument = Instrument(Identity("Maker", "Model 1", "42", "1.0"))
    instrument.add_lock_commands()

    @instrument.command("VOLTage", Number())
    async def set_voltage(context: Context, voltage: float) -> None:
        voltages.append(voltage)

    @instrument.command("VOLTage?")
    async def get_voltage(context: Context) -> float:
        return voltages[-1]

    @instrument.command("ABORt", ignores_lock=True)
    async def abort(context: Context) -> None:
        voltages.append(0)

    return instrument


def test_lock(instrument: Instrument, voltages: list[float]) -> None:
    async def main() -> None:
        first, second = Session(instrument), Session(instrument)
        assert await first.execute("SYST:LOCK:OWN?") == "NONE"
        assert await first.execute("SYST:LOCK:REQ?") == "1"
        assert await first.execute("SYST:LOCK:REQ?") == "1"
        assert await second.execute("SYST:LOCK:REQ?;OWN?") == "0;REM"

        await first.execute("VOLT 1")
        # The rest of the message still runs
        assert await second.execute("VOLT 2;VOLT?") == "1.0"
        error = await second.execute("SYST:ERR?")
        assert error is not None and error.startswith('-203,"Command protected;')
        await second.execute("ABOR;*ESE 1;*CLS;SYST:LOCK:REL")
        assert await second.execute("*ESE?;:SYST:ERR:COUN?;:SYST:LOCK:OWN?") == "1;0;REM"
        assert voltages == [1, 0]

        await first.execute("SYST:LOCK:REL")
        await second.execute("VOLT 3")
        assert await second.execute("SYST:LOCK:OWN?") == "NONE"
        assert voltages == [1, 0, 3]

    asyncio.run(main())


def test_lock_ends_with_the_session(instrument: Instrument) -> None:
    async def main() -> None:
        first, second = Session(instrument), Session(instrument)
        await first.execute("SYST:LOCK:REQ?")
        second.close()
        assert await second.execute("SYST:LOCK:REQ?") == "0"
        first.close()
        assert await second.execute("SYST:LOCK:REQ?") == "1"

    asyncio.run(main())


def test_lock_ends_with_the_connection(instrument: Instrument) -> None:
    async def main() -> None:
        async with asyncio.timeout(TIMEOUT):
            server = TcpServer(instrument, "127.0.0.1", 0)
            await server.start()
            reader, writer = await asyncio.open_connection("127.0.0.1", server.port)
            writer.write(b"SYST:LOCK:REQ?\n")
            assert await reader.readline() == b"1\n"
            session = Session(instrument)
            assert await session.execute("SYST:LOCK:REQ?") == "0"
            writer.close()
            while await session.execute("SYST:LOCK:REQ?") == "0":  # noqa: ASYNC110
                await asyncio.sleep(0.01)
            await server.close()

    asyncio.run(main())


def test_macros_during_a_lock(instrument: Instrument, voltages: list[float]) -> None:
    """Each client has its own macros, but they can't get around the lock."""

    async def main() -> None:
        first, second = Session(instrument), Session(instrument)
        await first.execute("SYST:LOCK:REQ?")
        await second.execute("*DMC 'SETV','VOLT 5';*EMC 1;SETV")
        assert await second.execute("*EMC?;*GMC? 'SETV'") == "1;#16VOLT 5"
        assert await second.execute("SYST:ERR:CODE:ALL?") == "-203"
        assert voltages == []

    asyncio.run(main())
