import pytest
from loops import run_shared

from lxi_host.scpi import Context, Identity, Instrument, Number, Session


class Bench:
    def __init__(self, can_change: bool = True) -> None:
        self.instrument = Instrument(Identity("Maker", "Model 1", "42", "1.0"))
        self.password = "Secret"
        self.offsets: list[float] = []
        self.instrument.add_password_commands(self.check, self.change if can_change else None)

        @self.instrument.command("OFFSet", Number(), protected=True)
        async def set_offset(context: Context, offset: float) -> None:
            self.offsets.append(offset)

        self.session = Session(self.instrument)

    async def check(self, password: str) -> bool:
        return password == self.password

    async def change(self, password: str) -> None:
        self.password = password

    def ask(self, message: str, session: Session | None = None) -> str | None:
        return run_shared((session or self.session).execute(message))

    def errors(self) -> str | None:
        return self.ask(":SYST:ERR:CODE:ALL?")


@pytest.fixture
def bench() -> Bench:
    return Bench()


def test_protected_command(bench: Bench) -> None:
    bench.ask("OFFS 1")
    assert bench.errors() == "-203"
    assert bench.ask("SYST:PASS:STAT?") == "0"
    assert bench.ask("SYST:PASS 'Secret';:OFFS 2;:SYST:PASS:CEN:STAT?") == "1"
    bench.ask("SYST:PASS:CDIS 'Secret';:OFFS 3")
    assert bench.errors() == "-203"
    assert bench.offsets == [2]


def test_each_client_needs_the_password(bench: Bench) -> None:
    bench.ask("SYST:PASS 'Secret'")
    bench.ask("OFFS 1", Session(bench.instrument))
    assert bench.offsets == []


def test_wrong_password(bench: Bench) -> None:
    bench.ask("SYST:PASS 'secret';PASS:NEW 'secret','Other'")
    assert bench.errors() == "-221,-221"
    bench.ask("SYST:PASS 'Secret';PASS:CDIS 'secret'")
    assert bench.errors() == "-221"
    assert bench.ask("SYST:PASS:STAT?") == "1"


def test_new_password(bench: Bench) -> None:
    bench.ask("SYST:PASS:NEW 'Secret','Other'")
    assert bench.ask("SYST:PASS 'Other';PASS:STAT?") == "1"


def test_password_that_can_not_be_changed() -> None:
    bench = Bench(can_change=False)
    bench.ask("SYST:PASS:NEW 'Secret','Other'")
    assert bench.errors() == "-113"
    assert bench.password == "Secret"


def test_password_during_a_lock(bench: Bench) -> None:
    bench.instrument.add_lock_commands()
    bench.ask("SYST:LOCK:REQ?")
    other = Session(bench.instrument)
    assert bench.ask("SYST:PASS 'Secret';PASS:STAT?", other) == "1"
    bench.ask("OFFS 1", other)
    assert bench.offsets == []


def test_saved_settings(bench: Bench) -> None:
    """Without the password, a client can't change or read the setting with a memory either."""

    @bench.instrument.command("OFFSet?", protected=True)
    async def get_offset(context: Context) -> int:
        return 5

    bench.instrument.add_memory_commands(["OFFSet"])
    bench.ask("SYST:PASS 'Secret';*SAV 1;:SYST:PASS:CDIS 'Secret';*RCL 1")
    assert bench.errors() == "-203"
    assert bench.ask("*LRN?") is None
    assert bench.errors() == "-203"
    assert bench.offsets == []
    bench.ask("SYST:PASS 'Secret';*RCL 1")
    assert bench.offsets == [5]
