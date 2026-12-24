"""The page for the network settings (LXI Device Specification 1.6.2, chapter 9.5)."""

import ipaddress
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from html import escape
from typing import Protocol

NETWORK_PATH = "/network"

_HOSTNAME = re.compile(r"(?!-)[a-z0-9-]{1,63}(?<!-)", re.ASCII | re.IGNORECASE)
_MAX_DESCRIPTION_BYTES = 63
_PORT = re.compile(r"[1-9][0-9]{0,4}", re.ASCII)
_MAX_PORT = 65535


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
    )
    mistakes = []
    if settings.hostname and not _HOSTNAME.fullmatch(settings.hostname):
        mistakes.append("The hostname can have up to 63 letters, digits and hyphens.")
    if len(settings.description.encode()) > _MAX_DESCRIPTION_BYTES:
        mistakes.append(f"The description is longer than {_MAX_DESCRIPTION_BYTES} bytes.")
    if fields.get("mode") not in ("automatic", "manual"):
        mistakes.append("The TCP/IP configuration mode is missing.")
    if not all(map(_is_address, settings.dns_servers)):
        mistakes.append("The DNS servers must be IP addresses.")
    if not is_port:
        mistakes.append(f"The HiSLIP port must be a number from 1 to {_MAX_PORT}.")
    # In the automatic mode, these values are not used, but they are kept if they are valid
    if not settings.is_automatic or settings.ip_address or settings.subnet_mask:
        mistakes += _check_addresses(settings)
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


def network_form(settings: NetworkSettings, mistakes: Sequence[str], *, is_saved: bool) -> str:
    """The content of the page."""
    message = ""
    if is_saved:
        message = '<p role="status">The settings are saved.</p>\n'
    if mistakes:
        items = "".join(f"<li>{escape(mistake)}</li>" for mistake in mistakes)
        message = f'<div role="alert"><p>Nothing was changed:</p><ul>{items}</ul></div>\n'
    modes = "".join(
        f'<label><input type="radio" name="mode" value="{value}"'
        f"{' checked' if settings.is_automatic == (value == 'automatic') else ''}> {label}</label>"
        for value, label in (
            ("automatic", "Automatic (DHCP or link-local address)"),
            ("manual", "Manual"),
        )
    )
    mdns = ""
    if settings.is_mdns_enabled is not None:
        checked = " checked" if settings.is_mdns_enabled else ""
        mdns = (
            f'<p><label><input type="checkbox" name="mdns" value="on"{checked}> '
            "Announce the device on the network (mDNS)</label></p>\n"
        )
    hislip = ""
    if settings.hislip_port is not None:
        hislip = _input("hislip_port", "HiSLIP Port", str(settings.hislip_port), "Usually 4880")
        hislip += "\n"
    return f"""{message}<form method="post" action="{NETWORK_PATH}">
{_input("hostname", "Hostname", settings.hostname, "Empty for the default of the factory")}
{_input("description", "Description", settings.description, "Empty for the default of the factory")}
<fieldset><legend>TCP/IP Configuration Mode</legend>{modes}</fieldset>
{_input("ip_address", "Static IP Address", settings.ip_address, "For the manual mode")}
{_input("subnet_mask", "Subnet Mask", settings.subnet_mask, "Such as 255.255.255.0")}
{_input("gateway", "Default Gateway", settings.gateway, "Empty if there is none")}
{_input("dns_servers", "DNS Servers", " ".join(settings.dns_servers), "Separated by spaces")}
{hislip}{mdns}<p><button>Save</button> <a href="/lxi">Back to the welcome page</a></p>
</form>
<p>If the address changes, this page is no longer available at the old one.</p>
"""


def _input(name: str, label: str, value: str, hint: str) -> str:
    return (
        f'<p><label for="{name}">{label}</label>'
        f'<input id="{name}" name="{name}" value="{escape(value)}" aria-describedby="{name}-hint">'
        f'<small id="{name}-hint">{hint}</small></p>'
    )
