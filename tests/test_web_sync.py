import re
from copy import replace
from urllib.parse import urlencode

import pytest
from test_web import device, request
from test_web_network import Network, check_password, login

from lxi_host.ptp import ClockState, ClockStatus
from lxi_host.web import SyncSettings, WebApp

SETTINGS = SyncSettings(
    lxi_domain=3, wired_or_bias=[False] * 7 + [True], clock_domain=5, is_clock_ipv6=True
)
FORM = {"lxi_domain": "3", "bias_7": "on", "clock_domain": "5", "clock_ipv6": "on"}
STATUS = ClockStatus(
    time=1_700_000_000_000_000_042,
    state=ClockState.SLAVE,
    grandmaster="00-11-22-<33>",
    parent="192.0.2.7",
    traceability="GPS",
    domain=5,
)


async def read_clock():
    return STATUS


def app(sync, **kwargs):
    return WebApp(device, sync=sync, check_password=check_password, **kwargs)


def send(sync, form):
    messages = [{"type": "http.request", "body": urlencode(form).encode()}]
    return request(app(sync), "/sync", "POST", headers=[login()], messages=messages)


def show(sync, **kwargs):
    status, _, body = request(app(sync, **kwargs), "/sync", headers=[login()])
    assert status == 200
    return body.decode()


def test_settings_on_the_page():
    text = show(Network(SETTINGS))
    assert 'name="lxi_domain" value="3"' in text
    assert 'name="clock_domain" value="5"' in text
    assert re.findall(r'name="(\w+)" value="on" checked', text) == ["clock_ipv6", "bias_7"]
    assert text.count('type="checkbox"') == 9


def test_settings_that_the_device_does_not_have():
    text = show(Network(SyncSettings()))
    assert "<input" not in text
    assert "1588" not in text
    sync = Network(SyncSettings())
    assert send(sync, FORM)[0] == 303
    assert sync.applied == [SyncSettings()]


@pytest.mark.parametrize(
    ("variance", "text"), [(None, "Unavailable"), (2.5, "2.5 ns²"), (0, "0 ns²")]
)
def test_clock(variance, text):
    async def read_clock():
        return replace(STATUS, variance=variance)

    page = show(Network(SETTINGS), read_clock=read_clock)
    values = re.findall(r'<th scope="row">([^<]+)</th><td>([^<]*)</td>', page)
    local_time = values.pop(4)
    assert re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d[+-]\d\d:\d\d", local_time[1])
    assert values == [
        ("Current grandmaster clock", "00-11-22-&lt;33&gt;"),
        ("Parent clock", "192.0.2.7"),
        ("State", "Slave"),
        ("Current PTP time", "1700000000.000000042"),
        ("Current grandmaster traceability to UTC", "GPS"),
        ("Current observed variance of parent clock", text),
        ("Current source of time", "IEEE 1588 PTP"),
        ("IEEE 1588 Domain", "5"),
        ("IEEE 1588 Version", "2"),
    ]


def test_welcome_page():
    text = request(app(Network(SETTINGS), read_clock=read_clock), "/lxi")[2].decode()
    assert 'href="/sync"' in text
    assert "1700000000.000000042" in text
    text = request(WebApp(device), "/lxi")[2].decode()
    assert "/sync" not in text
    assert "PTP" not in text


def test_new_settings():
    sync = Network(SETTINGS)
    status, headers, _ = send(sync, {"lxi_domain": " 255 ", "clock_domain": "127", "bias_0": "on"})
    assert (status, headers["location"]) == (303, "/sync?saved")
    assert sync.applied == [
        SyncSettings(
            lxi_domain=255,
            wired_or_bias=[True] + [False] * 7,
            clock_domain=127,
            is_clock_ipv6=False,
        )
    ]


@pytest.mark.parametrize(
    ("changes", "text"),
    [
        ({"lxi_domain": "256"}, "LXI domain"),
        ({"lxi_domain": ""}, "LXI domain"),
        ({"lxi_domain": "-1"}, "LXI domain"),
        ({"clock_domain": "128"}, "IEEE 1588 domain"),
        ({"clock_domain": "x"}, "IEEE 1588 domain"),
    ],
)
def test_values_that_are_not_valid(changes, text):
    sync = Network(SETTINGS)
    status, _, body = send(sync, FORM | changes)
    assert status == 400
    assert f"The {text} must be a number" in body.decode()
    assert sync.applied == []


def test_password():
    assert request(app(Network(SETTINGS)), "/sync")[0] == 401
    assert request(WebApp(device), "/sync", headers=[login()])[0] == 404


def test_app_that_is_not_complete():
    with pytest.raises(ValueError, match="need a password check"):
        WebApp(device, sync=Network(SETTINGS))
    with pytest.raises(ValueError, match="requires the synchronization settings"):
        WebApp(device, read_clock=read_clock)
    with pytest.raises(ValueError, match="8 channels"):
        SyncSettings(wired_or_bias=[True])
