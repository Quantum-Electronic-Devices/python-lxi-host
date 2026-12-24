"""The page for events, trigger bus and clock (LXI Device Specification 1.6.2, chapter 9.6)."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from ..ptp import ClockStatus
from .fields import checkbox, entry, notice, table

SYNC_PATH = "/sync"

_NUMBER = re.compile(r"[0-9]{1,3}", re.ASCII)
_MAX_LXI_DOMAIN = 255
_MAX_CLOCK_DOMAIN = 127
_BUS_CHANNELS = 8


@dataclass(frozen=True)
class SyncSettings:
    """What people can change on the page."""

    lxi_domain: int | None = None
    """From 0 to 255. The device only responds to events of the same domain. None if it has no
    events."""
    wired_or_bias: Sequence[bool] | None = None
    """For the channels LXI0 to LXI7 of the trigger bus, or None if the device has none. LXI wants
    all of them to be False at the factory."""
    clock_domain: int | None = None
    """The domain of IEEE 1588, from 0 to 127. None if the device can't change it."""
    is_clock_ipv6: bool | None = None
    """True if IEEE 1588 uses IPv6 instead of IPv4. None if the device only has one of them."""

    def __post_init__(self) -> None:
        if self.wired_or_bias is not None and len(self.wired_or_bias) != _BUS_CHANNELS:
            raise ValueError(f"The trigger bus has {_BUS_CHANNELS} channels")


class SyncConfiguration(Protocol):
    """Reads and changes the settings of the device."""

    async def read(self) -> SyncSettings:
        """Return the settings that are in use."""
        ...

    async def apply(self, settings: SyncSettings) -> None:
        """Store and use new settings."""
        ...


def parse_sync_settings(
    form: Mapping[str, str], current: SyncSettings
) -> tuple[SyncSettings, list[str]]:
    """Return the settings of the form, and a text for each mistake in them."""
    mistakes: list[str] = []
    lxi_domain = _parse_domain(form, "lxi_domain", current.lxi_domain, _MAX_LXI_DOMAIN)
    if lxi_domain is None and current.lxi_domain is not None:
        mistakes.append(f"The LXI domain must be a number from 0 to {_MAX_LXI_DOMAIN}.")
        lxi_domain = current.lxi_domain
    clock_domain = _parse_domain(form, "clock_domain", current.clock_domain, _MAX_CLOCK_DOMAIN)
    if clock_domain is None and current.clock_domain is not None:
        mistakes.append(f"The IEEE 1588 domain must be a number from 0 to {_MAX_CLOCK_DOMAIN}.")
        clock_domain = current.clock_domain
    settings = SyncSettings(
        lxi_domain=lxi_domain,
        wired_or_bias=(
            None
            if current.wired_or_bias is None
            else [f"bias_{channel}" in form for channel in range(_BUS_CHANNELS)]
        ),
        clock_domain=clock_domain,
        is_clock_ipv6=None if current.is_clock_ipv6 is None else "clock_ipv6" in form,
    )
    return settings, mistakes


def _parse_domain(
    form: Mapping[str, str], name: str, current: int | None, maximum: int
) -> int | None:
    """Return None if the device doesn't have the setting, or if the text is not valid."""
    text = form.get(name, "").strip()
    if current is None or not _NUMBER.fullmatch(text) or int(text) > maximum:
        return None
    return int(text)


def sync_form(
    clock: ClockStatus | None, settings: SyncSettings, mistakes: Sequence[str], *, is_saved: bool
) -> str:
    """The content of the page. Without IEEE 1588, there is no clock."""
    fields = ""
    if settings.lxi_domain is not None:
        value = str(settings.lxi_domain)
        fields += entry("lxi_domain", "LXI Domain", value, "Usually 0") + "\n"
    if settings.clock_domain is not None:
        value = str(settings.clock_domain)
        fields += entry("clock_domain", "IEEE 1588 Domain", value, "Usually 0") + "\n"
    if settings.is_clock_ipv6 is not None:
        fields += checkbox(
            "clock_ipv6", "Use IPv6 instead of IPv4 for IEEE 1588", settings.is_clock_ipv6
        )
    if settings.wired_or_bias is not None:
        channels = "".join(
            checkbox(f"bias_{channel}", f"LXI{channel}", is_enabled)
            for channel, is_enabled in enumerate(settings.wired_or_bias)
        )
        fields += f"<fieldset><legend>Wired-OR Bias</legend>\n{channels}</fieldset>\n"
    status = "" if clock is None else f"<h2>IEEE 1588 Parameters</h2>\n{_clock_table(clock)}"
    return f"""{notice(mistakes, is_saved=is_saved)}<form method="post" action="{SYNC_PATH}">
{fields}<p><button>Save</button> <a href="/lxi">Back to the welcome page</a></p>
</form>
{status}"""


def _clock_table(clock: ClockStatus) -> str:
    variance = "Unavailable" if clock.variance is None else f"{clock.variance:g} ns²"
    return table(
        [
            ("Current grandmaster clock", [clock.grandmaster]),
            ("Parent clock", [clock.parent]),
            ("State", [clock.state]),
            ("Current PTP time", [clock.time_text]),
            ("Current local time", [datetime.now().astimezone().isoformat(" ", "seconds")]),
            ("Current grandmaster traceability to UTC", [clock.traceability]),
            ("Current observed variance of parent clock", [variance]),
            ("Current source of time", [clock.source]),
            ("IEEE 1588 Domain", [str(clock.domain)]),
            ("IEEE 1588 Version", [str(clock.version)]),
        ]
    )
