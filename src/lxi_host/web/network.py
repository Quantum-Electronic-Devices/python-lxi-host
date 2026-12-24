"""The page for the network settings (LXI Device Specification 1.6.2, chapter 9.5)."""

import ipaddress
import re
from collections.abc import Mapping, Sequence
from copy import replace
from dataclasses import dataclass
from html import escape
from typing import Protocol

NETWORK_PATH = "/network"

_HOSTNAME = re.compile(r"(?!-)[a-z0-9-]{1,63}(?<!-)", re.ASCII | re.IGNORECASE)
_MAX_DESCRIPTION_BYTES = 63
_PORT = re.compile(r"[1-9][0-9]{0,4}", re.ASCII)
_MAX_PORT = 65535
_PREFIX_LENGTH = re.compile(r"[1-9][0-9]{0,2}", re.ASCII)
_MAX_PREFIX_LENGTH = 128
# Up to this length, the first address of a network belongs to its routers (RFC 4291, 2.6.1)
_MAX_LENGTH_WITH_ROUTER_ADDRESS = 126
_AUTOMATIC = "Automatic (DHCP or link-local address)"
_AUTOMATIC_IPV6 = "Automatic (router or DHCPv6)"


@dataclass(frozen=True)
class IPv6Settings:
    """What people can change for IPv6 (LXI IPv6 Extended Function, rule 21.11.6)."""

    is_automatic: bool = True
    """True for addresses from routers or DHCPv6, and False for the three values below."""
    ip_address: str = ""
    prefix_length: int = 64
    gateway: str = ""
    """Empty if there is none."""
    has_privacy: bool | None = None
    """True for temporary addresses that don't show the MAC address (RFC 8981), which LXI wants as
    the default. None if the device can't change this, but LXI requires this setting."""
    is_enabled: bool | None = None
    """None if IPv6 can't be turned off, but LXI requires this setting."""


@dataclass(frozen=True)
class NetworkSettings:
    """What people can change on the page."""

    hostname: str
    """Without a domain. Empty if the user wants the default of the factory again."""
    description: str
    """Also the name for the network discovery. Empty like the hostname."""
    is_automatic: bool
    """True for DHCP or a dynamic link-local address, and False for the three values below."""
    ip_address: str = ""
    subnet_mask: str = ""
    gateway: str = ""
    """Empty if there is none."""
    dns_servers: Sequence[str] = ()
    is_mdns_enabled: bool | None = None
    """None if mDNS can't be turned off. Otherwise LXI requires this setting."""
    hislip_port: int | None = None
    """None if the device has no HiSLIP. Otherwise LXI wants the page to show the port."""
    ipv6: IPv6Settings | None = None
    """None if the device has no IPv6."""
    is_ipv4_enabled: bool | None = None
    """None if IPv4 can't be turned off. LXI requires this setting for devices with IPv6."""


class NetworkConfiguration(Protocol):
    """Reads and changes the settings of the device. What it does depends on the system."""

    async def read(self) -> NetworkSettings:
        """Return the settings that are in use."""
        ...

    async def apply(self, settings: NetworkSettings) -> None:
        """Store and use new settings.

        The browser only gets an answer if this returns before the address of the device changes.
        """
        ...


