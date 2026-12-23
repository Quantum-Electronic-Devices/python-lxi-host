"""The HTML pages. Everything that comes from outside has to go through escape()."""

import base64
import mimetypes
from collections.abc import Iterable
from html import escape
from pathlib import Path

from ..identification import LXI_VERSION, Identification, NetworkInterface

_STYLE = """
:root { color-scheme: light dark; }
body { font: 1rem/1.5 system-ui, sans-serif; max-width: 50rem; margin: 0 auto; padding: 1rem; }
header { display: flex; align-items: center; justify-content: space-between; gap: 1rem; }
header img { height: 4rem; }
table { border-collapse: collapse; width: 100%; }
th, td { text-align: left; vertical-align: top; padding: .4rem .5rem;
  border-bottom: 1px solid #8886; overflow-wrap: anywhere; }
th { width: 40%; font-weight: 600; }
button, input { font: inherit; padding: .3rem .8rem; }
label, input { display: block; }
input { width: 100%; box-sizing: border-box; }
input[type=radio], input[type=checkbox] { display: inline; width: auto; }
fieldset { border: 1px solid #8886; }
[role=alert] { border-left: .3rem solid #c00; padding-left: 1rem; }
"""


def read_logo(path: Path) -> str:
    """Return a picture as a data URL. The addresses below /lxi are reserved, so it gets none."""
    content_type, _ = mimetypes.guess_type(path.name)
    if content_type is None or not content_type.startswith("image/"):
        raise ValueError(f"{path} is not a picture")
    return f"data:{content_type};base64,{base64.b64encode(path.read_bytes()).decode()}"


def welcome_page(
    device: Identification,
    logo: str | None,
    is_indicating: bool | None,
    network_path: str | None,
    is_unsecure: bool,
) -> str:
    """The page that shows what the device is and how to reach it.

    is_indicating is None if there is no indicator, and network_path if there are no settings.
    """
    description = device.user_description or (
        f"{device.manufacturer} {device.model} - {device.serial_number}"
    )
    functions = [f"{function.name} {function.version}" for function in device.extended_functions]
    content = _table(
        [
            ("LXI Device Model", [device.model]),
            ("Manufacturer", [device.manufacturer]),
            ("Serial Number", [device.serial_number]),
            ("Description", [description]),
            ("LXI Extended Functions", functions or ["None"]),
            ("LXI Version", [LXI_VERSION]),
            ("Firmware Revision", [device.firmware_revision]),
        ]
    )
    if is_unsecure:
        content += (
            '<p role="alert">Unsecure mode: the device can be controlled or configured without '
            "encryption.</p>\n"
        )
    for interface in device.interfaces:
        name = f" {interface.name}" if interface.name else ""
        content += f"<h2>Network{escape(name)}</h2>\n{_interface(interface)}"
    if network_path is not None:
        content += f'<p><a href="{escape(network_path)}">Network settings</a></p>\n'
    if is_indicating is not None:
        content += _indicator(is_indicating)
    title = f"LXI – {device.manufacturer}-{device.model}-{device.serial_number}-{description}"
    return page(title, f"{device.manufacturer} {device.model}", content, logo)


def _indicator(is_on: bool) -> str:
    state, action, label = ("on", "off", "Turn it off") if is_on else ("off", "on", "Turn it on")
    return f"""<h2>Identify the device</h2>
<form method="post" action="/lxi">
<p>The indicator on the device is {state}.
<button name="indicator" value="{action}">{label}</button></p>
</form>
"""


def _interface(interface: NetworkInterface) -> str:
    hostname = interface.hostname or ""
    if hostname.endswith(".local"):
        # LXI wants to see the complete name, with the dot for the root domain
        hostname += "."
    return _table(
        [
            ("Hostname", [hostname]),
            ("MAC Address", [interface.mac_address or ""]),
            ("TCP/IP Address", interface.ip_addresses),
            ("Instrument Address String", interface.address_strings),
        ]
    )


def _table(rows: Iterable[tuple[str, Iterable[str]]]) -> str:
    lines = [
        f'<tr><th scope="row">{escape(name)}</th><td>{"<br>".join(map(escape, values))}</td></tr>'
        for name, values in rows
    ]
    return "<table>\n" + "\n".join(lines) + "\n</table>\n"


def page(title: str, heading: str, content: str, logo: str | None) -> str:
    """Put the content, which is HTML, into a complete page."""
    image = f'<img src="{escape(logo)}" alt="LXI">' if logo else ""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title>
<style>{_STYLE}</style>
</head>
<body>
<header><h1>{escape(heading)}</h1>{image}</header>
<main>
{content}</main>
</body>
</html>
"""
