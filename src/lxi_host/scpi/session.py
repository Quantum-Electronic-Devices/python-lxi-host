"""The connection of one client to an instrument."""

import logging
from typing import Any

from .errors import ErrorQueue, ScpiError
from .formats import NumberFormat
from .instrument import Command, Context, Instrument
from .macros import Macros
from .parameters import ArbitraryText, Number, Parameter, format_value
from .parser import Unit, parse
from .status import Status
from .units import Units

_logger = logging.getLogger(__name__)


class Session:
    """Runs the messages of one client. Each client has its own errors and status registers.

    The network server sets the user once the client has logged in.
    """

    def __init__(self, instrument: Instrument, user: str | None = None) -> None:
        self.instrument = instrument
        self.user = user
        self.format: NumberFormat = NumberFormat()
        self.units: Units = Units(instrument.default_units, instrument.local_units)
        self.status: Status = Status(
            instrument.operation, instrument.questionable, instrument.registers
        )
        self.macros: Macros = Macros()
        self._clears = 0

    @property
    def errors(self) -> ErrorQueue:
        """The errors that the client has not read yet."""
        return self.status.errors

    def close(self) -> None:
        """Release what the client has locked. A server calls it at the end of the connection."""
        if self.instrument.lock_owner is self.status:
            self.instrument.lock_owner = None

    def device_clear(self) -> None:
        """Drop the message that is running (IEEE 488.2, chapter 5.8).

        The command that is running ends normally, but the commands after it are not started, and
        there is no answer. Errors and settings are kept.
        """
        self._clears += 1
        self.status.pending.device_clear()

    async def execute(self, message: str) -> str | None:
        """Run the commands of a message in order. Return the answers, or None if there are none.

        After a command that can't be understood, the rest of the message is ignored. After one
        that can't be carried out, the message continues. IEEE 488.2 allows both.
        """
        answers: list[str] = []
        clears = self._clears
        try:
            for unit in self.macros.expand(parse(message)):
                if self._clears != clears:
                    return None
                try:
                    if unit.is_query and answers and isinstance(answers[-1], ArbitraryText):
                        raise ScpiError(-440)
                    answer = await self._run(unit)
                except ScpiError as error:
                    if error.is_command_error:
                        raise
                    self.errors.push(error)
                else:
                    self.status.update()
                    if answer is not None:
                        answers.append(answer)
        except ScpiError as error:
            self.errors.push(error)
        return ";".join(answers) if answers and self._clears == clears else None

    async def _run(self, unit: Unit) -> str | None:
        command, suffixes = self.instrument.find(unit.header)
        if self.instrument.lock_owner not in (None, self.status) and not command.ignores_lock:
            raise ScpiError(-203, "another client has locked the instrument")
        self.instrument.check_access(command, self.status)
        units = self.units.find_part(unit.header, self.instrument.impedance)
        if command.is_query and unit.parameters and not command.parameters:
            limits = self.instrument.find_limits(unit.header, unit.parameters)
            setting = self.instrument.find_setting(unit.header)
            return format_value(units.convert_answer(limits, setting))
        context = Context(
            self.instrument, self.user, self.status, suffixes, self.format, self.macros, units
        )
        parameters = unit.parameters
        direction = parameters[0].upper() if len(parameters) == 1 else ""
        if command.step and direction in ("UP", "DOWN"):
            query, _ = self.instrument.find(unit.header + "?")
            value = Number().parse(str(await _call(query, context, [])))
            parameters = [format_value(command.step.move(value, direction == "UP"))]
            units = Units()
        values = command.parse(parameters, self.format, units)
        if command.pattern == "*RST":
            self.status.reset()
            self.format.reset()
            self.macros.is_enabled = False
            for reset in self.instrument.reset_functions:
                await reset()
            self.units.reset()
        if command.is_background:
            self.status.pending.start(self._run_in_background(command, context, values))
            return None
        setting = self.instrument.find_setting(unit.header) if command.is_query else ()
        return await _call(command, context, values, setting)

    async def _run_in_background(
        self, command: Command, context: Context, values: list[Any]
    ) -> None:
        try:
            await _call(command, context, values)
        except ScpiError as error:
            self.errors.push(error)


async def _call(
    command: Command, context: Context, values: list[Any], setting: tuple[Parameter, ...] = ()
) -> str | None:
    """Return the answer of a query, or None. All errors become a ScpiError.

    The numbers of the answer are in the units of the client if the parameters of the setting that
    it belongs to are given.
    """
    try:
        result = await command.handler(context, *values)
        if not command.is_query:
            return None
        answer = format_value(context.units.convert_answer(result, setting))
        return ArbitraryText(answer) if isinstance(result, ArbitraryText) else answer
    except ScpiError:
        raise
    except Exception as error:
        # The client must not see internals, and one bad command must not end the connection.
        _logger.exception("The command %s failed", command.pattern)
        raise ScpiError(-300, command.pattern) from error
