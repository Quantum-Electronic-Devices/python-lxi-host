"""The LXI API with which programs read and change the settings of the device.

The LXI API Extended Function 1.1 defines it in chapter 23.10.
"""

import ipaddress
from collections.abc import Awaitable, Callable, Sequence
from copy import replace
from typing import NamedTuple, Protocol

from ..configuration import (
    HTTP,
    SCPITLS,
    VXI11,
    CommonConfiguration,
    DeviceSpecificConfiguration,
    DocumentError,
    Extension,
    HiSLIP,
    Interface,
    IPv6,
    Network,
    SCPIRaw,
    Telnet,
    read_schema,
)
from .authentication import refuse_unauthorized
from .forms import Receive, Scope, is_from_own_page, read_body
from .pending import PENDING_PATH, Pending, PendingDetails, pending_document
from .response import Response, problem, refused_document, wrong_method, xml_document

_MAX_BODY_SIZE = 1 << 20
_REALM = "LXI-API"

type Handler = Callable[[Scope, Receive], Awaitable[Response]]
type GetPending = Callable[[], Awaitable[Pending | None]]


class DeviceSettings(Protocol):
    """Reads and changes the settings of the device. What it does depends on the program.

    The methods that apply settings can raise a DocumentError with a text for the client. In this
    case, nothing may have changed. The client only gets an answer if they return before the address
    of the device changes.
    """

    async def check_password(self, user: str, password: str) -> bool:
        """Return True if the password is right and the user can use the API."""
        ...

    async def check_key(self, key: str) -> bool:
        """Return True if this is a key for the API. LXI requires that a device has one."""
        ...

    async def read_common(self) -> CommonConfiguration:
        """Return the settings that are in use, including those that are turned off.

        What is missing is something that the device can't do. The passwords are not needed.
        unsecure_mode is only needed for settings that are not in the document. The library finds
        out about the others.
        """
        ...

    async def apply_common(self, configuration: CommonConfiguration) -> None:
        """Use new settings.

        Everything in the document is something that the device can do. What is missing has to be
        turned off, and so does a port of the web server without services. The library turns off the
        single services. Interfaces that are not in the document stay as they are, and so do the
        users if there is no client_authentication.
        """
        ...

    async def read_device_specific(self) -> DeviceSpecificConfiguration:
        """Return the addresses in use. Without a name, they are those of the first interface."""
        ...

    async def apply_device_specific(self, configuration: DeviceSpecificConfiguration) -> None:
        """Use new addresses. They have the right format.

        The link-local and global addresses of IPv6 are missing, because clients can't choose them.
        So a program must not return this configuration from read_device_specific.
        """
        ...


class ConfigurationApi:
    """Answers the requests for the paths in handlers."""

    def __init__(self, settings: DeviceSettings, get_pending: GetPending | None = None) -> None:
        self._settings = settings
        self._get_pending = get_pending or _get_nothing_pending
        self.handlers: dict[str, Handler] = {}
        endpoints = {
            "common-configuration": _Endpoint(
                self._read_common, self._apply_common, self._get_pending
            ),
            "device-specific-configuration": _Endpoint(
                self._read_device_specific, self._apply_device_specific, self._get_pending
            ),
        }
        for name, endpoint in endpoints.items():
            self.handlers[f"/lxi/{name}"] = endpoint.respond_public
            self.handlers[f"/lxi/api/{name}"] = protect(endpoint.respond, settings)
        self.handlers[CommonConfiguration.schema_path()] = serve_schema(
            read_schema(CommonConfiguration)
        )
        self.handlers[DeviceSpecificConfiguration.schema_path()] = serve_schema(
            read_schema(DeviceSpecificConfiguration)
        )
        if get_pending is not None:
            self.handlers[PENDING_PATH] = protect(self._respond_pending, settings)
            self.handlers[PendingDetails.schema_path()] = serve_schema(read_schema(PendingDetails))

    async def _respond_pending(self, scope: Scope, receive: Receive) -> Response:
        if scope["method"] not in ("GET", "HEAD"):
            return wrong_method("GET, HEAD")
        return _done_or_pending(await self._get_pending())

    async def _read_common(self, *, is_public: bool) -> bytes:
        configuration = await read_with_mode(self._settings)
        interfaces = [_describe_network(interface) for interface in configuration.interfaces]
        authentication = configuration.client_authentication
        if is_public:
            authentication = None
        elif authentication is not None:
            credentials = [
                replace(credential, password=None, passwords=(), api_access=None)
                for credential in authentication.credentials
            ]
            authentication = replace(authentication, credentials=credentials)
        return replace(
            configuration, interfaces=interfaces, client_authentication=authentication
        ).to_xml()

    async def _apply_common(self, body: bytes) -> None:
        wanted = CommonConfiguration.from_xml(body)
        current = await read_with_mode(self._settings)
        await self._settings.apply_common(fit_to_device(wanted, current))

    async def _read_device_specific(self, *, is_public: bool) -> bytes:
        configuration = await self._settings.read_device_specific()
        if configuration.name is None:
            # LXI requires the name here, unlike in the documents of the clients
            common = await self._settings.read_common()
            configuration = replace(configuration, name=common.interfaces[0].name)
        return configuration.to_xml()

    async def _apply_device_specific(self, body: bytes) -> None:
        wanted = DeviceSpecificConfiguration.from_xml(body)
        check_addresses(wanted)
        if wanted.ipv6 is not None:
            # The others are only there to be read
            wanted = replace(wanted, ipv6=replace(wanted.ipv6, link_local=None, global_=()))
        await self._settings.apply_device_specific(wanted)


