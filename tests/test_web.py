import re
from html import unescape

import pytest
import xmlschema
from loops import run_shared

from lxi_host.identification import (
    ExtendedFunction,
    Identification,
    NetworkInterface,
    read_schema,
)
from lxi_host.web import WebApp

SCHEMA_PATH = "/lxi/schemas/InstrumentIdentification/2.0"


def device(**options):
    interface = NetworkInterface(
        address_strings=["TCPIP::192.168.1.2::hislip0::INSTR", "TCPIP::192.168.1.2::5025::SOCKET"],
        hostname="device.local",
        ip_addresses=["192.168.1.2"],
        mac_address="00-11-22-33-44-55",
        name="eth0",
    )
    return Identification("Maker", "Model 1", "42", "1.0", [interface], **options)


def request(
    app,
    path,
    method="GET",
    host=b"192.168.1.2",
    scheme="https",
    headers=(),
    messages=(),
    query=b"",
    port=None,
):
    """Send a request to the application. Return the status, the headers and the body."""
    sent = []

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "scheme": scheme,
        "query_string": query,
        "server": None if port is None else ("192.168.1.2", port),
        "headers": [*headers, *([] if host is None else [(b"host", host)])],
    }
    messages = iter(messages)

    async def receive():
        return next(messages)

    run_shared(app(scope, receive, send))
    start, body = sent
    headers = {name.decode(): value.decode() for name, value in start["headers"]}
    return start["status"], headers, body["body"]


def rows(page):
    """The table rows of a page, as a dictionary."""
    return {
        name: [unescape(value) for value in values.split("<br>")]
        for name, values in re.findall(r"<th[^>]*>(.*?)</th><td>(.*?)</td>", page)
    }


@pytest.mark.parametrize("path", ["/lxi", "/lxi/"])
def test_welcome_page_shows_what_lxi_requires(path):
    functions = [ExtendedFunction("LXI HiSLIP", "1.4"), ExtendedFunction("LXI IPv6", "2.1")]
    app = WebApp(lambda: device(user_description="Rack 3", extended_functions=functions))
    status, headers, body = request(app, path)
    page = body.decode()
    assert status == 200
    assert headers["content-type"] == "text/html; charset=utf-8"
    assert int(headers["content-length"]) == len(body)
    assert "<title>LXI – Maker-Model 1-42-Rack 3</title>" in page
    assert rows(page) == {
        "LXI Device Model": ["Model 1"],
        "Manufacturer": ["Maker"],
        "Serial Number": ["42"],
        "Description": ["Rack 3"],
        "LXI Extended Functions": ["LXI HiSLIP 1.4", "LXI IPv6 2.1"],
        "LXI Version": ["1.6"],
        "Firmware Revision": ["1.0"],
        "Hostname": ["device.local."],
        "MAC Address": ["00-11-22-33-44-55"],
        "TCP/IP Address": ["192.168.1.2"],
        "Instrument Address String": [
            "TCPIP::192.168.1.2::hislip0::INSTR",
            "TCPIP::192.168.1.2::5025::SOCKET",
        ],
    }


def test_page_shows_the_current_state():
    descriptions = iter([None, "Rack 4"])
    app = WebApp(lambda: device(user_description=next(descriptions)))
    assert rows(request(app, "/lxi")[2].decode())["Description"] == ["Maker Model 1 - 42"]
    assert rows(request(app, "/lxi")[2].decode())["Description"] == ["Rack 4"]


def test_texts_can_not_add_html():
    text = "<script>alert('\"&')</script>"
    page = request(WebApp(lambda: device(user_description=text)), "/lxi")[2].decode()
    assert "<script" not in page
    assert rows(page)["Description"] == [text]


def test_identification_document():
    app = WebApp(device)
    status, headers, body = request(app, "/lxi/identification", host=b"[fe80::1]:8443")
    assert (status, headers["content-type"]) == (200, "text/xml")
    assert f"https://[fe80::1]:8443{SCHEMA_PATH}".encode() in body
    xmlschema.XMLSchema(read_schema().decode()).validate(body.decode())


@pytest.mark.parametrize("host", [None, b"", b"a b", b'x" y="', b"a/b", b"a:b"])
def test_identification_needs_a_valid_host(host):
    assert request(WebApp(device), "/lxi/identification", host=host)[0] == 400


@pytest.mark.parametrize("path", [SCHEMA_PATH, "/InstrumentIdentification/2.0"])
def test_schema(path):
    status, headers, body = request(WebApp(device), path)
    assert (status, headers["content-type"], body) == (200, "text/xml", read_schema())


def test_other_requests():
    app = WebApp(device)
    status, headers, _ = request(app, "/")
    assert (status, headers["location"]) == (307, "/lxi")
    assert request(app, "/lxi/unknown")[0] == 404
    status, headers, _ = request(app, "/lxi", method="POST")
    assert (status, headers["allow"]) == (405, "GET, HEAD")
    status, headers, body = request(app, "/lxi", method="HEAD")
    assert (status, body) == (200, b"")
    assert int(headers["content-length"]) == len(request(app, "/lxi")[2])