def parse_settings(
    form: Mapping[str, str], current: NetworkSettings
) -> tuple[NetworkSettings, list[str]]:
    """Return the settings of the form, and a text for each mistake in them."""
    fields = {name: value.strip() for name, value in form.items()}
    hislip_port = current.hislip_port
    is_port = True
    if hislip_port is not None:
        text = fields.get("hislip_port", "")
        is_port = _PORT.fullmatch(text) is not None and int(text) <= _MAX_PORT
        hislip_port = int(text) if is_port else hislip_port
    ipv6 = None
    ipv6_mistakes: list[str] = []
    if current.ipv6 is not None:
        ipv6, ipv6_mistakes = _parse_ipv6(fields, current.ipv6)
    settings = NetworkSettings(
        hostname=fields.get("hostname", ""),
        description=fields.get("description", ""),
        is_automatic=fields.get("mode") == "automatic",
        ip_address=fields.get("ip_address", ""),
        subnet_mask=fields.get("subnet_mask", ""),
        gateway=fields.get("gateway", ""),
        dns_servers=fields.get("dns_servers", "").replace(",", " ").split(),
        is_mdns_enabled=None if current.is_mdns_enabled is None else "mdns" in fields,
        hislip_port=hislip_port,
        ipv6=ipv6,
        is_ipv4_enabled=None if current.is_ipv4_enabled is None else True,
    )
    mode = fields.get("mode")
    if mode == "disabled" and current.is_ipv4_enabled is not None:
        settings = replace(
            settings,
            is_ipv4_enabled=False,
            is_automatic=current.is_automatic,
            ip_address=current.ip_address,
            subnet_mask=current.subnet_mask,
            gateway=current.gateway,
        )
    mistakes = []
    if settings.hostname and not _HOSTNAME.fullmatch(settings.hostname):
        mistakes.append("The hostname can have up to 63 letters, digits and hyphens.")
    if len(settings.description.encode()) > _MAX_DESCRIPTION_BYTES:
        mistakes.append(f"The description is longer than {_MAX_DESCRIPTION_BYTES} bytes.")
    if settings.is_ipv4_enabled is False:
        if ipv6 is None or ipv6.is_enabled is False:
            mistakes.append("IPv4 and IPv6 can't both be disabled.")
    elif mode not in ("automatic", "manual"):
        mistakes.append("The TCP/IP configuration mode is missing.")
    if not all(map(_is_address, settings.dns_servers)):
        mistakes.append("The DNS servers must be IP addresses.")
    if not is_port:
        mistakes.append(f"The HiSLIP port must be a number from 1 to {_MAX_PORT}.")
    # In the automatic mode, these values are not used, but they are kept if they are valid
    if settings.is_ipv4_enabled is not False and (
        not settings.is_automatic or settings.ip_address or settings.subnet_mask
    ):
        mistakes += _check_addresses(settings)
    return settings, mistakes + ipv6_mistakes


def _parse_ipv6(fields: Mapping[str, str], current: IPv6Settings) -> tuple[IPv6Settings, list[str]]:
    if fields.get("ipv6_mode") == "disabled" and current.is_enabled is not None:
        return replace(current, is_enabled=False), []
    text = fields.get("ipv6_prefix_length", "")
    is_length = _PREFIX_LENGTH.fullmatch(text) is not None and int(text) <= _MAX_PREFIX_LENGTH
    settings = IPv6Settings(
        is_automatic=fields.get("ipv6_mode") == "automatic",
        ip_address=fields.get("ipv6_address", ""),
        prefix_length=int(text) if is_length else current.prefix_length,
        gateway=fields.get("ipv6_gateway", ""),
        has_privacy=None if current.has_privacy is None else "ipv6_privacy" in fields,
        is_enabled=None if current.is_enabled is None else True,
    )
    mistakes = []
    if fields.get("ipv6_mode") not in ("automatic", "manual"):
        mistakes.append("The IPv6 configuration mode is missing.")
    if not is_length:
        mistakes.append(f"The prefix length must be a number from 1 to {_MAX_PREFIX_LENGTH}.")
    if not settings.is_automatic or settings.ip_address or settings.gateway:
        mistakes += _check_ipv6_addresses(settings)
    return settings, mistakes