async def read_with_mode(settings: DeviceSettings) -> CommonConfiguration:
    """Return the settings, with the unsecure mode of each interface."""
    configuration = await settings.read_common()
    interfaces = [
        replace(
            interface,
            unsecure_mode=bool(interface.unsecure_mode) or interface.has_unsecure_settings(),
        )
        for interface in configuration.interfaces
    ]
    return replace(configuration, interfaces=tuple(interfaces))


def is_service_enabled(configuration: CommonConfiguration, scope: Scope, name: str) -> bool:
    """Return whether clients can use a service of the web server on the port that they chose.

    A service that is not in the settings can't be turned off.
    """
    server = scope.get("server")
    services = [
        service
        for interface in configuration.interfaces
        for element in (interface.https if scope["scheme"] == "https" else interface.http)
        if server is not None and element.port == server[1]
        for service in element.services
        if service.name == name
    ]
    return not services or any(service.enabled for service in services)


class _Switchable(Protocol):
    @property
    def enabled(self) -> bool: ...


class _Read(Protocol):
    async def __call__(self, *, is_public: bool) -> bytes: ...


class _Endpoint(NamedTuple):
    read: _Read
    apply: Callable[[bytes], Awaitable[None]]
    get_pending: GetPending

    async def respond_public(self, scope: Scope, receive: Receive) -> Response:
        """Everyone can read this, also without encryption."""
        if scope["method"] not in ("GET", "HEAD"):
            return wrong_method("GET, HEAD")
        return xml_document(await self.read(is_public=True))

    async def respond(self, scope: Scope, receive: Receive) -> Response:
        if scope["method"] in ("GET", "HEAD"):
            return xml_document(await self.read(is_public=False))
        if scope["method"] != "PUT":
            return wrong_method("GET, HEAD, PUT")
        body = await read_body(receive, _MAX_BODY_SIZE)
        if body is None:
            return problem(400, "The document is too long or incomplete")
        try:
            await self.apply(body)
        except DocumentError as error:
            return refused_document(error)
        return _done_or_pending(await self.get_pending())


async def _get_nothing_pending() -> None:
    """For devices that use new settings at once."""


def _done_or_pending(pending: Pending | None) -> Response:
    if pending is None:
        return Response(200, "text/plain", b"", {"Cache-Control": "no-store"})
    return pending_document(pending)


def protect(handler: Handler, settings: DeviceSettings) -> Handler:
    """Return a handler that only answers clients with a password or key."""

    async def respond(scope: Scope, receive: Receive) -> Response:
        refusal = await refuse_unauthorized(
            scope, _REALM, settings.check_password, settings.check_key
        )
        if refusal is not None:
            return refusal
        if scope["method"] not in ("GET", "HEAD") and not is_from_own_page(scope):
            return problem(403, "The request comes from another website")
        return await handler(scope, receive)

    return respond


def serve_schema(schema: bytes) -> Handler:
    async def respond(scope: Scope, receive: Receive) -> Response:
        if scope["method"] not in ("GET", "HEAD"):
            return wrong_method("GET, HEAD")
        return Response(200, "text/xml", schema, {})

    return respond


def fit_to_device(wanted: CommonConfiguration, current: CommonConfiguration) -> CommonConfiguration:
    """Return the wanted settings without those that the device does not have.

    Raise a DocumentError if the client does not allow to ignore them. The values that only the
    device can set are taken from the current ones.
    """
    interfaces = {interface.name: interface for interface in current.interfaces}
    fitting = []
    for interface in wanted.interfaces:
        if interface.name not in interfaces:
            raise DocumentError(f"There is no interface {interface.name}")
        current_interface = interfaces[interface.name]
        fitting.append(_fit_interface(interface, current_interface, bool(wanted.strict)))
    return replace(wanted, hsm_present=current.hsm_present, interfaces=tuple(fitting))


def _fit_interface(wanted: Interface, current: Interface, strict: bool) -> Interface:
    if not current.http:
        _check_missing("http", wanted.http, strict)
    fitting = replace(
        wanted,
        lxi_conformant=current.lxi_conformant,
        unsecure_mode=current.unsecure_mode,
        http=wanted.http if current.http else (),
        scpi_raw=_fit_servers("scpi_raw", wanted.scpi_raw, current.scpi_raw, strict),
        telnet=_fit_servers("telnet", wanted.telnet, current.telnet, strict),
        scpi_tls=_fit_servers("scpi_tls", wanted.scpi_tls, current.scpi_tls, strict),
        hislip=_fit_server("hislip", wanted.hislip, current.hislip, strict),
        vxi11=_fit_server("vxi11", wanted.vxi11, current.vxi11, strict),
        extensions=_fit_extensions(wanted, current),
    )
    network = wanted.network
    if network is None:
        return fitting
    has_ipv6 = current.network is not None and current.network.ipv6 is not None
    if network.ipv6 is not None and not has_ipv6:
        _check_missing("ipv6", [network.ipv6], strict)
        network = replace(network, ipv6=None)
    network = _complete_network(network, _has_dynamic_dns(current.network))
    return replace(fitting, network=network)