@pytest.mark.parametrize(
    ("path", "method", "host", "status", "title"),
    [
        ("/lxi/identification", "POST", b"device", 405, "Method Not Allowed"),
        ("/lxi/identification", "GET", None, 400, "Bad Request"),
        ("/lxi/unknown", "GET", b"device", 404, "Not Found"),
    ],
)
def test_errors_come_as_problem_details(path, method, host, status, title):
    app = WebApp(device)
    actual, headers, body = request(app, path, method=method, host=host)
    assert (actual, headers["content-type"]) == (status, "application/xml")
    schema = request(app, "/lxi/schemas/LXIProblemDetails/1.0")[2]
    details = xmlschema.XMLSchema(schema.decode()).to_dict(body.decode())
    assert details["Title"] == title
    assert details["Detail"]


def test_logo(tmp_path):
    assert "<img" not in request(WebApp(device), "/lxi")[2].decode()
    logo = tmp_path / "logo.png"
    logo.write_bytes(b"picture")
    page = request(WebApp(device, logo=logo), "/lxi")[2].decode()
    assert '<img src="data:image/png;base64,cGljdHVyZQ==" alt="LXI">' in page
    with pytest.raises(ValueError):
        WebApp(device, logo=tmp_path / "logo.txt")


def test_lifespan():
    received = iter([{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}])
    sent = []

    async def receive():
        return next(received)

    async def send(message):
        sent.append(message["type"])

    run_shared(WebApp(device)({"type": "lifespan"}, receive, send))
    assert sent == ["lifespan.startup.complete", "lifespan.shutdown.complete"]


def test_other_protocols_are_refused():
    with pytest.raises(ValueError, match="websocket"):
        run_shared(WebApp(device)({"type": "websocket"}, None, None))


def send_form(app, *parts, path="/lxi", headers=()):
    messages = [{"type": "http.request", "body": part, "more_body": True} for part in parts]
    del messages[-1]["more_body"]
    return request(app, path, "POST", headers=headers, messages=messages)


@pytest.fixture
def indicator():
    """What the application has done with the indicator."""
    states = []

    async def set_indicator(is_on):
        states.append(is_on)

    return states, WebApp(device, set_indicator=set_indicator)


def test_indicator(indicator):
    states, app = indicator
    for state, value in ("off", b"on"), ("on", b"off"), ("off", b"on"):
        page = request(app, "/lxi")[2].decode()
        assert f"The indicator on the device is {state}." in page
        assert f'name="indicator" value="{value.decode()}"' in page
        status, headers, _ = send_form(app, b"indicator=", value)
        assert (status, headers["location"]) == (303, "/lxi")
    assert states == [True, False, True]


def test_indicator_that_something_else_changes():
    is_on = False

    async def set_indicator(value):
        nonlocal is_on
        is_on = value

    async def get_indicator():
        return is_on

    def read_state():
        page = request(app, "/lxi")[2].decode()
        return re.search(r"The indicator on the device is (\w+)\.", page)[1]

    app = WebApp(device, set_indicator=set_indicator, get_indicator=get_indicator)
    assert read_state() == "off"
    assert send_form(app, b"indicator=on")[0] == 303
    assert read_state() == "on"
    is_on = False
    assert read_state() == "off"


def test_indicator_that_can_only_be_read():
    async def get_indicator():
        """Never called."""

    with pytest.raises(ValueError, match="set the indicator"):
        WebApp(device, get_indicator=get_indicator)


def test_no_indicator():
    app = WebApp(device)
    assert "indicator" not in request(app, "/lxi")[2].decode()
    status, headers, _ = send_form(app, b"indicator=on")
    assert (status, headers["allow"]) == (405, "GET, HEAD")


@pytest.mark.parametrize(
    "body", [b"", b"indicator=maybe", b"indicator=%ff", b"\xff", b"indicator=on&x=" + b"x" * 65536]
)
def test_wrong_forms(indicator, body):
    states, app = indicator
    assert send_form(app, body)[0] == 400
    assert states == []


def test_client_leaves_while_it_sends_a_form(indicator):
    states, app = indicator
    messages = [
        {"type": "http.request", "body": b"indicator=on", "more_body": True},
        {"type": "http.disconnect"},
    ]
    assert request(app, "/lxi", "POST", messages=messages)[0] == 400
    assert states == []


@pytest.mark.parametrize(
    ("name", "value", "status"),
    [
        (b"sec-fetch-site", b"same-origin", 303),
        (b"sec-fetch-site", b"none", 303),
        (b"sec-fetch-site", b"cross-site", 403),
        (b"sec-fetch-site", b"same-site", 403),
        (b"origin", b"https://192.168.1.2", 303),
        (b"origin", b"https://example.com", 403),
        (b"origin", b"null", 403),
    ],
)
def test_other_websites_can_not_send_forms(indicator, name, value, status):
    states, app = indicator
    assert send_form(app, b"indicator=on", headers=[(name, value)])[0] == status
    assert len(states) == (status == 303)


def test_allowed_methods(indicator):
    status, headers, _ = request(indicator[1], "/lxi", "PUT")
    assert (status, headers["allow"]) == (405, "GET, HEAD, POST")
