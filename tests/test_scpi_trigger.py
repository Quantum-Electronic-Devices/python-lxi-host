import asyncio
from collections.abc import Coroutine

import pytest

from lxi_host.scpi import Context, Identity, Instrument, Operation, ScpiError, Session, TriggerModel

TIMEOUT = 10


class Bench:
    def __init__(self) -> None:
        self.instrument = Instrument(Identity("Maker", "Model 1", "42", "1.0"))
        self.model = TriggerModel(self.instrument, self.measure, ["EXTernal"])
        self.session = Session(self.instrument)
        self.count = 0
        self.error: Exception | None = None
        self.release = asyncio.Event()
        self.release.set()

        @self.instrument.command("*RST")
        async def reset(context: Context) -> None:
            self.count = 0

    async def measure(self) -> None:
        self.count += 1
        await self.release.wait()
        if self.error:
            raise self.error

    async def run(self, message: str) -> str | None:
        return await self.session.execute(message)

    async def errors(self) -> str | None:
        return await self.run(":SYST:ERR:CODE:ALL?")

    @property
    def conditions(self) -> int:
        return self.instrument.operation.value


@pytest.fixture
def bench() -> Bench:
    return Bench()


def run(scenario: Coroutine[object, object, None]) -> None:
    async def main() -> None:
        async with asyncio.timeout(TIMEOUT):
            await scenario

    asyncio.run(main())


def test_settings(bench: Bench) -> None:
    async def scenario() -> None:
        for node in "TRIG", "ARM:SEQ":
            query = f"{node}:SOUR?;COUN?;DEL?;TIM?"
            assert await bench.run(query) == "IMM;1;0.0;1.0"
            await bench.run(f"{node}:SOUR EXT;COUN 3;DEL 20 MS;TIM 5")
            assert await bench.run(query) == "EXT;3;0.02;5.0"
        await bench.run("INIT:CONT ON")
        assert await bench.run("*RST;:INIT:CONT?") == "0"
        assert await bench.run("TRIG:SOUR?;:ARM:COUN?") == "IMM;1"
        await bench.run("TRIG:DEL -1;COUN 0;TIM 0")
        assert await bench.errors() == "-222,-222,-222"

    run(scenario())


def test_counts(bench: Bench) -> None:
    async def scenario() -> None:
        await bench.run("INIT;*WAI")
        assert bench.count == 1
        await bench.run("ARM:COUN 2;:TRIG:COUN 3;:INIT;*WAI")
        assert bench.count == 7
        assert await bench.errors() == "0"

    run(scenario())


def test_bus(bench: Bench) -> None:
    async def scenario() -> None:
        await bench.run("*TRG")
        assert await bench.errors() == "-211"
        await bench.run("ARM:SOUR BUS;:TRIG:SOUR BUS;:INIT")
        assert bench.conditions == Operation.WAITING_FOR_ARM
        assert not bench.model.notify("EXTernal")
        await bench.run("*TRG")
        await asyncio.sleep(0.01)
        assert bench.conditions == Operation.WAITING_FOR_TRIGGER
        # The second one comes too early
        await bench.run("*TRG;*TRG;*WAI")
        assert await bench.errors() == "-211"
        assert (bench.count, bench.conditions) == (1, 0)

    run(scenario())


def test_source_of_the_program(bench: Bench) -> None:
    async def scenario() -> None:
        await bench.run("TRIG:SOUR EXT;:INIT")
        await bench.run("*TRG")
        assert await bench.errors() == "-211"
        assert bench.model.notify("EXTernal")
        await bench.run("*WAI")
        assert bench.count == 1

    run(scenario())


def test_immediate(bench: Bench) -> None:
    async def scenario() -> None:
        await bench.run("TRIG:SOUR HOLD;DEL 1000;:INIT;:TRIG;*WAI")
        assert bench.count == 1
        # It also ends the delay after an event
        await bench.run("TRIG:SOUR BUS;:INIT;*TRG")
        await asyncio.sleep(0.01)
        assert not bench.model.notify("BUS")
        await bench.run("TRIG:IMM;*WAI;:TRIG:IMM")
        assert bench.count == 2
        assert await bench.errors() == "-211"

    run(scenario())


def test_timer_and_delay(bench: Bench) -> None:
    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        start = loop.time()
        await bench.run("TRIG:SOUR TIM;TIM 50 MS;COUN 3;:INIT;*WAI")
        assert bench.count == 3
        assert 0.09 < loop.time() - start < 1
        start = loop.time()
        await bench.run("*RST;:TRIG:DEL 50 MS;:INIT;*WAI")
        assert 0.04 < loop.time() - start < 1

    run(scenario())


def test_abort(bench: Bench) -> None:
    async def scenario() -> None:
        bench.release.clear()
        await bench.run("ABOR;:INIT;:INIT")
        assert await bench.errors() == "-213"
        # The function is cancelled, and nothing is pending any more
        assert await bench.run("ABOR;*OPC?") == "1"
        await bench.run("INIT")
        assert bench.count == 2
        await bench.run("*RST;*WAI")
        assert await bench.errors() == "0"

    run(scenario())


def test_continuous(bench: Bench) -> None:
    async def scenario() -> None:
        await bench.run("TRIG:SOUR BUS;:INIT:CONT ON;CONT ON;:INIT")
        assert await bench.errors() == "-213"
        for count in 1, 2:
            # It never becomes idle, so there is nothing to wait for
            assert await bench.run("*TRG;*OPC?") == "1"
            await asyncio.sleep(0.01)
            assert bench.count == count
        await bench.run("ABOR")
        assert bench.conditions == Operation.WAITING_FOR_TRIGGER
        await bench.run("INIT:CONT OFF;*TRG")
        await asyncio.sleep(0.01)
        assert (bench.count, bench.conditions) == (3, 0)

    run(scenario())


@pytest.mark.parametrize("error, number", [(ScpiError(-240), -240), (OSError(), -300)])
@pytest.mark.parametrize("start", ["INIT", "INIT:CONT ON"])
def test_error_in_the_function(
    bench: Bench, start: str, error: OSError | ScpiError, number: int
) -> None:
    async def scenario() -> None:
        bench.error = error
        await bench.run(start)
        await asyncio.sleep(0.01)
        assert await bench.errors() == str(number)
        assert await bench.run("INIT:CONT?") == "0"
        assert bench.count == 1

    run(scenario())


def test_abort_during_a_lock(bench: Bench) -> None:
    """Every client can stop the instrument, but only the owner of the lock can start it."""

    async def scenario() -> None:
        bench.instrument.add_lock_commands()
        await bench.run("TRIG:SOUR BUS;:SYST:LOCK:REQ?;:INIT")
        other = Session(bench.instrument)
        await other.execute("ABOR;*TRG;:INIT")
        assert await other.execute(":SYST:ERR:CODE:ALL?") == "-203,-203"
        assert await bench.run("*OPC?") == "1"
        assert bench.count == 0

    run(scenario())
