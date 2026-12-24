"""The units that can be converted into each other, such as W and DBM."""

from decimal import Decimal

_PI = Decimal("3.141592653589793238462643383")
# The quantity, and what to add to a number and then to multiply it with, to compare it with the
# numbers in the other units. The factors are chosen so that this is exact.
_LINEAR_UNITS = {
    "W": ("POWer", Decimal(0), Decimal(1)),
    "V": ("VOLTage", Decimal(0), Decimal(1)),
    "A": ("CURRent", Decimal(0), Decimal(1)),
    "K": ("TEMPerature", Decimal(0), Decimal(9)),
    "CEL": ("TEMPerature", Decimal("273.15"), Decimal(9)),
    "FAR": ("TEMPerature", Decimal("459.67"), Decimal(5)),
    "RAD": ("ANGLe", Decimal(0), Decimal(180)),
    "DEG": ("ANGLe", Decimal(0), _PI),
    "S": ("TIME", Decimal(0), Decimal(1)),
    "MIN": ("TIME", Decimal(0), Decimal(60)),
    "HR": ("TIME", Decimal(0), Decimal(3600)),
}
# The quantity, the value of 0 dB, and the factor: 10 for a power, 20 for an amplitude
_LOGARITHMIC_UNITS = {
    "DBM": ("POWer", Decimal("1E-3"), 10),
    "DBW": ("POWer", Decimal(1), 10),
    "DBUW": ("POWer", Decimal("1E-6"), 10),
    "DBV": ("VOLTage", Decimal(1), 20),
    "DBMV": ("VOLTage", Decimal("1E-3"), 20),
    "DBUV": ("VOLTage", Decimal("1E-6"), 20),
    "DBA": ("CURRent", Decimal(1), 20),
    "DBMA": ("CURRent", Decimal("1E-3"), 20),
    "DBUA": ("CURRent", Decimal("1E-6"), 20),
}
_QUANTITIES = {unit: row[0] for unit, row in (_LINEAR_UNITS | _LOGARITHMIC_UNITS).items()}
# With the impedance, these can be converted into each other too
_ELECTRICAL_QUANTITIES = ("POWer", "VOLTage")
LOGARITHMIC_UNITS = frozenset(_LOGARITHMIC_UNITS)


def normalize_unit(unit: str) -> str:
    """Return the unit in upper case. IEEE 488.2 has two names for the unit dBm."""
    return unit.upper().replace("DBMW", "DBM")


def find_quantity(unit: str) -> str | None:
    """Return the name of the quantity, or None if the unit can't be converted into others."""
    return _QUANTITIES.get(unit)


def find_related_quantities(quantity: str, impedance: float | None = None) -> tuple[str, ...]:
    """Return this quantity, and then the one that it can be converted into, if there is one."""
    if impedance is None or quantity not in _ELECTRICAL_QUANTITIES:
        return (quantity,)
    return quantity, *(other for other in _ELECTRICAL_QUANTITIES if other != quantity)


def find_related_units(unit: str, impedance: float | None = None) -> list[str]:
    """Return all units that this one can be converted into. It is the first one itself."""
    quantity = find_quantity(unit)
    if quantity is None:
        return [unit]
    names = [
        name
        for related_quantity in find_related_quantities(quantity, impedance)
        for name in _QUANTITIES
        if _QUANTITIES[name] == related_quantity
    ]
    return list(dict.fromkeys([unit, *names]))


def convert(number: Decimal, unit: str, target: str, impedance: float | None = None) -> Decimal:
    """Convert the number between two related units.

    In a logarithmic unit, 0 W is minus infinity, and a number below 0 is not a number. That is
    also so between power and voltage, which need the impedance in ohm.
    """
    number = _convert_to_base(number, unit)
    if impedance is not None and find_quantity(unit) != find_quantity(target):
        if number < 0:
            return Decimal("NaN")
        resistance = Decimal(str(impedance))
        is_power = find_quantity(unit) == "POWer"
        number = (number * resistance).sqrt() if is_power else number**2 / resistance
    return _convert_from_base(number, target)


def _convert_to_base(number: Decimal, unit: str) -> Decimal:
    if unit in _LOGARITHMIC_UNITS:
        _, reference, factor = _LOGARITHMIC_UNITS[unit]
        return reference * 10 ** (number / factor)
    _, offset, multiplier = _LINEAR_UNITS[unit]
    return (number + offset) * multiplier


def _convert_from_base(number: Decimal, target: str) -> Decimal:
    if target in _LOGARITHMIC_UNITS:
        _, reference, factor = _LOGARITHMIC_UNITS[target]
        return factor * (number / reference).log10() if number >= 0 else Decimal("NaN")
    _, offset, multiplier = _LINEAR_UNITS[target]
    return number / multiplier - offset
