from collections.abc import Callable

import pytest
from loops import run_shared

from lxi_host.scpi import (
    Context,
    Identity,
    Instrument,
    Number,
    Operation,
    Questionable,
    ScpiError,
    Session,
)

type Ask = Callable[[str], str | None]


@pytest.fixture
def instrument() -> Instrument:
    instrument = Instrument(Identity("Maker", "Model 1", "42", "1.0"))

    @instrument.command("FAIL", Number())
    async def fail(context: Context, number: float) -> None:
        raise ScpiError(int(number), text="Failed")

    return instrument


@pytest.fixture
def ask(instrument: Instrument) -> Ask:
    """Send messages of one client that has already read the power-on event."""
    session = Session(instrument)
    session.status.clear()
    return lambda message: run_shared(session.execute(message))


def test_new_client_sees_that_the_instrument_was_switched_on(instrument: Instrument) -> None:
    first, second = Session(instrument), Session(instrument)
    assert run_shared(first.execute("*ESR?;*ESR?")) == "128;0"
    assert run_shared(second.execute("*ESR?;*STB?;*ESE?;*SRE?")) == "128;0;0;0"


@pytest.mark.parametrize(
    ("number", "event"),
    [(-100, 32), (-199, 32), (-200, 16), (-299, 16), (-300, 8), (-350, 8), (-400, 4), (-499, 4)]
    + [(1, 8), (99, 8), (100, 8), (32767, 8)],
)
def test_error_sets_the_event_of_its_kind(ask: Ask, number: int, event: int) -> None:
    ask(f"FAIL {number}")
    assert ask("*ESR?;*ESR?") == f"{event};0"
    # Reading the events does not remove the error
    assert ask("SYST:ERR?") == f'{number},"Failed"'


def test_wrong_command_and_unexpected_exception(instrument: Instrument, ask: Ask) -> None:
    @instrument.command("BUG")
    async def bug(context: Context) -> None:
        raise RuntimeError

    ask("BUG;WRONG")
    assert ask("*ESR?") == "40"


def test_overflow_does_not_hide_the_kind_of_error(ask: Ask) -> None:
    for _ in range(20):
        ask("WRONG")
    ask("*ESR?")
    ask("FAIL -222")
    assert ask("*ESR?") == str(16 + 8)


def test_status_byte(ask: Ask) -> None:
    assert ask("*STB?") == "0"
    ask("WRONG")
    assert ask("*STB?") == "4"
    ask("*ESE 32")
    assert ask("*STB?") == "36"
    ask("*SRE 16")
    assert ask("*STB?") == "36"
    ask("*SRE 32")
    assert ask("*STB?;*STB?") == "100;100"
    assert ask("SYST:ERR?;*STB?;*ESR?;*STB?") == '-113,"Undefined header;:WRONG";96;32;0'


def test_clear_keeps_what_the_client_wants_to_see(ask: Ask) -> None:
    ask("*ESE 1;*SRE 32;*OPC;WRONG")
    assert ask("*STB?") == "100"
    ask("*CLS")
    assert ask("*STB?;*ESR?;*ESE?;*SRE?;:SYST:ERR?") == '0;0;1;32;0,"No error"'


@pytest.mark.parametrize("command", ["*ESE", "*SRE"])
@pytest.mark.parametrize(
    ("text", "value"), [("0", 0), ("-0.4", 0), ("1.5", 2), ("1.8E1", 18), ("191.4", 191)]
)
def test_enable_registers_round(ask: Ask, command: str, text: str, value: int) -> None:
    assert ask(f"{command} {text};{command}?;*ESR?") == f"{value};0"


@pytest.mark.parametrize("command", ["*ESE", "*SRE"])
@pytest.mark.parametrize(
    ("text", "event"), [("-1", 16), ("255.5", 16), ("256", 16), ("1E30", 16), ("ON", 32), ("", 32)]
)
def test_wrong_register_value_changes_nothing(
    ask: Ask, command: str, text: str, event: int
) -> None:
    ask(f"{command} 7")
    ask(f"{command} {text}")
    assert ask(f"{command}?;*ESR?") == f"7;{event}"


def test_highest_register_values(ask: Ask) -> None:
    # Bit 6 of the service request enable register does not exist
    assert ask("*ESE 255;*SRE 255;*ESE?;*SRE?") == "255;191"


def test_operation_complete(ask: Ask) -> None:
    assert ask("*OPC?") == "1"
    assert ask("*ESR?") == "0"
    assert ask("*WAI;*OPC;*ESR?") == "1"


@pytest.mark.parametrize(
    ("name", "summary", "bit"),
    [("OPER", 128, Operation.MEASURING), ("QUES", 8, Questionable.TEMPERATURE)],
)
def test_condition_and_its_event(
    instrument: Instrument, ask: Ask, name: str, summary: int, bit: Operation | Questionable
) -> None:
    conditions = instrument.operation if name == "OPER" else instrument.questionable
    assert ask(f"STAT:{name}:COND?;EVEN?;ENAB?;PTR?;NTR?") == "0;0;0;32767;0"
    ask(f"STAT:{name}:ENAB 16")
    conditions.set(bit)
    assert ask(f"*STB?;:STAT:{name}:COND?") == f"{summary};16"
    conditions.set(bit, False)
    # The event stays until the client reads it
    assert ask(f"*STB?;:STAT:{name}:COND?") == f"{summary};0"
    assert ask(f"STAT:{name}?;:STAT:{name}?;*STB?") == "16;0;0"


def test_transition_filters(instrument: Instrument, ask: Ask) -> None:
    ask("STAT:OPER:PTR 1;NTR 2")
    instrument.operation.value = 0b111
    assert ask("STAT:OPER?") == "1"
    instrument.operation.value = 0b111
    assert ask("STAT:OPER?") == "0"
    instrument.operation.value = 0
    assert ask("STAT:OPER?") == "2"


