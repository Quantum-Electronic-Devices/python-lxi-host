import asyncio

import pytest

from lxi_host.scpi import Context, Identity, Instrument, Number, ScpiError, Session
from lxi_host.scpi.status import Event


class Bench:
    """An instrument with an operation that ends when the test says so."""

    def __init__(self) -> None:
        self.instrument = Instrument(Identity("Maker", "Model 1", "42", "1.0"))
        self.calls: list[str] = []
        self.release = asyncio.Event()
        self.session = Session(self.instrument)
        self.session.status.events = Event(0)

        @self.instrument.command("SWEep", Number(), background=True)
        async def sweep(context: Context, number: float) -> None:
            self.calls.append(f"start {number:g}")
            await self.release.wait()
            self.calls.append(f"end {number:g}")

        @self.instrument.command("FAIL", Number(), background=True)
        async def fail(context: Context, number: float) -> None:
            await self.release.wait()
            if number:
                raise ScpiError(-240, "no sweep")
            raise OSError

        @self.instrument.command("SHORt", background=True)
        @self.instrument.command("NOTE")
        async def note(context: Context) -> None:
            self.calls.append("note")

        @self.instrument.command("*RST")
        async def reset(context: Context) -> None:
            pass

    async def run(self, message: str) -> str | None:
        return await self.session.execute(message)

    async def finish(self) -> None:
        self.release.set()
        await self.run("*WAI")


@pytest.fixture
def bench() -> Bench:
    return Bench()


def test_other_commands_run_in_the_meantime(bench: Bench) -> None:
    async def main() -> None:
        assert await bench.run("SWE 1;SWE 2;NOTE;*IDN?") == "Maker,Model 1,42,1.0"
        assert bench.calls == ["start 1", "start 2", "note"]
        await bench.finish()

    asyncio.run(main())
    assert bench.calls[3:] == ["end 1", "end 2"]


@pytest.mark.parametrize("wait, answer", [("*OPC?;NOTE", "1"), ("*WAI;NOTE", None)])
def test_waiting(bench: Bench, wait: str, answer: str | None) -> None:
    async def main() -> None:
        task = asyncio.create_task(bench.run(f"SWE 1;{wait}"))
        await asyncio.sleep(0.01)
        # Another client doesn't wait
        assert await Session(bench.instrument).execute("*OPC?") == "1"
        assert bench.calls == ["start 1"]
        bench.release.set()
        assert await task == answer

    asyncio.run(main())
    assert bench.calls == ["start 1", "end 1", "note"]


@pytest.mark.parametrize(
    "commands, at_once, later",
    [
        ("*OPC", "1", "0"),
        ("SWE 1;SWE 2;*OPC", "0", "1"),
        ("SWE 1;*OPC;*CLS", "0", "0"),
        ("SWE 1;*OPC;*RST", "0", "0"),
        ("SWE 1", "0", "0"),
        ("SHORT;*OPC", "1", "0"),
    ],
)
def test_completion_event(bench: Bench, commands: str, at_once: str, later: str) -> None:
    async def main() -> None:
        assert await bench.run(f"{commands};*ESR?") == at_once
        await bench.finish()
        assert await bench.run("*ESR?") == later

    asyncio.run(main())


def test_completion_can_request_service(bench: Bench) -> None:
    requests = []
    bench.session.status.on_service_request = lambda: requests.append(1)

    async def main() -> None:
        await bench.run("*ESE 1;*SRE 32;SWE 1;*OPC")
        assert requests == []
        await bench.finish()
        assert requests == [1]

    asyncio.run(main())


@pytest.mark.parametrize("wait", ["*OPC?", "*WAI", "*OPC"])
def test_device_clear_ends_the_waiting_but_not_the_operation(bench: Bench, wait: str) -> None:
    async def main() -> None:
        task = asyncio.create_task(bench.run(f"SWE 1;{wait};NOTE"))
        await asyncio.sleep(0.01)
        bench.session.device_clear()
        assert await task is None
        await bench.finish()
        assert await bench.run("*ESR?") == "0"

    asyncio.run(main())
    assert bench.calls[0] == "start 1"
    assert bench.calls[-1] == "end 1"


@pytest.mark.parametrize("number, error", [(0, -300), (1, -240)])
def test_errors_in_the_background(bench: Bench, number: int, error: int) -> None:
    async def main() -> None:
        await bench.run(f"FAIL {number}")
        assert len(bench.session.errors) == 0
        await bench.finish()
        assert bench.session.errors.pop().startswith(f"{error},")

    asyncio.run(main())


def test_number_of_operations_is_limited(bench: Bench) -> None:
    async def main() -> None:
        await bench.run("SWE 1;" * 101)
        assert bench.session.errors.pop().startswith("-200,")
        assert len(bench.calls) == 100
        await bench.finish()

    asyncio.run(main())


def test_no_query_in_the_background(bench: Bench) -> None:
    async def query(context: Context) -> int:
        return 1

    with pytest.raises(ValueError, match="background"):
        bench.instrument.command("SWEep?", background=True)(query)
