import asyncio

import pytest

from lxi_host.scpi import Identity, Instrument, Number, ScpiError, Session


@pytest.fixture
def instrument():
    instrument = Instrument(Identity("Maker", "Model 1", "42", "1.0"))

    @instrument.command("FAIL", Number())
    async def fail(context, number):
        raise ScpiError(int(number), text="Failed")

    return instrument


@pytest.fixture
def ask(instrument):
    """Send messages of one client that has already read the power-on event."""
    session = Session(instrument)
    session.status.clear()
    return lambda message: asyncio.run(session.execute(message))


def test_new_client_sees_that_the_instrument_was_switched_on(instrument):
    first, second = Session(instrument), Session(instrument)
    assert asyncio.run(first.execute("*ESR?;*ESR?")) == "128;0"
    assert asyncio.run(second.execute("*ESR?;*STB?;*ESE?;*SRE?")) == "128;0;0;0"


@pytest.mark.parametrize(
    ("number", "event"),
    [(-100, 32), (-199, 32), (-200, 16), (-299, 16), (-300, 8), (-350, 8), (-400, 4), (-499, 4)]
    + [(1, 8), (99, 8), (100, 8), (32767, 8)],
)
def test_error_sets_the_event_of_its_kind(ask, number, event):
    ask(f"FAIL {number}")
    assert ask("*ESR?;*ESR?") == f"{event};0"
    # Reading the events does not remove the error
    assert ask("SYST:ERR?") == f'{number},"Failed"'


def test_wrong_command_and_unexpected_exception(instrument, ask):
    @instrument.command("BUG")
    async def bug(context):
        raise RuntimeError

    ask("BUG;WRONG")
    assert ask("*ESR?") == "40"


def test_overflow_does_not_hide_the_kind_of_error(ask):
    for _ in range(20):
        ask("WRONG")
    ask("*ESR?")
    ask("FAIL -222")
    assert ask("*ESR?") == str(16 + 8)


def test_status_byte(ask):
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


def test_clear_keeps_what_the_client_wants_to_see(ask):
    ask("*ESE 1;*SRE 32;*OPC;WRONG")
    assert ask("*STB?") == "100"
    ask("*CLS")
    assert ask("*STB?;*ESR?;*ESE?;*SRE?;:SYST:ERR?") == '0;0;1;32;0,"No error"'


@pytest.mark.parametrize("command", ["*ESE", "*SRE"])
@pytest.mark.parametrize(
    ("text", "value"), [("0", 0), ("-0.4", 0), ("1.5", 2), ("1.8E1", 18), ("191.4", 191)]
)
def test_enable_registers_round(ask, command, text, value):
    assert ask(f"{command} {text};{command}?;*ESR?") == f"{value};0"


@pytest.mark.parametrize("command", ["*ESE", "*SRE"])
@pytest.mark.parametrize(
    ("text", "event"), [("-1", 16), ("255.5", 16), ("256", 16), ("1E30", 16), ("ON", 32), ("", 32)]
)
def test_wrong_register_value_changes_nothing(ask, command, text, event):
    ask(f"{command} 7")
    ask(f"{command} {text}")
    assert ask(f"{command}?;*ESR?") == f"7;{event}"


def test_highest_register_values(ask):
    # Bit 6 of the service request enable register does not exist
    assert ask("*ESE 255;*SRE 255;*ESE?;*SRE?") == "255;191"


def test_operation_complete(ask):
    assert ask("*OPC?") == "1"
    assert ask("*ESR?") == "0"
    assert ask("*WAI;*OPC;*ESR?") == "1"