def test_preset_keeps_events_and_clear_keeps_masks(instrument: Instrument, ask: Ask) -> None:
    ask("STAT:QUES:ENAB 1;PTR 3;NTR 1")
    instrument.questionable.set(Questionable.CURRENT)
    ask("STAT:PRES")
    assert ask("STAT:QUES:ENAB?;PTR?;NTR?;EVEN?") == "0;32767;0;2"
    ask("STAT:QUES:ENAB 1")
    instrument.questionable.set(Questionable.VOLTAGE)
    ask("*CLS")
    assert ask("STAT:QUES:EVEN?;ENAB?;COND?") == "0;1;3"


def test_each_client_has_its_own_events(instrument: Instrument) -> None:
    first, second = Session(instrument), Session(instrument)
    instrument.operation.set(Operation.SETTLING)
    late = Session(instrument)
    for session, answer in (first, "2;2"), (second, "2;2"), (late, "0;2"):
        assert run_shared(session.execute("STAT:OPER:EVEN?;COND?")) == answer


@pytest.mark.parametrize(
    ("text", "value"),
    [("65535", 32767), ("#HfF", 255), ("#q17", 15), ("#B101", 5), ("65536", 1), ("#B2", 1)],
)
def test_masks_have_15_bits(ask: Ask, text: str, value: int) -> None:
    ask("STAT:OPER:ENAB 1")
    ask(f"STAT:OPER:ENAB {text}")
    assert ask("STAT:OPER:ENAB?") == str(value)


def test_conditions_have_15_bits(instrument: Instrument) -> None:
    for value in -1, 32768:
        with pytest.raises(ValueError):
            instrument.operation.value = value


@pytest.fixture
def requests(instrument: Instrument) -> tuple[Session, list[int]]:
    """A client and the status bytes at the time of its service requests."""
    session = Session(instrument)
    session.status.clear()
    status_bytes: list[int] = []
    session.status.on_service_request = lambda: status_bytes.append(session.status.byte)
    return session, status_bytes


def test_service_is_requested_for_each_new_reason(requests: tuple[Session, list[int]]) -> None:
    session, status_bytes = requests
    run_shared(session.execute("*SRE 36;*ESE 1"))
    assert status_bytes == []
    run_shared(session.execute("*OPC"))
    assert status_bytes == [32 + 64]
    # The client has not looked yet
    run_shared(session.execute("FAIL -200"))
    assert status_bytes == [32 + 64]
    assert session.status.poll(False) == 4 + 32 + 64
    assert session.status.poll(False) == 4 + 32
    # Neither the poll nor another error is a new reason, but the master summary stays
    run_shared(session.execute("FAIL -200"))
    assert status_bytes == [32 + 64]
    assert run_shared(session.execute("*STB?")) == str(4 + 32 + 64)
    # A reason that comes back is a new one
    run_shared(session.execute("*ESR?;*OPC"))
    assert status_bytes == [32 + 64, 4 + 32 + 64]


def test_service_request_ends_with_its_reason(requests: tuple[Session, list[int]]) -> None:
    session, status_bytes = requests
    run_shared(session.execute("*OPC;*ESE 1"))
    assert status_bytes == []
    run_shared(session.execute("*SRE 32"))
    assert status_bytes == [32 + 64]
    run_shared(session.execute("*CLS"))
    assert session.status.poll(False) == 0


def test_an_error_requests_service_at_once(requests: tuple[Session, list[int]]) -> None:
    session, status_bytes = requests
    run_shared(session.execute("*SRE 4;WRONG"))
    assert status_bytes == [4 + 64]


@pytest.mark.parametrize(
    ("name", "answer"),
    [
        ("HEX", "#H20;#H7FFF;#H0"),
        ("BIN", f"#B100000;#B{'1' * 15};#B0"),
        ("OCT", "#Q40;#Q77777;#Q0"),
    ],
)
def test_format_of_the_registers(ask: Ask, name: str, answer: str) -> None:
    assert ask(f"FORM:SREG {name};SREG?;*ESE 32;*ESE?;:STAT:OPER:PTR?;COND?") == f"{name};{answer}"


def test_reset_restores_the_format_of_the_registers(instrument: Instrument, ask: Ask) -> None:
    @instrument.command("*RST")
    async def reset(context: Context) -> None:
        pass

    ask("FORM:SREG HEX")
    # Only for the client itself
    assert run_shared(Session(instrument).execute("*ESR?")) == "128"
    assert ask("*ESR?") == "#H0"
    assert ask("*RST;*ESR?;:FORM:SREG?") == "0;ASC"


def test_errors_in_the_condition_registers(ask: Ask) -> None:
    ask("STAT:QUES:ENAB 512;MAP 9,678;MAP 10,-113;:STAT:OPER:MAP 8,678")
    ask("FAIL 678")
    assert ask("*STB?;:STAT:QUES?;:STAT:OPER?;:STAT:QUES:COND?") == "12;512;256;0"
    ask("WRONG")
    assert ask("STAT:QUES?") == "1024"
    # The last one counts
    ask("STAT:QUES:MAP 11,678;:FAIL 678")
    assert ask("STAT:QUES?") == "2048"
    ask("STAT:QUES:PTR 0;:FAIL 678")
    assert ask("STAT:QUES?") == "0"


def test_only_existing_bits_and_errors_can_be_mapped(ask: Ask) -> None:
    ask("*CLS;:STAT:QUES:MAP 15,1;MAP 1,32768")
    assert ask("SYST:ERR:CODE:ALL?") == "-222,-222"
