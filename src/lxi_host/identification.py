"""The LXI identification document, served at /lxi/identification.

The LXI API Extended Function 1.1 defines it in chapter 23.11. The fields of these classes have
the order of that chapter, because the schema prescribes the order of the elements.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from importlib import resources
from xml.etree import ElementTree

NAMESPACE = "http://lxistandard.org/schemas/InstrumentIdentification/2.0"
# The path on the device where clients find the schema
SCHEMA_PATH = "/lxi/schemas/InstrumentIdentification/2.0"
LXI_VERSION = "1.6"

_EVENT_FUNCTION = "LXI Event Messaging"
_MAX_LXI_DOMAIN = 255
_XSI = "http://www.w3.org/2001/XMLSchema-instance"


@dataclass(frozen=True)
class NetworkInterface:
    """A network interface. IPv4 and IPv6 addresses belong in separate entries."""

    address_strings: Sequence[str] = ()
    """VISA addresses such as TCPIP::192.168.1.2::hislip0::INSTR."""
    hostname: str | None = None
    ip_addresses: Sequence[str] = ()
    subnet_mask: str | None = None
    mac_address: str | None = None
    gateway: str | None = None
    dhcp_enabled: bool | None = None
    auto_ip_enabled: bool | None = None
    name: str | None = None
    """The name of the interface on the device, such as eth0."""
    ip_type: str | None = None
    """IPv4 or IPv6."""


@dataclass(frozen=True)
class Subinstrument:
    """A part of the device that is controlled on its own, and how to reach it.

    The device itself is listed as well, without an identity.
    """

    name: str | None = None
    manufacturer: str | None = None
    model: str | None = None
    serial_number: str | None = None
    firmware_revision: str | None = None
    hislip_subaddresses: Sequence[str] = ()
    hislip_port: int = 4880
    socket_ports: Sequence[int] = ()

    def __post_init__(self) -> None:
        identity = (self.manufacturer, self.model, self.firmware_revision)
        if any(identity) != all(identity) or (self.serial_number and not all(identity)):
            raise ValueError("The identity needs a manufacturer, a model and a firmware revision")


@dataclass(frozen=True)
class ExtendedFunction:
    """An LXI Extended Function that the device supports, such as LXI HiSLIP."""

    name: str
    version: str
    options: Sequence[tuple[str, str]] = ()
    """Names and texts of additional elements, such as ("Port", "4881")."""


@dataclass(frozen=True)
class Identification:
    """What the document says about the device."""

    manufacturer: str
    model: str
    serial_number: str
    firmware_revision: str
    interfaces: Sequence[NetworkInterface]
    manufacturer_description: str | None = None
    homepage_url: str | None = None
    driver_urls: Sequence[str] = ()
    connected_devices: Sequence[str] = ()
    """The base URLs of devices behind this one, each with its own identification document."""
    user_description: str | None = None
    identification_url: str | None = None
    subinstruments: Sequence[Subinstrument] = ()
    extended_functions: Sequence[ExtendedFunction] = ()
    lxi_domain: int | None = None
    """From 0 to 255. Required for a device that sends or receives events."""

    def __post_init__(self) -> None:
        if not self.interfaces:
            raise ValueError("An LXI device needs at least one network interface")
        if self.lxi_domain is None:
            if any(function.name == _EVENT_FUNCTION for function in self.extended_functions):
                raise ValueError("A device with events has to tell its LXI domain")
        elif not 0 <= self.lxi_domain <= _MAX_LXI_DOMAIN:
            raise ValueError(f"The LXI domain must be from 0 to {_MAX_LXI_DOMAIN}")

    def to_xml(self, base_url: str) -> bytes:
        """Return the document. The base URL is the one of the device, such as http://1.2.3.4."""
        root = ElementTree.Element("LXIDevice")
        root.set("xmlns", NAMESPACE)
        root.set("xmlns:xsi", _XSI)
        root.set("xsi:schemaLocation", f"{NAMESPACE} {base_url.rstrip('/')}{SCHEMA_PATH}")
        _add(root, "Manufacturer", self.manufacturer)
        _add(root, "Model", self.model)
        _add(root, "SerialNumber", self.serial_number)
        _add(root, "FirmwareRevision", self.firmware_revision)
        _add(root, "ManufacturerDescription", self.manufacturer_description)
        _add(root, "HomepageURL", self.homepage_url)
        for url in self.driver_urls:
            _add(root, "DriverURL", url)
        if self.connected_devices:
            devices = ElementTree.SubElement(root, "ConnectedDevices")
            for url in self.connected_devices:
                _add(devices, "DeviceURI", url)
        _add(root, "UserDescription", self.user_description)
        _add(root, "IdentificationURL", self.identification_url)
        for interface in self.interfaces:
            _add_interface(root, interface)
        if self.subinstruments:
            subinstruments = ElementTree.SubElement(root, "Subinstruments")
            for subinstrument in self.subinstruments:
                _add_subinstrument(subinstruments, subinstrument)
        _add(root, "Domain", None if self.lxi_domain is None else str(self.lxi_domain))
        _add(root, "LXIVersion", LXI_VERSION)
        functions = ElementTree.SubElement(root, "LXIExtendedFunctions")
        for function in self.extended_functions:
            element = ElementTree.SubElement(
                functions, "Function", FunctionName=function.name, Version=function.version
            )
            for name, text in function.options:
                _add(element, name, text)
        ElementTree.indent(root)
        document: bytes = ElementTree.tostring(root, encoding="utf-8", xml_declaration=True)
        return document


