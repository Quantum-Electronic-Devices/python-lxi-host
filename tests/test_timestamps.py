import pytest
from loops import run_shared

from lxi_host.scpi import Context, Identity, Instrument, Session
from lxi_host.timestamps import TimeSeries, Timestamped, measure

NOW = 1_700_000_000_000_000_042


type Answer = TimeSeries[float] | Timestamped[float] | Timestamped[tuple[int, bool]]


def test_time_is_when_the_measurement_starts() -> None:
    times = [NOW]

    async def read_voltage() -> float:
        times[0] += 1
        return 1.5

    assert run_shared(measure(read_voltage, lambda: times[0])) == Timestamped(1.5, NOW)
    assert run_shared(measure(read_voltage, None)) == Timestamped(1.5, 0)


@pytest.mark.parametrize(("time", "times"), [(NOW, [NOW, NOW + 5, NOW + 10]), (0, [0, 0, 0])])
def test_times_of_a_series(time: int, times: list[int]) -> None:
    series = TimeSeries([7, 8, 9], interval=5, time=time)
    assert list(series) == [Timestamped(v, t) for v, t in zip([7, 8, 9], times, strict=True)]


@pytest.mark.parametrize(
    ("answer", "text"),
    [
        (Timestamped(1.5, NOW), "1.5,1700000000.000000042"),
        (Timestamped((1, True)), "1,1,0.000000000"),
        (TimeSeries([1.5, 2.5], 1000, NOW), "1700000000.000000042,0.000001000,1.5,2.5"),
    ],
)
def test_answers_of_scpi_commands(answer: Answer, text: str) -> None:
    instrument = Instrument(Identity("Maker", "Model 1", serial_number="42", firmware="1.0"))

    @instrument.command("MEASure:VOLTage?")
    async def measure_voltage(context: Context) -> Answer:
        return answer

    assert run_shared(Session(instrument).execute("MEAS:VOLT?")) == text
