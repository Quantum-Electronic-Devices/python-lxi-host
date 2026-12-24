"""Several logical instruments in one device, such as the channels of a power supply.

See SCPI-99, chapter 12.
"""

import weakref
from collections.abc import Sequence

from .errors import ScpiError
from .instrument import Context, Instrument
from .parameters import Name, Number
from .status import Status

_MAX_NAMES = 100


class LogicalInstruments:
    """Lets clients select one of several logical instruments with INSTrument:SELect.

    The commands after it are for the selected one, so the functions of the program have to ask
    get_selected(). Each client has its own selection. At the start and after *RST, it is the first
    instrument.
    """

    def __init__(self, instrument: Instrument, names: Sequence[str]) -> None:
        """The names of the logical instruments. The first one has the number 1."""
        self._numbers = {Name().parse(name): number for number, name in enumerate(names, 1)}
        if not names or len(self._numbers) < len(names):
            raise ValueError("Each logical instrument needs its own name")
        self._count = len(names)
        self._selected: weakref.WeakKeyDictionary[Status, str] = weakref.WeakKeyDictionary()
        self._first_name = next(iter(self._numbers))
        instrument.reset_functions.append(self._reset)
        self._add_selection_commands(instrument)
        self._add_name_commands(instrument)

    def get_selected(self, context: Context) -> int:
        """Return the number of the logical instrument that the client has selected."""
        return self._numbers[self._get_name(context)]

    def _get_name(self, context: Context) -> str:
        return self._selected.get(context.status, self._first_name)

    async def _reset(self) -> None:
        self._selected.clear()

    def _find(self, name: str) -> int:
        if name not in self._numbers:
            raise ScpiError(-292, name)
        return self._numbers[name]

    def _add_selection_commands(self, instrument: Instrument) -> None:
        number_parameter = Number(minimum=1, maximum=self._count)

        @instrument.command("INSTrument[:SELect]", Name(), ignores_lock=True)
        async def select(context: Context, name: str) -> None:
            self._find(name)
            self._selected[context.status] = name

        @instrument.command("INSTrument[:SELect]?")
        async def get_name(context: Context) -> str:
            return self._get_name(context)

        @instrument.command("INSTrument:NSELect", number_parameter, ignores_lock=True)
        async def select_number(context: Context, number: float) -> None:
            self._selected[context.status] = list(self._numbers)[round(number) - 1]

        @instrument.command("INSTrument:NSELect?")
        async def get_number(context: Context) -> int:
            return self.get_selected(context)

    def _add_name_commands(self, instrument: Instrument) -> None:
        @instrument.command("INSTrument:CATalog?")
        async def catalog(context: Context) -> list[str]:
            return [f'"{name}"' for name in self._numbers]

        @instrument.command("INSTrument:CATalog:FULL?")
        async def full_catalog(context: Context) -> list[str | int]:
            return [
                item for name, number in self._numbers.items() for item in (f'"{name}"', number)
            ]

        @instrument.command(
            "INSTrument:DEFine[:NAME]", Name(), Number(minimum=1, maximum=self._count)
        )
        async def define(context: Context, name: str, number: float) -> None:
            if name in self._get_own_names():
                raise ScpiError(-293, name)
            if name not in self._numbers and len(self._numbers) >= self._count + _MAX_NAMES:
                raise ScpiError(-291, f"there are already {_MAX_NAMES} names")
            self._numbers[name] = round(number)

        @instrument.command("INSTrument:DEFine[:NAME]?", Name())
        async def get_number(context: Context, name: str) -> int:
            return self._find(name)

        @instrument.command("INSTrument:DELete[:NAME]", Name())
        async def delete(context: Context, name: str) -> None:
            self._find(name)
            if name in self._get_own_names() or name in self._selected.values():
                raise ScpiError(-221, f"{name} is in use")
            del self._numbers[name]

        @instrument.command("INSTrument:DELete:ALL")
        async def delete_all(context: Context) -> None:
            kept = {*self._get_own_names(), *self._selected.values()}
            for name in self._numbers.keys() - kept:
                del self._numbers[name]

    def _get_own_names(self) -> list[str]:
        """Return the names from the program. They are always the first ones."""
        return list(self._numbers)[: self._count]
