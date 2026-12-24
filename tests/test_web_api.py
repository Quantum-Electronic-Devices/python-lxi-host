import base64
from collections.abc import Iterable
from copy import replace

import pytest
import xmlschema
from test_web import Answer, device, request

from lxi_host.configuration import (
    HTTP,
    HTTPS,
    SCPITLS,
    VXI11,
    ClientAuthentication,
    ClientCredential,
    CommonConfiguration,
    DeviceSpecificConfiguration,
    DocumentError,
    Extension,
    HiSLIP,
    Interface,
    IPv4,
    IPv4Addresses,
    IPv6,
    IPv6Address,
    IPv6Addresses,
    Network,
    Password,
    SCPIRaw,
    Service,
    Telnet,
    read_schema,
)
from lxi_host.web import Pending, WebApp
from lxi_host.web.forms import Message
from lxi_host.web.pending import PendingDetails

COMMON = "/lxi/api/common-configuration"
DEVICE = "/lxi/api/device-specific-configuration"
LOGIN = (b"authorization", b"Basic " + base64.b64encode("alice:säcret".encode()))
KEY = (b"x-api-key", b"key")

# LXI wants these values, also if a program does not know them
IPV4 = IPv4(mdns_enabled=True, ping_enabled=True)
IPV6 = IPv6(mdns_enabled=True, ping_enabled=True)
INTERFACE = Interface(
    lxi_conformant="1.6",
    unsecure_mode=True,
    network=Network(IPV4),
    https=(HTTPS(),),
    scpi_raw=(SCPIRaw(capability=2),),
)
# What the device tells: LXI also wants to know that there is no IPv6
TOLD_INTERFACE = replace(INTERFACE, network=Network(IPV4, IPv6(enabled=False)))
USERS = ClientAuthentication(
    4096, credentials=(ClientCredential("alice", "säcret", True, (Password("ClearText", "x"),)),)
)
CONFIGURATION = CommonConfiguration(True, interfaces=(INTERFACE,), client_authentication=USERS)
TOLD_CONFIGURATION = replace(CONFIGURATION, interfaces=(TOLD_INTERFACE,))
ADDRESSES = DeviceSpecificConfiguration(
    ipv4=IPv4Addresses("192.0.2.2", "255.255.255.0", "192.0.2.1", "192.0.2.3"),
    ipv6=IPv6Addresses((IPv6Address("2001:db8::2/64", "fe80::1", "2001:db8::1"),)),
)


def extended(value: str) -> Interface:
    """An interface with a setting that LXI does not define."""
    extension = Extension("{urn:maker}Trigger", {"port": "5000", "unsecureEnabled": value})
    return Interface(other_unsecure_protocols_enabled=False, extensions=(extension,))


type Configuration = CommonConfiguration | DeviceSpecificConfiguration


class Settings:
    def __init__(self, common: CommonConfiguration = CONFIGURATION) -> None:
        self.common = common
        self.device_specific = ADDRESSES
        self.applied: list[Configuration] = []

    async def check_password(self, user: str, password: str) -> bool:
        return (user, password) == ("alice", "säcret")

    async def check_key(self, key: str) -> bool:
        return key == "key"

    async def read_common(self) -> CommonConfiguration:
        return self.common

    async def apply_common(self, configuration: CommonConfiguration) -> None:
        if configuration.interfaces[0].name == "broken":
            raise DocumentError("This does not work")
        self.applied.append(configuration)

    async def read_device_specific(self) -> DeviceSpecificConfiguration:
        return self.device_specific

    async def apply_device_specific(self, configuration: DeviceSpecificConfiguration) -> None:
        self.applied.append(configuration)


