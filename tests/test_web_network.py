import base64
import re
from copy import replace
from html import unescape
from urllib.parse import urlencode

import pytest
from test_web import device, request
from test_web_api import LOGIN, Settings

from lxi_host.web import IPv6Settings, NetworkSettings, WebApp

SETTINGS = NetworkSettings(
    hostname="device",
    description='A "test" <device>',
    is_automatic=False,
    ip_address="192.168.1.2",
    subnet_mask="255.255.255.0",
    gateway="192.168.1.1",
    dns_servers=("192.168.1.1", "fd00::1"),
)
FORM = {
    "hostname": "device",
    "description": SETTINGS.description,
    "mode": "manual",
    "ip_address": "192.168.1.2",
    "subnet_mask": "255.255.255.0",
    "gateway": "192.168.1.1",
    "dns_servers": "192.168.1.1, fd00::1",
}


class Network:
    def __init__(self, settings=SETTINGS):
        self.settings = settings
        self.applied = []

    async def read(self):
        return self.settings

    async def apply(self, settings):
        self.settings = settings
        self.applied.append(settings)


@pytest.fixture(autouse=True)
def short_delay(monkeypatch):
    monkeypatch.setattr("lxi_host.web.authentication._REFUSAL_DELAY", 0)


async def check_password(user, password):
    return (user, password) in (("alice", "säcret:1"), ("blank", ""))


def app(network):
    return WebApp(device, network=network, check_password=check_password)


def login(user="alice", password="säcret:1"):
    return (b"authorization", b"Basic " + base64.b64encode(f"{user}:{password}".encode()))


def send(network, form, headers=()):
    messages = [{"type": "http.request", "body": urlencode(form).encode()}]
    return request(app(network), "/network", "POST", headers=[login(), *headers], messages=messages)


def values(page):
    """The values of the text fields on the page."""
    return {
        name: unescape(value)
        for name, value in re.findall(r'<input id="\w+" name="(\w+)" value="(.*?)"', page)
    }


def test_users_of_the_api():
    network = Network()
    api_app = WebApp(device, network=network, settings=Settings())
    assert request(api_app, "/network", headers=[LOGIN])[0] == 200
    assert request(api_app, "/network", headers=[login()])[0] == 401
    with pytest.raises(ValueError, match="already"):
        WebApp(device, network=network, settings=Settings(), check_password=check_password)


def test_page_shows_the_settings():
    status, headers, body = request(app(Network()), "/network", headers=[login()])
    page = body.decode()
    assert (status, headers["content-type"]) == (200, "text/html; charset=utf-8")
    expected = {key: value for key, value in FORM.items() if key != "mode"}
    assert values(page) == expected | {"dns_servers": "192.168.1.1 fd00::1"}
    assert 'value="manual" checked' in page
    assert "<device>" not in page
    assert "mDNS" not in page
    assert "saved" not in page


def test_link_on_the_welcome_page():
    assert 'href="/network"' in request(app(Network()), "/lxi")[2].decode()
    assert "/network" not in request(WebApp(device), "/lxi")[2].decode()
    assert request(WebApp(device), "/network", headers=[login()])[0] == 404


def test_changed_settings():
    network = Network()
    status, headers, _ = send(network, FORM | {"hostname": " other ", "description": ""})
    assert (status, headers["location"]) == (303, "/network?saved")
    assert network.applied == [
        replace(SETTINGS, hostname="other", description="", dns_servers=["192.168.1.1", "fd00::1"])
    ]
    page = request(app(network), "/network", headers=[login()], query=b"saved")[2].decode()
    assert "The settings are saved." in page


def test_automatic_mode_needs_no_addresses():
    network = Network()
    assert send(network, {"mode": "automatic"})[0] == 303
    assert network.applied == [NetworkSettings("", "", True, dns_servers=[])]
    page = request(app(network), "/network", headers=[login()])[2].decode()
    assert 'value="automatic" checked' in page


def test_hislip_port():
    network = Network(replace(SETTINGS, hislip_port=4880))
    page = request(app(network), "/network", headers=[login()])[2].decode()
    assert values(page)["hislip_port"] == "4880"
    assert send(network, FORM | {"hislip_port": "65535"})[0] == 303
    assert network.applied[-1].hislip_port == 65535
    for port in ("", "0", "65536", "-1", "x", "4880.0"):
        status, _, body = send(network, FORM | {"hislip_port": port})
        assert (status, len(network.applied)) == (400, 1)
        assert "The HiSLIP port must be a number from 1 to 65535." in body.decode()
    # A device without HiSLIP does not have this field
    network = Network()
    send(network, FORM | {"hislip_port": "4880"})
    assert network.applied[-1].hislip_port is None
    assert "HiSLIP" not in request(app(network), "/network", headers=[login()])[2].decode()


