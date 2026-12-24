"""The documents with which clients read and change the settings of an LXI device.

The LXI API Extended Function 1.1 defines them in the chapters 23.12 and 23.13. An optional element
that is missing means that the device can't do this, or that a client wants to turn it off.
"""

from collections.abc import Hashable, Sequence
from importlib import resources
from typing import override

from ._xml import (
    BASE64,
    BOOLEAN,
    INTEGER,
    PORT,
    STRING,
    Document,
    DocumentError,
    Element,
    Extension,
    Kind,
    attribute,
    child,
    children,
    extensions,
)

__all__ = [
    "AuthenticationMechanism",
    "CertificateThumbprint",
    "ClientAuthentication",
    "ClientCertificates",
    "ClientCredential",
    "CommonConfiguration",
    "DeviceSpecificConfiguration",
    "DocumentError",
    "Extension",
    "HiSLIP",
    "HiSLIPMechanisms",
    "HTTP",
    "HTTPS",
    "IPv4",
    "IPv4Addresses",
    "IPv6",
    "IPv6Address",
    "IPv6Addresses",
    "Interface",
    "Network",
    "Password",
    "SCPITLS",
    "SCPIRaw",
    "Service",
    "Telnet",
    "VXI11",
    "read_schema",
]


def _parse_operation(text: str) -> str:
    if text not in ("enable", "disable", "redirectAll"):
        raise ValueError("enable, disable or redirectAll is expected")
    return text


_OPERATION: Kind[str] = Kind(_parse_operation, str)

# The limit of IVI-6.5 for the login with HiSLIP
_MAX_USER_BYTES = 255


class IPv4(Element):
    """The settings of IPv4. None stands for a value that is not in the document."""

    has_extensions = True

    enabled: bool = attribute("enabled", BOOLEAN, default=True)
    auto_ip_enabled: bool | None = attribute("autoIPEnabled", BOOLEAN, default=None)
    dhcp_enabled: bool | None = attribute("DHCPEnabled", BOOLEAN, default=None)
    mdns_enabled: bool | None = attribute("mDNSEnabled", BOOLEAN, default=None)
    dynamic_dns_enabled: bool | None = attribute("dynamicDNSEnabled", BOOLEAN, default=None)
    """None if the device has no dynamic DNS."""
    ping_enabled: bool | None = attribute("pingEnabled", BOOLEAN, default=None)


class IPv6(Element):
    """The settings of IPv6. None stands for a value that is not in the document."""

    has_extensions = True

    enabled: bool = attribute("enabled", BOOLEAN, default=True)
    dhcp_enabled: bool = attribute("DHCPEnabled", BOOLEAN, default=True)
    router_advertisement_enabled: bool = attribute("RAEnabled", BOOLEAN, default=True)
    static_address_enabled: bool = attribute("staticAddressEnabled", BOOLEAN, default=True)
    privacy_mode_enabled: bool = attribute("privacyModeEnabled", BOOLEAN, default=True)
    mdns_enabled: bool | None = attribute("mDNSEnabled", BOOLEAN, default=None)
    dynamic_dns_enabled: bool | None = attribute("dynamicDNSEnabled", BOOLEAN, default=None)
    """None if the device has no dynamic DNS."""
    ping_enabled: bool | None = attribute("pingEnabled", BOOLEAN, default=None)


class Network(Element):
    ipv4: IPv4 | None = child("IPv4", IPv4, default=None)
    ipv6: IPv6 | None = child("IPv6", IPv6, default=None)


class AuthenticationMechanism(Element):
    has_extensions = True

    enabled: bool = attribute("enabled", BOOLEAN, default=True)


class Service(Element):
    """A part of the web server that can be turned on and off.

    LXI Security defines the names Human-Interface, API-LXISecurity and API-Device.
    """

    has_extensions = True

    name: str = attribute("name", STRING)
    enabled: bool = attribute("enabled", BOOLEAN)
    basic: AuthenticationMechanism | None = child("Basic", AuthenticationMechanism, default=None)
    digest: AuthenticationMechanism | None = child("Digest", AuthenticationMechanism, default=None)


class HTTP(Element):
    operation: str = attribute("operation", _OPERATION, default="enable")
    """enable, disable, or redirectAll to send clients to HTTPS."""
    port: int = attribute("port", PORT, default=80)
    services: Sequence[Service] = children("Service", Service, default=())


class HTTPS(Element):
    port: int = attribute("port", PORT, default=443)
    client_authentication_required: bool = attribute(
        "clientAuthenticationRequired", BOOLEAN, default=False
    )
    services: Sequence[Service] = children("Service", Service, default=())


class SCPIRaw(Element):
    enabled: bool = attribute("enabled", BOOLEAN, default=True)
    port: int = attribute("port", PORT, default=5025)
    capability: int | None = attribute("capability", INTEGER, default=None)
    """How many of them the device can have. Only the device sets it."""