def read_schema() -> bytes:
    """Return the schema of the document, which the device has to serve at SCHEMA_PATH."""
    schemas = resources.files("lxi_host") / "schemas"
    return (schemas / "InstrumentIdentification" / "2.0.xsd").read_bytes()


def _add(parent: ElementTree.Element, name: str, value: str | bool | None) -> None:
    """Add an element with a text, or nothing if there is no value."""
    if value is None:
        return
    if isinstance(value, bool):
        value = "true" if value else "false"
    ElementTree.SubElement(parent, name).text = value


def _add_interface(parent: ElementTree.Element, interface: NetworkInterface) -> None:
    element = ElementTree.SubElement(parent, "Interface", InterfaceType="LXI")
    if interface.name is not None:
        element.set("InterfaceName", interface.name)
    if interface.ip_type is not None:
        element.set("IPType", interface.ip_type)
    for address in interface.address_strings:
        _add(element, "InstrumentAddressString", address)
    _add(element, "Hostname", interface.hostname)
    for address in interface.ip_addresses:
        _add(element, "IPAddress", address)
    _add(element, "SubnetMask", interface.subnet_mask)
    _add(element, "MACAddress", interface.mac_address)
    _add(element, "Gateway", interface.gateway)
    _add(element, "DHCPEnabled", interface.dhcp_enabled)
    _add(element, "AutoIPEnabled", interface.auto_ip_enabled)


def _add_subinstrument(parent: ElementTree.Element, subinstrument: Subinstrument) -> None:
    element = ElementTree.SubElement(parent, "Subinstrument")
    if subinstrument.name is not None:
        element.set("Name", subinstrument.name)
    if subinstrument.manufacturer:
        identity = ElementTree.SubElement(element, "Identity")
        _add(identity, "Manufacturer2", subinstrument.manufacturer)
        _add(identity, "Model2", subinstrument.model)
        _add(identity, "SerialNumber2", subinstrument.serial_number)
        _add(identity, "FirmwareRevision2", subinstrument.firmware_revision)
    if subinstrument.hislip_subaddresses:
        hislip = ElementTree.SubElement(element, "HiSLIP", Port=str(subinstrument.hislip_port))
        for subaddress in subinstrument.hislip_subaddresses:
            _add(hislip, "Subaddress", subaddress)
    for port in subinstrument.socket_ports:
        ElementTree.SubElement(element, "Socket", Port=str(port), Protocol="SCPIRaw")