@pytest.fixture
def delays(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    delays: list[float] = []

    async def sleep(seconds: float) -> None:
        delays.append(seconds)

    monkeypatch.setattr("lxi_host.web.authentication.asyncio.sleep", sleep)
    return delays


def get(
    path: str,
    *headers: tuple[bytes, bytes],
    settings: Settings | None = None,
    method: str = "GET",
    scheme: str = "https",
    messages: Iterable[Message] = (),
    port: int | None = None,
) -> Answer:
    app = WebApp(device, settings=settings or Settings())
    return request(app, path, method, scheme=scheme, headers=headers, messages=messages, port=port)


def put(
    path: str,
    document: Configuration | bytes,
    settings: Settings | None = None,
) -> tuple[int, str, list[Configuration]]:
    """Return the status, the text of the problem and what was applied."""
    settings = settings or Settings()
    body = document if isinstance(document, bytes) else document.to_xml()
    messages: list[Message] = [{"type": "http.request", "body": body}]
    status, _, answer = get(path, LOGIN, settings=settings, method="PUT", messages=messages)
    return status, answer.decode(), settings.applied


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_everyone_can_read(scheme: str) -> None:
    status, headers, body = get("/lxi/common-configuration", scheme=scheme)
    assert (status, headers["content-type"]) == (200, "application/xml")
    # But not the users
    assert CommonConfiguration.from_xml(body) == replace(
        TOLD_CONFIGURATION, client_authentication=None
    )
    _, _, body = get("/lxi/device-specific-configuration", scheme=scheme)
    assert DeviceSpecificConfiguration.from_xml(body) == replace(ADDRESSES, name="LXI")


@pytest.mark.parametrize("login", [LOGIN, KEY])
def test_authorized_client_sees_the_users(login: tuple[bytes, bytes]) -> None:
    status, _, body = get(COMMON, login)
    assert status == 200
    users = replace(USERS, credentials=(ClientCredential("alice"),))
    assert CommonConfiguration.from_xml(body) == replace(
        TOLD_CONFIGURATION, client_authentication=users
    )
    _, _, body = get(DEVICE, login)
    assert DeviceSpecificConfiguration.from_xml(body) == replace(ADDRESSES, name="LXI")


def test_name_of_the_interface() -> None:
    first = replace(INTERFACE, name="LAN 1")
    settings = Settings(replace(CONFIGURATION, interfaces=(first, INTERFACE)))
    _, _, body = get(DEVICE, LOGIN, settings=settings)
    assert DeviceSpecificConfiguration.from_xml(body).name == "LAN 1"
    settings.device_specific = replace(ADDRESSES, name="LXI")
    _, _, body = get(DEVICE, LOGIN, settings=settings)
    assert DeviceSpecificConfiguration.from_xml(body).name == "LXI"


def test_configuration_without_users() -> None:
    configuration = replace(CONFIGURATION, client_authentication=None)
    _, _, body = get(COMMON, LOGIN, settings=Settings(configuration))
    assert CommonConfiguration.from_xml(body) == replace(
        TOLD_CONFIGURATION, client_authentication=None
    )


@pytest.mark.parametrize(
    ("headers", "expected_delays"),
    [
        ([], []),
        ([(b"authorization", b"Basic " + base64.b64encode(b"alice:wrong"))], [1]),
        ([(b"authorization", b"Basic " + base64.b64encode(b"alice:"))], []),
        ([(b"authorization", b"Bearer abc")], []),
        ([(b"x-api-key", b"wrong")], [1]),
    ],
)
def test_no_access(
    delays: list[float], headers: list[tuple[bytes, bytes]], expected_delays: list[int]
) -> None:
    status, answer, _ = get(COMMON, *headers)
    assert status == 401
    assert answer["www-authenticate"] == 'Basic realm="LXI-API", charset="UTF-8"'
    assert delays == expected_delays


def test_access_needs_encryption() -> None:
    assert get(COMMON, LOGIN, scheme="http")[0] == 403


def test_methods() -> None:
    status, headers, _ = get(COMMON, LOGIN, method="POST")
    assert (status, headers["allow"]) == (405, "GET, HEAD, PUT")
    for path in ("/lxi/common-configuration", CommonConfiguration.schema_path()):
        status, headers, _ = get(path, LOGIN, method="PUT")
        assert (status, headers["allow"]) == (405, "GET, HEAD")
    assert get(COMMON, LOGIN, method="HEAD")[2] == b""


@pytest.mark.parametrize("document", [CommonConfiguration, DeviceSpecificConfiguration])
def test_schemas(document: type[CommonConfiguration | DeviceSpecificConfiguration]) -> None:
    status, headers, body = get(document.schema_path())
    assert (status, headers["content-type"], body) == (200, "text/xml", read_schema(document))


def test_no_api_without_settings() -> None:
    assert request(WebApp(device), COMMON, headers=[LOGIN])[0] == 404


def test_what_was_read_can_be_sent_back() -> None:
    _, _, body = get(COMMON, LOGIN)
    status, answer, applied = put(COMMON, body)
    assert (status, answer) == (200, "")
    assert applied == [replace(CommonConfiguration.from_xml(body), interfaces=(INTERFACE,))]


def test_values_of_the_device_are_kept() -> None:
    wanted = CommonConfiguration(
        False,
        interfaces=(
            Interface(
                lxi_conformant="9.9", unsecure_mode=False, scpi_raw=(SCPIRaw(), SCPIRaw(port=5026))
            ),
        ),
    )
    _, _, [applied] = put(COMMON, wanted)
    assert isinstance(applied, CommonConfiguration)
    [interface] = applied.interfaces
    assert applied.hsm_present is True
    assert (interface.lxi_conformant, interface.unsecure_mode) == ("1.6", True)
    assert interface.scpi_raw == (SCPIRaw(capability=2), SCPIRaw(port=5026, capability=2))


@pytest.mark.parametrize(
    ("enabled", "disabled"),
    [
        (replace(INTERFACE, http=(HTTP(),)), replace(INTERFACE, http=(HTTP("disable"),))),
        (replace(INTERFACE, telnet=(Telnet(),)), replace(INTERFACE, telnet=(Telnet(False),))),
        (
            replace(INTERFACE, scpi_tls=(SCPITLS(5026),)),
            replace(INTERFACE, scpi_tls=(SCPITLS(5026, False),)),
        ),
        (replace(INTERFACE, hislip=HiSLIP()), replace(INTERFACE, hislip=HiSLIP(False))),
        (replace(INTERFACE, vxi11=VXI11()), replace(INTERFACE, vxi11=VXI11(False))),
        (
            replace(INTERFACE, network=Network(IPv4(), IPv6())),
            replace(INTERFACE, network=Network(IPv4(), IPv6(False))),
        ),
    ],
)
def test_what_the_device_does_not_have(enabled: Interface, disabled: Interface) -> None:
    def wanted(interface: Interface, strict: bool | None) -> CommonConfiguration:
        return CommonConfiguration(True, strict, (interface,))

    # Without strict, the device ignores it. Something that is turned off is never a problem.
    for interface, strict in ((enabled, None), (disabled, None), (disabled, True)):
        status, _, applied = put(COMMON, wanted(interface, strict))
        assert (status, applied) == (200, [wanted(INTERFACE, strict)])
    status, answer, applied = put(COMMON, wanted(enabled, True))
    assert (status, applied) == (400, [])
    assert "The device has no " in answer


@pytest.mark.parametrize(
    ("sent", "applied"),
    [
        (IPv4(dhcp_enabled=False), IPv4(True, False, False, True, True, True)),
        (IPv4(auto_ip_enabled=True), IPv4(True, True, True, True, True, True)),
        (
            Network(IPv4(mdns_enabled=False), IPv6(dynamic_dns_enabled=False, ping_enabled=False)),
            Network(
                IPv4(True, None, None, False, False, False),
                IPv6(mdns_enabled=False, dynamic_dns_enabled=False, ping_enabled=False),
            ),
        ),
        (
            IPv6(ping_enabled=False),
            IPv6(mdns_enabled=True, dynamic_dns_enabled=True, ping_enabled=False),
        ),
    ],
)
def test_omitted_network_settings(
    sent: IPv4 | IPv6 | Network, applied: IPv4 | IPv6 | Network
) -> None:
    def configuration(network: IPv4 | IPv6 | Network) -> CommonConfiguration:
        if isinstance(network, IPv4):
            network = Network(network)
        elif isinstance(network, IPv6):
            network = Network(ipv6=network)
        return CommonConfiguration(True, None, (replace(INTERFACE, network=network),))

    settings = Settings(configuration(Network(IPv4(dynamic_dns_enabled=True), IPv6())))
    assert put(COMMON, configuration(sent), settings)[2] == [configuration(applied)]


def test_device_without_dynamic_dns() -> None:
    wanted = replace(INTERFACE, network=Network(replace(IPV4, dynamic_dns_enabled=True)))
    assert put(COMMON, CommonConfiguration(True, None, (wanted,)))[2] == [
        CommonConfiguration(True, None, (INTERFACE,))
    ]
    for network in Network(IPV4, IPV6), Network(IPv4(), IPv6()):
        interface = replace(INTERFACE, network=network)
        settings = Settings(CommonConfiguration(True, interfaces=(interface,)))
        document = CommonConfiguration.from_xml(get(COMMON, LOGIN, settings=settings)[2])
        assert document.interfaces[0].network == Network(IPV4, IPV6)


def test_what_the_device_has() -> None:
    interface = replace(
        INTERFACE, http=(HTTP(),), hislip=HiSLIP(), vxi11=VXI11(), network=Network(IPV4, IPV6)
    )
    configuration = CommonConfiguration(True, True, (interface,))
    status, _, applied = put(COMMON, configuration, Settings(configuration))
    assert (status, applied) == (200, [configuration])


def test_extensions() -> None:
    def configuration(*interfaces: Interface) -> CommonConfiguration:
        return CommonConfiguration(True, True, interfaces)

    settings = Settings(configuration(extended("false")))
    unknown = Extension("{urn:other}Trigger", {"unsecureEnabled": "?"})
    for known in extended("true").extensions, ():
        # The device ignores the one that it does not have, also with strict
        wanted = replace(extended("true"), extensions=(*known, unknown))
        status, _, applied = put(COMMON, configuration(wanted), settings)
        configured = applied[-1]
        assert isinstance(configured, CommonConfiguration)
        assert (status, configured.interfaces[0].extensions) == (200, known)

    settings.applied = []
    extensions = (*extended("true").extensions, *extended("?").extensions)
    wanted = replace(extended("true"), extensions=extensions)
    status, answer, applied = put(COMMON, configuration(wanted), settings)
    assert (status, applied) == (400, [])
    assert "@unsecureEnabled: true or false is expected" in answer


def test_device_without_network_details() -> None:
    interface = Interface("broken")
    configuration = CommonConfiguration(True, None, (interface,))
    settings = Settings(configuration)
    status, answer, applied = put(COMMON, configuration, settings)
    assert (status, applied) == (400, [])
    assert "This does not work" in answer


@pytest.mark.parametrize(
    ("document", "message"),
    [
        (b"nonsense", "not a valid XML document"),
        (b" " * ((1 << 20) + 1), "too long"),
        (
            CommonConfiguration(True, interfaces=(Interface("other"),)),
            "There is no interface other",
        ),
    ],
)
def test_refused_common_configuration(document: CommonConfiguration | bytes, message: str) -> None:
    status, answer, applied = put(COMMON, document)
    assert (status, applied) == (400, [])
    assert message in answer


def test_change_addresses() -> None:
    status, _, applied = put(DEVICE, ADDRESSES)
    assert (status, applied) == (200, [ADDRESSES])
    # The device finds out the other addresses itself
    other = IPv6Address("fe80::2")
    assert ADDRESSES.ipv6 is not None
    ipv6 = replace(ADDRESSES.ipv6, link_local=other, global_=(other,))
    assert put(DEVICE, replace(ADDRESSES, ipv6=ipv6))[2] == [ADDRESSES]
    empty = DeviceSpecificConfiguration(ipv4=IPv4Addresses())
    assert put(DEVICE, empty)[2] == [empty]


@pytest.mark.parametrize(
    "configuration",
    [
        DeviceSpecificConfiguration(ipv4=IPv4Addresses("192.0.2")),
        DeviceSpecificConfiguration(ipv4=IPv4Addresses(gateway="fe80::1")),
        DeviceSpecificConfiguration(ipv4=IPv4Addresses("192.0.2.1", "255.0.255.0")),
        DeviceSpecificConfiguration(ipv6=IPv6Addresses((IPv6Address("192.0.2.1"),))),
        DeviceSpecificConfiguration(ipv6=IPv6Addresses((IPv6Address("::1", dns="dns"),))),
    ],
)
def test_refused_addresses(configuration: DeviceSpecificConfiguration) -> None:
    status, answer, applied = put(DEVICE, configuration)
    assert (status, applied) == (400, [])
    assert "is not a valid address" in answer


@pytest.mark.parametrize(
    ("interface", "is_unsecure"),
    [
        (Interface(other_unsecure_protocols_enabled=False), False),
        # The program knows about something else
        (Interface(other_unsecure_protocols_enabled=False, unsecure_mode=True), True),
        (extended("true"), True),
        (extended("false"), False),
        (replace(extended("true"), enabled=False), False),
        # The program can't hide it
        (Interface(other_unsecure_protocols_enabled=True, unsecure_mode=False), True),
    ],
)
def test_unsecure_mode(interface: Interface, is_unsecure: bool) -> None:
    settings = Settings(CommonConfiguration(True, interfaces=(interface,)))
    _, _, body = get("/lxi/common-configuration", settings=settings)
    [answer] = CommonConfiguration.from_xml(body).interfaces
    assert answer.unsecure_mode is is_unsecure
    assert (b"Unsecure mode" in get("/lxi", settings=settings)[2]) is is_unsecure


@pytest.mark.parametrize(
    ("pending", "expected"),
    [
        (Pending("Restart the device"), (True, None, "Restart the device")),
        (Pending("Wait", 0), (False, 0, "Wait")),
    ],
)
def test_pending_settings(pending: Pending | None, expected: tuple[bool, int | None, str]) -> None:
    async def get_pending() -> Pending | None:
        return pending

    settings = Settings()
    app = WebApp(device, settings=settings, get_pending=get_pending)
    schema = xmlschema.XMLSchema(request(app, PendingDetails.schema_path())[2].decode())
    for path, document in ((COMMON, CONFIGURATION), (DEVICE, ADDRESSES)):
        messages: list[Message] = [{"type": "http.request", "body": document.to_xml()}]
        answer = request(app, path, "PUT", headers=[LOGIN], messages=messages)
        for status, headers, body in (answer, request(app, "/lxi/api/pending", headers=[LOGIN])):
            assert (status, headers["content-type"]) == (202, "application/xml")
            schema.validate(body.decode())
            assert PendingDetails.from_xml(body) == PendingDetails("/lxi/api/pending", *expected)
    assert len(settings.applied) == 2

    pending = None
    status, _, body = request(app, "/lxi/api/pending", headers=[LOGIN])
    assert (status, body) == (200, b"")


def test_who_can_see_pending_settings() -> None:
    async def get_pending() -> Pending | None:
        raise AssertionError("Nobody may see it")

    path = "/lxi/api/pending"
    app = WebApp(device, settings=Settings(), get_pending=get_pending)
    assert request(app, path)[0] == 401
    assert request(app, path, "PUT", headers=[LOGIN])[0] == 405
    # Not after a change that failed
    messages: list[Message] = [{"type": "http.request", "body": b"nonsense"}]
    assert request(app, COMMON, "PUT", headers=[LOGIN], messages=messages)[0] == 400
    assert get(path, LOGIN)[0] == 404
    with pytest.raises(ValueError, match="Only the settings"):
        WebApp(device, get_pending=get_pending)


def test_welcome_page_without_settings() -> None:
    assert b"Unsecure mode" not in request(WebApp(device), "/lxi")[2]


@pytest.mark.parametrize(
    ("path", "service"),
    [
        ("/", "Human-Interface"),
        ("/lxi", "Human-Interface"),
        ("/lxi/common-configuration", "API-LXISecurity"),
        (COMMON, "API-LXISecurity"),
        ("/lxi/identification", None),
    ],
)
def test_services_that_are_turned_off(path: str, service: str | None) -> None:
    names = ("Human-Interface", "API-LXISecurity")
    enabled = tuple(Service(name, True) for name in names)
    disabled = tuple(Service(name, name != service) for name in names)
    first = replace(INTERFACE, http=(HTTP(services=disabled),), https=(HTTPS(services=disabled),))
    second = replace(INTERFACE, name="LAN 2", https=(HTTPS(8443, services=enabled),))
    settings = Settings(CommonConfiguration(True, interfaces=(first, second)))
    for scheme, port, is_off in (
        ("http", 80, True),
        ("https", 443, True),
        ("https", 8443, False),
        # Not in the settings
        ("https", 9000, False),
        ("https", None, False),
    ):
        status, _, body = get(path, LOGIN, settings=settings, scheme=scheme, port=port)
        if is_off and service is not None:
            assert (status, service.encode() in body) == (404, True)
        elif (scheme, path) != ("http", COMMON):
            assert status in (200, 307)
