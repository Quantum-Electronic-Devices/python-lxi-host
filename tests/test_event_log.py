import itertools

import pytest

from lxi_host.event_log import EventLog


def fill(log: EventLog, *texts: str) -> None:
    for text in texts:
        log.add(text)


def texts(entries: list[str]) -> list[str]:
    return [entry.removeprefix("0.000000000 ") for entry in entries]


def test_entries_are_read_once() -> None:
    log = EventLog()
    fill(log, "a", "b", "c")
    assert texts(log.read(2)) == ["a", "b"]
    assert texts(log.read()) == ["c"]
    assert log.read() == []


def test_times() -> None:
    log = EventLog(itertools.count(1_700_000_000_000_000_001).__next__)
    fill(log, "a", "b\nc")
    assert log.read() == ["1700000000.000000001 a", "1700000000.000000002 b c"]


def test_log_that_is_turned_off() -> None:
    log = EventLog()
    log.is_enabled = False
    log.add("a")
    assert log.read() == []


def test_overwriting() -> None:
    log = EventLog(size=2)
    fill(log, "a", "b", "c", "d")
    assert texts(log.read(1)) == ["The log was full, 2 missed"]
    assert texts(log.read()) == ["c", "d"]


def test_not_overwriting() -> None:
    log = EventLog(size=2, is_overwriting=False)
    fill(log, "a", "b", "c", "d")
    assert texts(log.read(2)) == ["a", "b"]
    assert texts(log.read()) == ["The log was full, 2 missed"]


def test_place_of_the_missed_entries() -> None:
    log = EventLog(size=3, is_overwriting=False)
    fill(log, "a", "b", "c", "missed")
    assert texts(log.read(2)) == ["a", "b"]
    fill(log, "d", "missed")
    assert texts(log.read()) == [
        "c",
        "The log was full, 1 missed",
        "d",
        "The log was full, 1 missed",
    ]


def test_no_room_after_the_notice() -> None:
    log = EventLog(size=1, is_overwriting=False)
    fill(log, "a", "missed")
    assert texts(log.read(1)) == ["a"]
    log.add("missed")
    assert texts(log.read()) == ["The log was full, 1 missed", "The log was full, 1 missed"]


def test_clear() -> None:
    log = EventLog(size=1)
    fill(log, "a", "b")
    log.clear()
    assert log.read() == []


def test_values_that_make_no_sense() -> None:
    with pytest.raises(ValueError, match="room"):
        EventLog(size=0)
    with pytest.raises(ValueError, match="At least one"):
        EventLog().read(0)