class Telnet(Element):
    has_extensions = True

    enabled: bool = attribute("enabled", BOOLEAN, default=True)
    port: int = attribute("port", PORT, default=5024)
    tls_required: bool = attribute("TLSRequired", BOOLEAN, default=False)
    client_authentication_required: bool = attribute(
        "clientAuthenticationRequired", BOOLEAN, default=False
    )
    capability: int | None = attribute("capability", INTEGER, default=None)


class SCPITLS(Element):
    port: int = attribute("port", PORT)
    enabled: bool = attribute("enabled", BOOLEAN, default=True)
    client_authentication_required: bool = attribute(
        "clientAuthenticationRequired", BOOLEAN, default=False
    )
    capability: int | None = attribute("capability", INTEGER, default=None)


class HiSLIPMechanisms(Element):
    """How HiSLIP clients can log in."""

    has_extensions = True

    anonymous: AuthenticationMechanism | None = child(
        "ANONYMOUS", AuthenticationMechanism, default=None
    )
    plain: AuthenticationMechanism | None = child("PLAIN", AuthenticationMechanism, default=None)
    scram: AuthenticationMechanism | None = child("SCRAM", AuthenticationMechanism, default=None)
    mtls: AuthenticationMechanism | None = child("MTLS", AuthenticationMechanism, default=None)


class HiSLIP(Element):
    enabled: bool = attribute("enabled", BOOLEAN, default=True)
    port: int = attribute("port", PORT, default=4880)
    must_start_encrypted: bool = attribute("mustStartEncrypted", BOOLEAN, default=False)
    encryption_mandatory: bool = attribute("encryptionMandatory", BOOLEAN, default=False)
    mechanisms: HiSLIPMechanisms | None = child(
        "ClientAuthenticationMechanisms", HiSLIPMechanisms, default=None
    )

    @override
    def check(self) -> None:
        if self.encryption_mandatory and not self.must_start_encrypted:
            raise DocumentError("encryptionMandatory needs mustStartEncrypted")


class VXI11(Element):
    enabled: bool = attribute("enabled", BOOLEAN, default=True)


class Interface(Element):
    """A network interface, and what can be reached there."""

    has_extensions = True

    name: str = attribute("name", STRING, default="LXI")
    lxi_conformant: str | None = attribute("LXIConformant", STRING, default=None)
    """The LXI specifications that the interface follows. Only the device sets it."""
    enabled: bool = attribute("enabled", BOOLEAN, default=True)
    unsecure_mode: bool | None = attribute("unsecureMode", BOOLEAN, default=None)
    """True if something does not fulfil LXI Security. Only the device sets it."""
    other_unsecure_protocols_enabled: bool = attribute(
        "otherUnsecureProtocolsEnabled", BOOLEAN, default=True
    )
    network: Network | None = child("Network", Network, default=None)
    http: Sequence[HTTP] = children("HTTP", HTTP, default=())
    https: Sequence[HTTPS] = children("HTTPS", HTTPS, default=())
    scpi_raw: Sequence[SCPIRaw] = children("SCPIRaw", SCPIRaw, default=())
    telnet: Sequence[Telnet] = children("Telnet", Telnet, default=())
    scpi_tls: Sequence[SCPITLS] = children("SCPITLS", SCPITLS, default=())
    hislip: HiSLIP | None = child("HiSLIP", HiSLIP, default=None)
    vxi11: VXI11 | None = child("VXI11", VXI11, default=None)
    extensions: Sequence[Extension] = extensions(default=())
    """Settings of the device that LXI does not know. Everyone can read them."""

    @override
    def check(self) -> None:
        for ports in (
            [server.port for server in self.http],
            [server.port for server in self.https],
            [server.port for server in self.scpi_raw],
            [server.port for server in self.telnet],
            [server.port for server in self.scpi_tls],
        ):
            _check_unique("port", ports)

    def has_unsecure_settings(self) -> bool:
        """Return True if LXI regards one of the settings as unsecure.

        This is the case for everything with which clients can control or configure the device
        without encryption, and for IPv6 without the privacy mode. A device can have more settings
        that are not in this document.
        """
        if not self.enabled:
            return False
        services = [
            service
            for server in self.http
            if server.operation == "enable"
            for service in server.services
            if service.enabled
        ]
        hislip = self.hislip
        ipv6 = None if self.network is None else self.network.ipv6
        return (
            self.other_unsecure_protocols_enabled
            or any(server.enabled for server in self.scpi_raw)
            or any(server.enabled and not server.tls_required for server in self.telnet)
            or (hislip is not None and hislip.enabled and not hislip.encryption_mandatory)
            or (self.vxi11 is not None and self.vxi11.enabled)
            # The address of the device then contains its MAC address
            or (ipv6 is not None and ipv6.enabled and not ipv6.privacy_mode_enabled)
            # The web pages send clients to HTTPS for everything that changes something
            or any(service.name != "Human-Interface" for service in services)
            or any(extension.is_unsecure() for extension in self.extensions)
        )