def _is_address(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return True


def _check_addresses(settings: NetworkSettings) -> list[str]:
    try:
        # A number instead of a mask is a common way to write it, but not in this field
        ipaddress.IPv4Address(settings.subnet_mask)
        interface = ipaddress.IPv4Interface(f"{settings.ip_address}/{settings.subnet_mask}")
    except ValueError:
        return ["The static IP address or the subnet mask is not valid."]
    network = interface.network
    if interface.ip in (network.network_address, network.broadcast_address) or (
        interface.is_multicast or interface.is_loopback or interface.is_unspecified
    ):
        return ["A device can't have this static IP address."]
    if not settings.gateway:
        return []
    try:
        is_reachable = ipaddress.IPv4Address(settings.gateway) in network
    except ValueError:
        is_reachable = False
    if not is_reachable or settings.gateway == settings.ip_address:
        return ["The default gateway must be another address in the same network."]
    return []


def _check_ipv6_addresses(settings: IPv6Settings) -> list[str]:
    try:
        interface = ipaddress.IPv6Interface(f"{settings.ip_address}/{settings.prefix_length}")
    except ValueError:
        return ["The static IPv6 address is not valid."]
    network, address = interface.network, interface.ip
    is_router_address = (
        settings.prefix_length <= _MAX_LENGTH_WITH_ROUTER_ADDRESS
        and address == network.network_address
    )
    if is_router_address or (
        address.is_multicast or address.is_loopback or address.is_unspecified or interface.scope_id
    ):
        return ["A device can't have this static IPv6 address."]
    if not settings.gateway:
        return []
    try:
        gateway = ipaddress.IPv6Address(settings.gateway)
    except ValueError:
        return ["The IPv6 default gateway is not valid."]
    if gateway == address or not (gateway in network or gateway.is_link_local):
        return ["The IPv6 default gateway must be another address in the same network."]
    return []


def network_form(settings: NetworkSettings, mistakes: Sequence[str], *, is_saved: bool) -> str:
    """The content of the page."""
    if settings.is_ipv4_enabled is False:
        # LXI wants the page to show no address then
        settings = replace(settings, ip_address="", subnet_mask="", gateway="")
    message = ""
    if is_saved:
        message = '<p role="status">The settings are saved.</p>\n'
    if mistakes:
        items = "".join(f"<li>{escape(mistake)}</li>" for mistake in mistakes)
        message = f'<div role="alert"><p>Nothing was changed:</p><ul>{items}</ul></div>\n'
    mdns = ""
    if settings.is_mdns_enabled is not None:
        mdns = _checkbox(
            "mdns", "Announce the device on the network (mDNS)", settings.is_mdns_enabled
        )
    hislip = ""
    if settings.hislip_port is not None:
        hislip = _input("hislip_port", "HiSLIP Port", str(settings.hislip_port), "Usually 4880")
        hislip += "\n"
    ipv6 = "" if settings.ipv6 is None else _ipv6_fields(settings.ipv6)
    modes = _modes(
        "mode",
        "TCP/IP Configuration Mode",
        _AUTOMATIC,
        is_automatic=settings.is_automatic,
        is_enabled=settings.is_ipv4_enabled,
    )
    return f"""{message}<form method="post" action="{NETWORK_PATH}">
{_input("hostname", "Hostname", settings.hostname, "Empty for the default of the factory")}
{_input("description", "Description", settings.description, "Empty for the default of the factory")}
{modes}
{_input("ip_address", "Static IP Address", settings.ip_address, "For the manual mode")}
{_input("subnet_mask", "Subnet Mask", settings.subnet_mask, "Such as 255.255.255.0")}
{_input("gateway", "Default Gateway", settings.gateway, "Empty if there is none")}
{_input("dns_servers", "DNS Servers", " ".join(settings.dns_servers), "Separated by spaces")}
{ipv6}{hislip}{mdns}<p><button>Save</button> <a href="/lxi">Back to the welcome page</a></p>
</form>
<p>If the address changes, this page is no longer available at the old one.</p>
"""


def _ipv6_fields(settings: IPv6Settings) -> str:
    if settings.is_enabled is False:
        settings = replace(settings, ip_address="", gateway="")
    privacy = ""
    if settings.has_privacy is not None:
        privacy = _checkbox(
            "ipv6_privacy", "Use temporary IPv6 addresses (privacy setting)", settings.has_privacy
        )
    length = str(settings.prefix_length)
    modes = _modes(
        "ipv6_mode",
        "IPv6 Configuration Mode",
        _AUTOMATIC_IPV6,
        is_automatic=settings.is_automatic,
        is_enabled=settings.is_enabled,
    )
    return f"""{modes}
{_input("ipv6_address", "Static IPv6 Address", settings.ip_address, "For the manual mode")}
{_input("ipv6_prefix_length", "Prefix Length", length, "Usually 64")}
{_input("ipv6_gateway", "IPv6 Default Gateway", settings.gateway, "Empty if there is none")}
{privacy}"""


def _modes(
    name: str, legend: str, automatic_label: str, *, is_automatic: bool, is_enabled: bool | None
) -> str:
    choices = {"automatic": automatic_label, "manual": "Manual"}
    if is_enabled is not None:
        choices["disabled"] = "Disabled"
    current = "automatic" if is_automatic else "manual"
    if is_enabled is False:
        current = "disabled"
    modes = "".join(
        f'<label><input type="radio" name="{name}" value="{value}"'
        f"{' checked' if value == current else ''}> {label}</label>"
        for value, label in choices.items()
    )
    return f"<fieldset><legend>{legend}</legend>{modes}</fieldset>"


def _checkbox(name: str, label: str, is_checked: bool) -> str:
    checked = " checked" if is_checked else ""
    return (
        f'<p><label><input type="checkbox" name="{name}" value="on"{checked}> {label}</label></p>\n'
    )


def _input(name: str, label: str, value: str, hint: str) -> str:
    return (
        f'<p><label for="{name}">{label}</label>'
        f'<input id="{name}" name="{name}" value="{escape(value)}" aria-describedby="{name}-hint">'
        f'<small id="{name}-hint">{hint}</small></p>'
    )
