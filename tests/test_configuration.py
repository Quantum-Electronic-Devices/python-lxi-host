from copy import replace

import pytest
import xmlschema

from lxi_host.configuration import (
    HTTP,
    HTTPS,
    SCPITLS,
    VXI11,
    AuthenticationMechanism,
    CertificateThumbprint,
    ClientAuthentication,
    ClientCertificates,
    ClientCredential,
    CommonConfiguration,
    DeviceSpecificConfiguration,
    DocumentError,
    Extension,
    HiSLIP,
    HiSLIPMechanisms,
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

SCHEMAS = {
    document: xmlschema.XMLSchema(read_schema(document).decode())
    for document in (CommonConfiguration, DeviceSpecificConfiguration)
}
ON = AuthenticationMechanism()
OFF = AuthenticationMechanism(enabled=False)
SERVICES = (
    Service("Human-Interface", True, basic=ON),
    Service("API-LXISecurity", False, digest=OFF),
)

COMPLETE = CommonConfiguration(
    hsm_present=False,
    strict=True,
    interfaces=(
        Interface(
            lxi_conformant="LXI Device Specification 1.6",
            unsecure_mode=True,
            other_unsecure_protocols_enabled=False,
            network=Network(IPv4(auto_ip_enabled=True, dhcp_enabled=False), IPv6(enabled=False)),
            http=(HTTP("redirectAll"), HTTP("enable", 8080, SERVICES)),
            https=(HTTPS(services=SERVICES), HTTPS(8443, client_authentication_required=True)),
            scpi_raw=(SCPIRaw(), SCPIRaw(False, 5026, capability=2)),
            telnet=(Telnet(tls_required=True),),
            scpi_tls=(SCPITLS(5027),),
            hislip=HiSLIP(
                must_start_encrypted=True,
                encryption_mandatory=True,
                mechanisms=HiSLIPMechanisms(anonymous=OFF, plain=ON, scram=ON, mtls=OFF),
            ),
            vxi11=VXI11(False),
            extensions=(
                Extension("{urn:maker}Trigger", {"port": "5000", "unsecureEnabled": "false"}),
                Extension("{urn:maker}Trigger", {"port": "5001"}),
                Extension("{urn:other}Empty"),
            ),
        ),
        Interface("USB", enabled=False),
    ),
    client_authentication=ClientAuthentication(
        scram_hash_iteration_count=4096,
        scram_channel_binding_required=True,
        credentials=(
            ClientCredential("alice", "p<ä>ss", api_access=True),
            ClientCredential("bob"),
        ),
        certificates=ClientCertificates(("PEM",), (CertificateThumbprint(b"\x00\xff"),)),
    ),
)
SMALL = CommonConfiguration(hsm_present=True, interfaces=(Interface(),))
ADDRESSES = DeviceSpecificConfiguration(
    "LXI",
    IPv4Addresses("192.0.2.2", "255.255.255.0", "192.0.2.1", "192.0.2.3", "192.0.2.4"),
    IPv6Addresses(
        static=(IPv6Address("2001:db8::2", router="2001:db8::1", dns="2001:db8::3"),),
        link_local=IPv6Address("fe80::2"),
        global_=(IPv6Address("2001:db8::4"), IPv6Address("2001:db8::5")),
    ),
)


@pytest.mark.parametrize("document", [COMPLETE, SMALL, ADDRESSES, DeviceSpecificConfiguration()])
def test_documents(document: CommonConfiguration | DeviceSpecificConfiguration) -> None:
    xml = document.to_xml()
    SCHEMAS[type(document)].validate(xml.decode())
    assert type(document).from_xml(xml) == document


def test_schema_location() -> None:
    assert (
        b'xsi:schemaLocation="http://lxistandard.org/schemas/LXICommonConfiguration/1.0 '
        b'/lxi/schemas/LXICommonConfiguration/1.0"'
    ) in SMALL.to_xml()


def test_password_is_not_shown() -> None:
    credential = ClientCredential("alice", "secret", passwords=(Password("ClearText", "secret"),))
    assert "secret" not in repr(credential)


def test_password_element() -> None:
    """The LXI document has it, but the schema of the same version does not."""
    xml = common(
        '<Interface/><ClientAuthentication><ClientCredential user="alice">'
        '<Password format="ClearText" value="secret"/>'
        "</ClientCredential></ClientAuthentication>"
    )
    authentication = CommonConfiguration.from_xml(xml.encode()).client_authentication
    assert authentication is not None
    assert authentication.credentials[0].passwords == (Password("ClearText", "secret"),)


def test_extensions_of_others() -> None:
    """A client can send anything there, so it must not cause an error."""
    xml = interface(
        '<VXI11/><color xmlns="{a&#10;" unsecureEnabled="?"><b>text</b></color>'
        '<color xmlns="urn:other" xmlns:o="urn:other" o:red="1">text</color>'
    )
    [answer] = CommonConfiguration.from_xml(xml.encode()).interfaces
    assert answer.extensions == (
        Extension("{{a\n}color", {"unsecureEnabled": "?"}),
        Extension("{urn:other}color", {"{urn:other}red": "1"}),
    )


@pytest.mark.parametrize("name", ["Trigger", "{}Trigger", "{urn:maker}"])
def test_extension_needs_a_namespace(name: str) -> None:
    with pytest.raises(ValueError, match="needs a namespace"):
        Extension(name)


def common(content: str = "<Interface/>", attributes: str = 'HSMPresent="0"') -> str:
    namespace = CommonConfiguration.namespace()
    return (
        f'<LXICommonConfiguration xmlns="{namespace}" {attributes}>{content}'
        "</LXICommonConfiguration>"
    )


def interface(content: str) -> str:
    return common(f"<Interface>{content}</Interface>")


@pytest.mark.parametrize(
    "xml",
    [
        common('<Interface enabled=" 1 "/>'),
        common(
            '<i:Interface xmlns:i="http://lxistandard.org/schemas/LXICommonConfiguration/1.0"/>'
        ),
        # What others have added
        common('<Interface color="red"><color xmlns="urn:other"/></Interface>'),
        interface('<Network><IPv4 xmlns:o="urn:other" o:color="red"/></Network>'),
        interface("<!-- comment --><HTTP/><HTTPS> </HTTPS>"),
    ],
)
def test_valid(xml: str) -> None:
    SCHEMAS[CommonConfiguration].validate(xml)
    CommonConfiguration.from_xml(xml.encode())


@pytest.mark.parametrize(
    ("xml", "message"),
    [
        ("", "not a valid XML"),
        ("<LXICommonConfiguration>", "not a valid XML"),
        ('<?xml version="1.0" encoding="unknown"?><a/>', "not a valid XML"),
        ("<LXICommonConfiguration/>", "must be LXICommonConfiguration of http"),
        (common(attributes=""), "in LXICommonConfiguration is missing"),
        (common(attributes='HSMPresent="yes"'), "@HSMPresent: true or false is expected"),
        (common(attributes='HSMPresent="1" color="red"'), "has no attribute color"),
        (common(""), "at least one Interface"),
        (common("<Interface/>text"), "must not contain text"),
        (common("text<Interface/>"), "must not contain text"),
        (common('<Interface/><color xmlns="urn:other"/>'), "color is not allowed"),
        (common("<ClientAuthentication/><Interface/>"), "Interface is not allowed at its place"),
        (interface("<VXI11/><VXI11/>"), "only one VXI11"),
        (interface("<Color/>"), "Color is not allowed"),
        (interface('<color xmlns=""/>'), "color is not allowed"),
        (interface('<HTTP operation="on"/>'), "HTTP/@operation: enable, disable or"),
        (interface('<HTTP port="http"/>'), "HTTP/@port: an integer is expected"),
        (interface('<HTTP><Service name="API-Device"/></HTTP>'), "in Service is missing"),
        (
            common(
                "<Interface/><ClientAuthentication><ClientCertAuthentication>"
                "<RootCertPEM><b/></RootCertPEM>"
                "</ClientCertAuthentication></ClientAuthentication>"
            ),
            "RootCertPEM can only contain text",
        ),
        (
            common(
                "<Interface/><ClientAuthentication><ClientCertAuthentication>"
                '<CertThumbprint thumbPrint="?"/>'
                "</ClientCertAuthentication></ClientAuthentication>"
            ),
            "CertThumbprint/@thumbPrint",
        ),
    ],
)
def test_not_valid(xml: str, message: str) -> None:
    """The schema refuses these as well."""
    with pytest.raises(Exception):  # noqa: B017
        SCHEMAS[CommonConfiguration].validate(xml)
    with pytest.raises(DocumentError, match=message):
        CommonConfiguration.from_xml(xml.encode())


@pytest.mark.parametrize(
    ("xml", "message"),
    [
        (common("<Interface/><Interface/>"), "the same name"),
        (interface("<HTTP/><HTTP/>"), "the same port"),
        (interface('<SCPIRaw/><SCPIRaw port="5025"/>'), "the same port"),
        (interface('<HiSLIP encryptionMandatory="1"/>'), "needs mustStartEncrypted"),
        (interface('<HTTPS port="0"/>'), "a port from 1 to 65535"),
        (interface('<HTTPS port="65536"/>'), "a port from 1 to 65535"),
        ('<!DOCTYPE a [<!ENTITY b "c">]>' + common(), "a document type is not allowed"),
        *(
            (
                common(
                    "<Interface/><ClientAuthentication>"
                    f'<ClientCredential user="{user}"/></ClientAuthentication>'
                ),
                "A user name has 1 to 255 bytes",
            )
            for user in ("", "a" * 256, "ä" * 128)
        ),
    ],
)
def test_refused(xml: str, message: str) -> None:
    """The schema can't express these rules."""
    with pytest.raises(DocumentError, match=message):
        CommonConfiguration.from_xml(xml.encode())


SECURE = Interface(other_unsecure_protocols_enabled=False)


@pytest.mark.parametrize(
    ("interface", "is_unsecure"),
    [
        (SECURE, False),
        (replace(SECURE, other_unsecure_protocols_enabled=True), True),
        (replace(SECURE, other_unsecure_protocols_enabled=True, enabled=False), False),
        (replace(SECURE, scpi_raw=(SCPIRaw(False), SCPIRaw(port=5026))), True),
        (replace(SECURE, scpi_raw=(SCPIRaw(False),), scpi_tls=(SCPITLS(5026),)), False),
        (replace(SECURE, telnet=(Telnet(),)), True),
        (replace(SECURE, telnet=(Telnet(tls_required=True), Telnet(False, 5026))), False),
        (replace(SECURE, hislip=HiSLIP(must_start_encrypted=True)), True),
        (
            replace(SECURE, hislip=HiSLIP(must_start_encrypted=True, encryption_mandatory=True)),
            False,
        ),
        (replace(SECURE, hislip=HiSLIP(False), vxi11=VXI11(False)), False),
        (replace(SECURE, vxi11=VXI11()), True),
        (replace(SECURE, network=Network(IPv4(), IPv6())), False),
        (replace(SECURE, network=Network(IPv4(), IPv6(privacy_mode_enabled=False))), True),
        (replace(SECURE, network=Network(IPv4(), IPv6(False, privacy_mode_enabled=False))), False),
        (replace(SECURE, http=(HTTP(services=(Service("Human-Interface", True),)),)), False),
        (replace(SECURE, http=(HTTP(services=(Service("API-Device", True),)),)), True),
        (replace(SECURE, http=(HTTP(services=(Service("API-Device", False),)),)), False),
        (
            replace(SECURE, http=(HTTP("redirectAll", services=(Service("API-Device", True),)),)),
            False,
        ),
    ],
)
def test_unsecure_settings(interface: Interface, is_unsecure: bool) -> None:
    assert interface.has_unsecure_settings() is is_unsecure


@pytest.mark.parametrize("user", ["a", "a" * 255, "alice@example.com", "domain\\alice"])
def test_user_names(user: str) -> None:
    users = ClientAuthentication(credentials=(ClientCredential(user),))
    configuration = CommonConfiguration(
        True, interfaces=(Interface(),), client_authentication=users
    )
    assert CommonConfiguration.from_xml(configuration.to_xml()) == configuration