IPV6 = IPv6Settings(
    is_automatic=False, ip_address="fd00::2", prefix_length=48, gateway="fe80::1", has_privacy=True
)
IPV6_FORM = FORM | {
    "ipv6_mode": "manual",
    "ipv6_address": "fd00::2",
    "ipv6_prefix_length": "48",
    "ipv6_gateway": "fe80::1",
    "ipv6_privacy": "on",
}


def test_ipv6_settings():
    network = Network(replace(SETTINGS, ipv6=IPV6))
    page = request(app(network), "/network", headers=[login()])[2].decode()
    assert values(page).items() >= {
        ("ipv6_address", "fd00::2"),
        ("ipv6_prefix_length", "48"),
        ("ipv6_gateway", "fe80::1"),
    }
    assert 'name="ipv6_mode" value="manual" checked' in page
    assert 'name="ipv6_privacy" value="on" checked' in page
    assert send(network, IPV6_FORM)[0] == 303
    assert network.applied[-1].ipv6 == IPV6
    # In the automatic mode, the addresses can be empty
    form = FORM | {"ipv6_mode": "automatic", "ipv6_prefix_length": "64"}
    assert send(network, form)[0] == 303
    assert network.applied[-1].ipv6 == IPv6Settings(has_privacy=False)
    page = request(app(network), "/network", headers=[login()])[2].decode()
    assert 'name="ipv6_mode" value="automatic" checked' in page
    assert 'name="ipv6_privacy" value="on">' in page


def test_device_without_ipv6_or_privacy_setting():
    network = Network()
    send(network, IPV6_FORM)
    assert network.applied[-1].ipv6 is None
    assert "IPv6" not in request(app(network), "/network", headers=[login()])[2].decode()
    network = Network(replace(SETTINGS, ipv6=IPv6Settings()))
    send(network, IPV6_FORM)
    assert network.applied[-1].ipv6 == replace(IPV6, has_privacy=None)
    page = request(app(network), "/network", headers=[login()])[2].decode()
    assert "ipv6_privacy" not in page


@pytest.mark.parametrize(
    ("field", "value", "text"),
    [
        ("ipv6_mode", "", "mode"),
        ("ipv6_prefix_length", "", "prefix length"),
        ("ipv6_prefix_length", "0", "prefix length"),
        ("ipv6_prefix_length", "129", "prefix length"),
        ("ipv6_address", "", "address is not valid"),
        ("ipv6_address", "192.168.1.2", "address is not valid"),
        ("ipv6_address", "fd00::2/64", "address is not valid"),
        ("ipv6_address", "fd00::", "can't have"),
        ("ipv6_address", "ff02::1", "can't have"),
        ("ipv6_address", "::1", "can't have"),
        ("ipv6_address", "fe80::2%1", "can't have"),
        ("ipv6_gateway", "router", "gateway is not valid"),
        ("ipv6_gateway", "fd00:0::2", "another address"),
        ("ipv6_gateway", "fd01::1", "another address"),
    ],
)
def test_ipv6_mistakes(field, value, text):
    network = Network(replace(SETTINGS, ipv6=IPV6))
    status, _, body = send(network, IPV6_FORM | {field: value})
    page = body.decode()
    assert (status, network.applied) == (400, [])
    assert text in unescape(re.search('<div role="alert">(.*?)</div>', page)[1])


def test_no_ipv6_gateway():
    network = Network(replace(SETTINGS, ipv6=IPV6))
    assert send(network, IPV6_FORM | {"ipv6_gateway": ""})[0] == 303
    assert network.settings.ipv6.gateway == ""


def test_two_addresses_in_an_ipv6_network():
    network = Network(replace(SETTINGS, ipv6=IPV6))
    form = {"ipv6_address": "fd00::", "ipv6_prefix_length": "127", "ipv6_gateway": "fd00::1"}
    assert send(network, IPV6_FORM | form)[0] == 303


def test_disabled_ip_versions():
    ipv6 = replace(IPV6, is_enabled=True)
    network = Network(replace(SETTINGS, is_ipv4_enabled=True, ipv6=ipv6))
    page = request(app(network), "/network", headers=[login()])[2].decode()
    assert page.count('value="disabled"> Disabled') == 2
    assert send(network, IPV6_FORM | {"mode": "disabled"})[0] == 303
    # The device keeps the addresses, but the page doesn't show them
    dns_servers = ["192.168.1.1", "fd00::1"]
    expected = replace(network.applied[-1], is_ipv4_enabled=True, dns_servers=dns_servers)
    assert expected == replace(SETTINGS, is_ipv4_enabled=True, ipv6=ipv6, dns_servers=dns_servers)
    assert network.settings.is_ipv4_enabled is False
    page = request(app(network), "/network", headers=[login()])[2].decode()
    assert 'name="mode" value="disabled" checked' in page
    assert [values(page)[name] for name in ("ip_address", "subnet_mask", "gateway")] == [""] * 3
    assert values(page)["ipv6_address"] == "fd00::2"

    assert send(network, IPV6_FORM | {"ipv6_mode": "disabled"})[0] == 303
    assert network.settings.is_ipv4_enabled is True
    assert network.settings.ipv6 == replace(ipv6, is_enabled=False)
    page = request(app(network), "/network", headers=[login()])[2].decode()
    assert 'name="ipv6_mode" value="disabled" checked' in page
    assert [values(page)[name] for name in ("ipv6_address", "ipv6_gateway")] == ["", ""]
    assert send(network, IPV6_FORM)[0] == 303
    assert network.settings.ipv6 == ipv6