def _fit_servers[Server: (SCPIRaw, Telnet, SCPITLS)](
    name: str, wanted: Sequence[Server], current: Sequence[Server], strict: bool
) -> tuple[Server, ...]:
    if not current:
        _check_missing(name, wanted, strict)
        return ()
    capability = max(server.capability or 0 for server in current)
    return tuple(replace(server, capability=capability or None) for server in wanted)


def _fit_server[Server: HiSLIP | VXI11](
    name: str, wanted: Server | None, current: Server | None, strict: bool
) -> Server | None:
    if wanted is None or current is not None:
        return wanted
    _check_missing(name, [wanted], strict)
    return None


def _fit_extensions(wanted: Interface, current: Interface) -> tuple[Extension, ...]:
    """LXI wants the device to ignore those that it does not know, also with strict."""
    names = {extension.name for extension in current.extensions}
    fitting = tuple(extension for extension in wanted.extensions if extension.name in names)
    for extension in fitting:
        extension.check()
    return fitting


def _describe_network(interface: Interface) -> Interface:
    """Return the interface with everything that LXI wants to know about its network."""
    network = interface.network
    if network is None:
        return interface
    network = _complete_network(network, _has_dynamic_dns(network))
    if network.ipv6 is None:
        network = replace(network, ipv6=IPv6(enabled=False))
    return replace(interface, network=network)


def _has_dynamic_dns(network: Network | None) -> bool:
    versions = () if network is None else (network.ipv4, network.ipv6)
    return any(
        version is not None and version.dynamic_dns_enabled is not None for version in versions
    )


def _complete_network(network: Network, has_dynamic_dns: bool) -> Network:
    """Add the missing values. LXI takes them from the other version of IP if they are there."""
    ipv4, ipv6 = network.ipv4, network.ipv6
    versions = [version for version in (ipv4, ipv6) if version is not None]
    mdns = [version.mdns_enabled for version in versions]
    ping = [version.ping_enabled for version in versions]
    dns = [version.dynamic_dns_enabled for version in versions]
    if ipv4 is not None:
        ipv4 = replace(
            ipv4,
            mdns_enabled=_first(*mdns, True),
            ping_enabled=_first(*ping, True),
            dynamic_dns_enabled=_first(*dns, True) if has_dynamic_dns else None,
            auto_ip_enabled=_first(ipv4.auto_ip_enabled, ipv4.dhcp_enabled),
            dhcp_enabled=_first(ipv4.dhcp_enabled, ipv4.auto_ip_enabled),
        )
    if ipv6 is not None:
        ipv6 = replace(
            ipv6,
            mdns_enabled=_first(*reversed(mdns), True),
            ping_enabled=_first(*reversed(ping), True),
            dynamic_dns_enabled=_first(*reversed(dns), True) if has_dynamic_dns else None,
        )
    return replace(network, ipv4=ipv4, ipv6=ipv6)


def _first(*values: bool | None) -> bool | None:
    """Return the first value that is not missing."""
    return next((value for value in values if value is not None), None)


def _check_missing(name: str, elements: Sequence[HTTP | _Switchable], strict: bool) -> None:
    """Something that the device does not have only matters if it should be turned on."""
    is_wanted = any(
        element.operation != "disable" if isinstance(element, HTTP) else element.enabled
        for element in elements
    )
    if strict and is_wanted:
        raise DocumentError(f"The device has no {name.replace('_', ' ')}")


def check_addresses(configuration: DeviceSpecificConfiguration) -> None:
    """Raise a DocumentError if something is not an IP address."""
    ipv4 = configuration.ipv4
    if ipv4 is not None:
        for text in (ipv4.address, ipv4.subnet_mask, ipv4.gateway, ipv4.dns1, ipv4.dns2):
            _check_address(ipaddress.IPv4Address, text)
        if ipv4.address and ipv4.subnet_mask:
            _check_address(ipaddress.IPv4Interface, f"{ipv4.address}/{ipv4.subnet_mask}")
    for address in () if configuration.ipv6 is None else configuration.ipv6.static:
        # The address can include the length of the prefix
        _check_address(ipaddress.IPv6Interface, address.address)
        _check_address(ipaddress.IPv6Address, address.router)
        _check_address(ipaddress.IPv6Address, address.dns)


def _check_address(parse: Callable[[str], object], text: str | None) -> None:
    if not text:
        return
    try:
        parse(text)
    except ValueError:
        raise DocumentError(f"{text} is not a valid address") from None