class CertificateThumbprint(Element):
    thumbprint: bytes = attribute("thumbPrint", BASE64)
    hash: str = attribute("hash", STRING, default="SHA-256")


class ClientCertificates(Element):
    """The certificates that the device accepts from clients."""

    root_certificates: Sequence[str] = children("RootCertPEM", default=())
    thumbprints: Sequence[CertificateThumbprint] = children(
        "CertThumbprint", CertificateThumbprint, default=()
    )


class Password(Element):
    """A password that can be hashed. LXI defines the formats ClearText, MCF and SCRAM."""

    has_extensions = True

    format: str = attribute("format", STRING)
    value: str = attribute("value", STRING, repr=False)


class ClientCredential(Element):
    """A user of the device.

    The LXI API document has a Password element, but its schema has a password attribute instead.
    Clients can use both. The schema does not accept a document with the element.
    """

    user: str | None = attribute("user", STRING, default=None)
    password: str | None = attribute("password", STRING, default=None, repr=False)
    api_access: bool | None = attribute("APIAccess", BOOLEAN, default=None)
    """Whether the user can use the LXI API. None means that this does not change."""
    passwords: Sequence[Password] = children("Password", Password, default=())

    @override
    def check(self) -> None:
        if self.user is not None and not 0 < len(self.user.encode()) <= _MAX_USER_BYTES:
            raise DocumentError(f"A user name has 1 to {_MAX_USER_BYTES} bytes")


class ClientAuthentication(Element):
    """The users of the device. A device never tells the passwords."""

    has_extensions = True

    scram_hash_iteration_count: int | None = attribute(
        "scramHashIterationCount", INTEGER, default=None
    )
    scram_channel_binding_required: bool | None = attribute(
        "scramChannelBindingRequired", BOOLEAN, default=None
    )
    credentials: Sequence[ClientCredential] = children(
        "ClientCredential", ClientCredential, default=()
    )
    certificates: ClientCertificates | None = child(
        "ClientCertAuthentication", ClientCertificates, default=None
    )


class CommonConfiguration(Document):
    """The settings that can be the same for all devices of a system."""

    root_name = "LXICommonConfiguration"

    hsm_present: bool = attribute("HSMPresent", BOOLEAN)
    """True if special hardware protects the private keys. Only the device sets it."""
    strict: bool | None = attribute("strict", BOOLEAN, default=None)
    """True if a client does not want the device to ignore protocols that it does not have."""
    interfaces: Sequence[Interface] = children("Interface", Interface, default=())
    client_authentication: ClientAuthentication | None = child(
        "ClientAuthentication", ClientAuthentication, default=None
    )

    @override
    def check(self) -> None:
        if not self.interfaces:
            raise DocumentError("There must be at least one Interface")
        _check_unique("name", [interface.name for interface in self.interfaces])


class IPv4Addresses(Element):
    has_extensions = True

    address: str | None = attribute("address", STRING, default=None)
    subnet_mask: str | None = attribute("subnetMask", STRING, default=None)
    gateway: str | None = attribute("gateway", STRING, default=None)
    dns1: str | None = attribute("dns1", STRING, default=None)
    dns2: str | None = attribute("dns2", STRING, default=None)


class IPv6Address(Element):
    address: str = attribute("address", STRING)
    router: str | None = attribute("router", STRING, default=None)
    dns: str | None = attribute("dns", STRING, default=None)


class IPv6Addresses(Element):
    has_extensions = True

    static: Sequence[IPv6Address] = children("StaticAddress", IPv6Address, default=())
    link_local: IPv6Address | None = child("LinkLocalAddress", IPv6Address, default=None)
    global_: Sequence[IPv6Address] = children("GlobalAddress", IPv6Address, default=())


class DeviceSpecificConfiguration(Document):
    """The settings that each device has for itself."""

    root_name = "LXIDeviceSpecificConfiguration"
    has_extensions = True

    name: str | None = attribute("name", STRING, default=None)
    """The name of the interface."""
    ipv4: IPv4Addresses | None = child("IPv4Device", IPv4Addresses, default=None)
    ipv6: IPv6Addresses | None = child("IPv6Device", IPv6Addresses, default=None)


def read_schema(document: type[Document]) -> bytes:
    """Return the schema, which the device has to serve at document.schema_path()."""
    schemas = resources.files("lxi_host") / "schemas"
    return (schemas / document.root_name / "1.0.xsd").read_bytes()


def _check_unique(name: str, values: Sequence[Hashable]) -> None:
    if len(set(values)) != len(values):
        raise DocumentError(f"Two elements have the same {name}")
