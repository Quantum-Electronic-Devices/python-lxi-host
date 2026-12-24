from collections.abc import Callable

import pytest
from loops import run_shared

from lxi_host.scpi import Identity, Instrument, Operation, Questionable, Session


@pytest.fixture
def instrument() -> Instrument:
    return Instrument(Identity("Maker", "Model 1", "42", "1.0"))


def client(instrument: Instrument) -> Callable[[str], str | None]:
    """Return a function that sends messages of one client."""
    session = Session(instrument)
    session.status.clear()
    return lambda message: run_shared(session.execute(message))


def test_detail_sets_the_bit_in_the_register_above(instrument: Instrument) -> None:
    voltage = instrument.add_status_register(Questionable.VOLTAGE)
    first, second = client(instrument), client(instrument)
    first("STAT:QUES:ENAB 1")
    voltage.set(4)
    assert first("*STB?;:STAT:QUES:COND?;:STAT:QUES:VOLT:COND?") == "8;1;4"
    # The bit stays until the client has read what it stands for
    assert first("STAT:QUES?;:STAT:QUES:COND?;:STAT:QUES:VOLT?;:STAT:QUES:COND?") == "1;1;4;0"
    assert second("STAT:QUES:COND?;VOLT?") == "1;4"
    voltage.set(4, False)
    voltage.set(4)
    assert first("STAT:QUES?;QUES:VOLT:COND?") == "1;4"


def test_bit_of_the_program_and_detail_together(instrument: Instrument) -> None:
    power = instrument.add_status_register(Questionable.POWER)
    ask = client(instrument)
    instrument.questionable.set(Questionable.POWER)
    power.set(1)
    assert ask("STAT:QUES:POW?;:STAT:QUES:COND?") == "1;8"
    instrument.questionable.set(Questionable.POWER, False)
    assert ask("STAT:QUES:COND?") == "0"


def test_masks_of_a_detail(instrument: Instrument) -> None:
    current = instrument.add_status_register(Questionable.CURRENT)
    ask = client(instrument)
    assert ask("STAT:QUES:CURR:ENAB?;PTR?;NTR?") == "32767;32767;0"
    ask("STAT:QUES:CURR:ENAB 2")
    current.value = 1
    assert ask("STAT:QUES:COND?") == "0"
    ask("STAT:QUES:CURR:ENAB 1")
    assert ask("STAT:QUES:COND?") == "2"
    ask("STAT:QUES:CURR:ENAB 2;:STAT:PRES")
    assert ask("STAT:QUES:COND?;CURR:ENAB?") == "2;32767"


def test_clearing_leaves_no_events(instrument: Instrument) -> None:
    instrument.add_status_register(Questionable.PHASE).set(1)
    ask = client(instrument)
    ask("STAT:QUES:NTR 64")
    instrument.registers[0].conditions.value = 2
    ask("*CLS")
    assert ask("STAT:QUES:EVEN?;COND?;PHAS?") == "0;0;0"


def test_details_can_request_service(instrument: Instrument) -> None:
    frequency = instrument.add_status_register(Questionable.FREQUENCY)
    session = Session(instrument)
    requests = []
    session.status.on_service_request = lambda: requests.append(1)
    run_shared(session.execute("*SRE 8;:STAT:QUES:ENAB 32"))
    frequency.set(1)
    assert requests == [1]


def test_free_bits(instrument: Instrument) -> None:
    instrument.add_status_register(Operation(1 << 8)).set(1)
    unlocked = instrument.add_status_register(Questionable(1 << 9))
    ask = client(instrument)
    unlocked.set(16)
    assert ask("STAT:QUES:BIT9?;:STAT:QUES?;:STAT:OPER:BIT8:COND?") == "16;512;1"


def test_logical_instruments(instrument: Instrument) -> None:
    first = instrument.add_status_register(Questionable.INSTRUMENT_SUMMARY, 1)
    third = instrument.add_status_register(Questionable.INSTRUMENT_SUMMARY, 3)
    other = instrument.add_status_register(Operation.INSTRUMENT_SUMMARY, 1)
    ask = client(instrument)
    third.set(Questionable.VOLTAGE | Questionable.POWER)
    assert ask("STAT:QUES?;QUES:INST?;INST:ISUM3?;ISUM1?;:STAT:OPER?") == "8192;8;9;0;0"
    first.set(1)
    assert ask("STAT:QUES:INST:COND?;ISUM?") == "2;1"
    other.set(1)
    assert ask("STAT:OPER:INST:ISUM1?;:STAT:OPER?") == "1;8192"
    ask("STAT:QUES:INST:ISUM2?")
    assert ask("SYST:ERR:CODE?") == "-114"


@pytest.mark.parametrize(
    ("bit", "number"),
    [
        (Operation.SWEEPING, None),
        (Questionable.COMMAND_WARNING, None),
        (Questionable(1 << 9 | 1 << 10), None),
        (Questionable.VOLTAGE, 1),
        (Questionable.INSTRUMENT_SUMMARY, None),
        (Questionable.INSTRUMENT_SUMMARY, 0),
        (Questionable.INSTRUMENT_SUMMARY, 15),
    ],
)
def test_registers_that_scpi_does_not_have(
    instrument: Instrument, bit: Operation | Questionable, number: int | None
) -> None:
    with pytest.raises(ValueError):
        instrument.add_status_register(bit, number)


@pytest.mark.parametrize(("bit", "number"), [(Questionable.TIME, None), (1 << 13, 2)])
def test_register_only_once(
    instrument: Instrument, bit: Questionable | int, number: int | None
) -> None:
    bit = Questionable(bit)
    instrument.add_status_register(bit, number)
    with pytest.raises(ValueError):
        instrument.add_status_register(bit, number)
