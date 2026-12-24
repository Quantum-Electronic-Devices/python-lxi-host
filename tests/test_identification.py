from xml.etree import ElementTree

import pytest
import xmlschema

from lxi_host.identification import (
    NAMESPACE,
    ExtendedFunction,
    Identification,
    NetworkInterface,
    Subinstrument,
    read_schema,
)

SCHEMA = xmlschema.XMLSchema(read_schema().decode())
XSI = "{http://www.w3.org/2001/XMLSchema-instance}"
INTERFACE = NetworkInterface(
    address_strings=["TCPIP::192.168.1.2::hislip0::INSTR", "TCPIP::192.168.1.2::5025::SOCKET"],
    hostname="device.local",
    ip_addresses=["192.168.1.2"],
    subnet_mask="255.255.255.0",
    mac_address="00-11-22-33-44-55",
    gateway="192.168.1.1",
    dhcp_enabled=True,
    auto_ip_enabled=False,
    name="eth0",
    ip_type="IPv4",
)


def read(document: Identification) -> tuple[ElementTree.Element, list[str]]:
    """Check the document against the LXI schema. Return the root and the names in it."""
    xml = document.to_xml("http://192.168.1.2/")
    SCHEMA.validate(xml.decode())
    root = ElementTree.fromstring(xml)
    return root, names(root)


def names(element: ElementTree.Element) -> list[str]:
    return [child.tag.removeprefix(f"{{{NAMESPACE}}}") for child in element]


def find(root: ElementTree.Element, path: str) -> ElementTree.Element:
    element = root.find(path, {"": NAMESPACE})
    assert element is not None
    return element


def test_smallest_document() -> None:
    root, children = read(Identification("Maker", "Model 1", "42", "1.0", [NetworkInterface()]))
    assert root.tag == f"{{{NAMESPACE}}}LXIDevice"
    assert root.get(f"{XSI}schemaLocation") == (
        f"{NAMESPACE} http://192.168.1.2/lxi/schemas/InstrumentIdentification/2.0"
    )
    assert children == [
        "Manufacturer",
        "Model",
        "SerialNumber",
        "FirmwareRevision",
        "Interface",
        "LXIVersion",
        "LXIExtendedFunctions",
    ]
    assert find(root, "Interface").get("InterfaceType") == "LXI"
    assert find(root, "LXIVersion").text == "1.6"


def test_elements_are_in_the_order_of_the_specification() -> None:
    document = Identification(
        "Maker",
        "Model 1",
        "42",
        "1.0",
        [INTERFACE],
        manufacturer_description="A test device",
        homepage_url="http://example.com",
        driver_urls=["http://example.com/driver"],
        connected_devices=["http://192.168.1.2/devices/1"],
        user_description="Table 3 <left> & right",
        identification_url="http://192.168.1.2/lxi/identification",
        subinstruments=[Subinstrument()],
        extended_functions=[ExtendedFunction("LXI HiSLIP", "1.4", [("Port", "4881")])],
        lxi_domain=0,
    )
    root, children = read(document)
    assert children == [
        "Manufacturer",
        "Model",
        "SerialNumber",
        "FirmwareRevision",
        "ManufacturerDescription",
        "HomepageURL",
        "DriverURL",
        "ConnectedDevices",
        "UserDescription",
        "IdentificationURL",
        "Interface",
        "Subinstruments",
        "Domain",
        "LXIVersion",
        "LXIExtendedFunctions",
    ]
    assert find(root, "UserDescription").text == "Table 3 <left> & right"
    assert find(root, "ConnectedDevices/DeviceURI").text == "http://192.168.1.2/devices/1"
    assert find(root, "Domain").text == "0"
    function = find(root, "LXIExtendedFunctions/Function")
    assert function.attrib == {"FunctionName": "LXI HiSLIP", "Version": "1.4"}
    assert find(function, "Port").text == "4881"


def test_network_interface() -> None:
    root, _ = read(Identification("Maker", "Model 1", "42", "1.0", [INTERFACE]))
    interface = find(root, "Interface")
    assert interface.attrib == {
        "InterfaceType": "LXI",
        "InterfaceName": "eth0",
        "IPType": "IPv4",
    }
    assert [(child.tag.split("}")[1], child.text) for child in interface] == [
        ("InstrumentAddressString", "TCPIP::192.168.1.2::hislip0::INSTR"),
        ("InstrumentAddressString", "TCPIP::192.168.1.2::5025::SOCKET"),
        ("Hostname", "device.local"),
        ("IPAddress", "192.168.1.2"),
        ("SubnetMask", "255.255.255.0"),
        ("MACAddress", "00-11-22-33-44-55"),
        ("Gateway", "192.168.1.1"),
        ("DHCPEnabled", "true"),
        ("AutoIPEnabled", "false"),
    ]


def test_subinstruments() -> None:
    subinstruments = [
        Subinstrument(name="Main", hislip_subaddresses=["hislip0"]),
        Subinstrument("Second", "Maker", "Model 1", "43", "1.0", ["hislip1"], 4881, [5026]),
    ]
    root, _ = read(
        Identification("Maker", "Model 1", "42", "1.0", [INTERFACE], subinstruments=subinstruments)
    )
    main, second = find(root, "Subinstruments")
    assert names(main) == ["HiSLIP"]
    assert names(second) == ["Identity", "HiSLIP", "Socket"]
    assert names(find(second, "Identity")) == [
        "Manufacturer2",
        "Model2",
        "SerialNumber2",
        "FirmwareRevision2",
    ]
    assert find(second, "HiSLIP").get("Port") == "4881"
    assert find(second, "HiSLIP/Subaddress").text == "hislip1"
    assert find(second, "Socket").get("Port") == "5026"


def test_missing_information() -> None:
    with pytest.raises(ValueError, match="network interface"):
        Identification("Maker", "Model 1", "42", "1.0", [])
    with pytest.raises(ValueError, match="identity"):
        Subinstrument(manufacturer="Maker", model="Model 1")
    with pytest.raises(ValueError, match="identity"):
        Subinstrument(serial_number="42")


@pytest.mark.parametrize(("domain", "text"), [(None, "has to tell"), (-1, "0 to"), (256, "0 to")])
def test_domain_that_is_not_valid(domain: int | None, text: str) -> None:
    functions = [ExtendedFunction("LXI Event Messaging", "1.0")]
    with pytest.raises(ValueError, match=text):
        Identification(
            "Maker",
            "Model 1",
            "42",
            "1.0",
            [NetworkInterface()],
            extended_functions=functions,
            lxi_domain=domain,
        )