@pytest.mark.parametrize("ipv6", [None, replace(IPV6, is_enabled=True)])
def test_one_ip_version_is_needed(ipv6):
    network = Network(replace(SETTINGS, is_ipv4_enabled=True, ipv6=ipv6))
    status, _, body = send(network, IPV6_FORM | {"mode": "disabled", "ipv6_mode": "disabled"})
    assert (status, network.applied) == (400, [])
    assert "IPv4 and IPv6 can't both be disabled." in unescape(body.decode())


def test_ip_version_that_can_not_be_disabled():
    network = Network(replace(SETTINGS, ipv6=IPV6))
    page = request(app(network), "/network", headers=[login()])[2].decode()
    assert "Disabled" not in page
    assert send(network, IPV6_FORM | {"mode": "disabled"})[0] == 400
    assert send(network, IPV6_FORM | {"ipv6_mode": "disabled"})[0] == 400


def test_mdns_setting():
    network = Network(replace(SETTINGS, is_mdns_enabled=True))
    assert 'name="mdns" value="on" checked' in str(
        request(app(network), "/network", headers=[login()])[2]
    )
    send(network, FORM)
    assert network.applied[-1].is_mdns_enabled is False
    page = str(request(app(network), "/network", headers=[login()])[2])
    assert 'name="mdns" value="on">' in page
    send(network, FORM | {"mdns": "on"})
    assert network.applied[-1].is_mdns_enabled is True


@pytest.mark.parametrize(
    ("field", "value", "text"),
    [
        ("hostname", "-device", "hostname"),
        ("hostname", "device.local", "hostname"),
        ("hostname", "x" * 64, "hostname"),
        ("description", "ä" * 32, "description"),
        ("mode", "", "mode"),
        ("dns_servers", "example.com", "DNS"),
        ("ip_address", "", "not valid"),
        ("ip_address", "192.168.1.256", "not valid"),
        ("ip_address", "192.168.1.0", "can't have"),
        ("ip_address", "192.168.1.255", "can't have"),
        ("ip_address", "224.0.0.1", "can't have"),
        ("subnet_mask", "24", "not valid"),
        ("subnet_mask", "255.0.255.0", "not valid"),
        ("gateway", "192.168.2.1", "gateway"),
        ("gateway", "192.168.1.2", "gateway"),
        ("gateway", "router", "gateway"),
    ],
)
def test_mistakes(field, value, text):
    network = Network()
    status, _, body = send(network, FORM | {field: value})
    page = body.decode()
    assert status == 400
    assert text in unescape(re.search('<div role="alert">(.*?)</div>', page)[1])
    # The user can correct what is wrong, and does not have to type the rest again
    if field != "mode":
        assert values(page)[field] == value
    assert network.applied == []


def test_no_gateway():
    network = Network()
    assert send(network, FORM | {"gateway": ""})[0] == 303
    assert network.settings.gateway == ""


@pytest.mark.parametrize(
    "headers",
    [
        [],
        [login(password="wrong")],
        [login("blank", "")],
        [(b"authorization", b"Bearer x")],
        [(b"authorization", b"Basic x")],
        [(b"authorization", b"Basic /w==")],
        [login(), login()],
    ],
)
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_password(method, headers):
    status, answer, body = request(app(Network()), "/network", method, headers=headers)
    assert (status, answer["content-type"]) == (401, "application/xml")
    assert answer["www-authenticate"].startswith("Basic ")
    assert b"192.168" not in body


def test_other_requests():
    network = Network()
    # A password must not be sent without encryption
    assert request(app(network), "/network", headers=[login()], scheme="http")[0] == 403
    assert request(app(network), "/network", "PUT", headers=[login()])[0] == 405
    assert send(network, FORM, headers=[(b"sec-fetch-site", b"cross-site")])[0] == 403
    message = {"type": "http.disconnect"}
    assert (
        request(app(network), "/network", "POST", headers=[login()], messages=[message])[0] == 400
    )
    assert network.applied == []
    with pytest.raises(ValueError, match="password check"):
        WebApp(device, network=network)
