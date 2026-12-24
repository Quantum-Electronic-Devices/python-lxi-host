"""A VXI-11 server (TCP/IP Instrument Protocol 1.0)."""

import asyncio
import logging
import secrets
import weakref
from collections.abc import Mapping
from enum import IntEnum
from typing import override

from .._server import Host, StreamServer
from ..hislip.lock import InstrumentLock
from ..scpi import Instrument, Session
from . import port_mapper
from .interrupt import InterruptChannel
from .link import DeviceError, ErrorCode, Flag, Link
from .port_mapper import PortMapper
from .rpc import (
    AcceptStatus,
    Arguments,
    Call,
    MalformedError,
    RpcError,
    RpcServer,
    pack_opaque,
    pack_record,
    pack_unsigned,
    read_record,
)

_CORE_PROGRAM = 0x0607AF
_ABORT_PROGRAM = 0x0607B0
_VERSION = 1
_ABORT = 1

# The most data that a client can send with one call. A message can have several parts.
_MAX_DATA_LENGTH = 65536
_MAX_ARGUMENTS_LENGTH = 1024
_MAX_QUEUED_CALLS = 16
_MAX_HANDLE_LENGTH = 40

_logger = logging.getLogger(__name__)


class _Procedure(IntEnum):
    NULL = 0
    CREATE_LINK = 10
    WRITE = 11
    READ = 12
    READ_STATUS_BYTE = 13
    TRIGGER = 14
    CLEAR = 15
    REMOTE = 16
    LOCAL = 17
    LOCK = 18
    UNLOCK = 19
    ENABLE_SERVICE_REQUEST = 20
    DO_COMMAND = 22
    DESTROY_LINK = 23
    CREATE_INTERRUPT_CHANNEL = 25
    DESTROY_INTERRUPT_CHANNEL = 26


# What follows the error code if a call fails, where that is not nothing
_EMPTY_RESULTS = {
    _Procedure.CREATE_LINK: pack_unsigned(0, 0, 0),
    _Procedure.WRITE: pack_unsigned(0),
    _Procedure.READ: pack_unsigned(0) + pack_opaque(b""),
    _Procedure.READ_STATUS_BYTE: pack_unsigned(0),
    _Procedure.DO_COMMAND: pack_opaque(b""),
}


class Vxi11Server(StreamServer):
    """Lets clients send commands to one or more instruments with VXI-11.

    The keys are the device names in lower case, such as inst0 for the VISA address
    TCPIP::192.168.1.2::inst0::INSTR. A client that gives none gets the first instrument. The server
    looks an instrument up when a client connects, so the mapping can change at any time.

    There is no login, so context.user is always None.
    """

    def __init__(
        self,
        instruments: Mapping[str, Instrument],
        host: Host = None,
        port: int = 0,
        *,
        abort_port: int = 0,
        port_mapper_port: int | None = port_mapper.DEFAULT_PORT,
        max_message_length: int = 1 << 20,
        max_links: int = 64,
    ) -> None:
        """The host can be several addresses. Without one, the server listens on all interfaces.
        Port 0 picks a free port.

        The clients find the port with the port mapper. None starts no port mapper, and is for
        clients that know the port. Clients can only search for devices if there is no host.
        """
        super().__init__(host, port)
        self._instruments = instruments
        self._max_message_length = max_message_length
        self._max_links = max_links
        self._links: dict[int, Link] = {}
        self._locks: weakref.WeakKeyDictionary[Instrument, InstrumentLock] = (
            weakref.WeakKeyDictionary()
        )
        self._abort_server = _AbortServer(self._links, host, abort_port)
        self._programs: dict[tuple[int, int], int] = {}
        self._port_mapper = (
            None if port_mapper_port is None else PortMapper(self._programs, host, port_mapper_port)
        )

    @property
    def abort_port(self) -> int:
        return self._abort_server.port

    @property
    def port_mapper(self) -> PortMapper | None:
        return self._port_mapper

    @override
    async def start(self) -> None:
        """Start to listen. Raises an OSError if one of the ports is in use or not allowed."""
        await super().start()
        try:
            await self._abort_server.start()
            self._programs[_CORE_PROGRAM, _VERSION] = self.port
            if self._port_mapper is not None:
                await self._port_mapper.start()
        except BaseException:
            await self.close()
            raise

    @override
    async def close(self) -> None:
        if self._port_mapper is not None:
            await self._port_mapper.close()
        await self._abort_server.close()
        await super().close()

    @override
    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        async with asyncio.TaskGroup() as tasks:
            await _Client(self, tasks, reader, writer).serve()

    def create_link(self, name: str, tasks: asyncio.TaskGroup) -> tuple[int, Link]:
        instrument = self._instruments.get(name.lower() or next(iter(self._instruments), ""))
        if instrument is None:
            raise DeviceError(ErrorCode.NOT_ACCESSIBLE)
        if len(self._links) >= self._max_links:
            raise DeviceError(ErrorCode.OUT_OF_RESOURCES)
        # Not easy to guess, because anyone who knows it can abort the calls of the client
        link_id = secrets.randbelow(1 << 31)
        while link_id in self._links:
            link_id = secrets.randbelow(1 << 31)
        lock = self._locks.setdefault(instrument, InstrumentLock())
        link = Link(Session(instrument), lock, tasks, self._max_message_length)
        self._links[link_id] = link
        return link_id, link

    def remove_link(self, link_id: int) -> None:
        self._links.pop(link_id).release()


class _AbortServer(RpcServer):
    """Ends calls that are waiting. The client opens a second connection for it."""

    program = _ABORT_PROGRAM
    version = _VERSION

    def __init__(self, links: Mapping[int, Link], host: Host, port: int) -> None:
        super().__init__(host, port)
        self._links = links

    @override
    def run(self, procedure: int, arguments: Arguments) -> bytes:
        if procedure == _Procedure.NULL:
            return b""
        if procedure != _ABORT:
            raise RpcError(AcceptStatus.PROCEDURE_UNAVAILABLE)
        link = self._links.get(arguments.signed())
        if link is None:
            return pack_unsigned(ErrorCode.INVALID_LINK)
        link.abort()
        return pack_unsigned(0)


class _Client:
    """The connection of a client. It can have links to several instruments.

    Its calls run one after the other. A task of its own reads them, so that the server notices when
    the client is gone while a call is waiting.
    """

    def __init__(
        self,
        server: Vxi11Server,
        tasks: asyncio.TaskGroup,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        self._server = server
        self._tasks = tasks
        self._reader = reader
        self._writer = writer
        self._links: dict[int, Link] = {}
        self._is_closed = False
        self._interrupts: InterruptChannel | None = None
        self._queue: asyncio.Queue[Call] = asyncio.Queue(_MAX_QUEUED_CALLS)

    async def serve(self) -> None:
        self._tasks.create_task(self._read())
        try:
            await self._run_calls()
        finally:
            for link_id in list(self._links):
                self._destroy_link(link_id)
            if self._interrupts is not None:
                self._interrupts.close()

    async def _run_calls(self) -> None:
        while True:
            try:
                call = await self._queue.get()
            except asyncio.QueueShutDown:
                # The connection has ended
                return
            try:
                call.check(_CORE_PROGRAM, _VERSION)
                reply = call.reply(await self._run(call.procedure, call.arguments))
            except RpcError as error:
                reply = call.reply(error.details, error.status)
            try:
                self._writer.write(pack_record(reply))
                await self._writer.drain()
            except OSError:
                # The client is gone. What it sent before is still carried out.
                pass

    async def _read(self) -> None:
        try:
            while True:
                record = await read_record(self._reader, _MAX_DATA_LENGTH + _MAX_ARGUMENTS_LENGTH)
                if record is None:
                    break
                await self._queue.put(Call.from_bytes(record))
        except (OSError, MalformedError) as error:
            _logger.info("Lost the connection to a client: %s", error)
        self._is_closed = True
        for link in self._links.values():
            link.note_disconnection()
        self._queue.shutdown()

    async def _run(self, procedure: int, arguments: Arguments) -> bytes:
        if procedure == _Procedure.NULL:
            return b""
        try:
            return pack_unsigned(0) + await self._run_procedure(procedure, arguments)
        except DeviceError as error:
            return pack_unsigned(error.code) + _EMPTY_RESULTS.get(_Procedure(procedure), b"")

    async def _run_procedure(self, procedure: int, arguments: Arguments) -> bytes:
        match procedure:
            case _Procedure.CREATE_LINK:
                return await self._create_link(arguments)
            case _Procedure.WRITE:
                link = self._find_link(arguments)
                io_timeout, lock_timeout, flags = (arguments.unsigned() for _ in range(3))
                data = arguments.opaque()
                await link.write(flags, io_timeout, lock_timeout, data)
                return pack_unsigned(len(data))
            case _Procedure.READ:
                link = self._find_link(arguments)
                size, io_timeout, lock_timeout, flags, termination = (
                    arguments.unsigned() for _ in range(5)
                )
                reason, data = await link.read(flags, io_timeout, lock_timeout, size, termination)
                return pack_unsigned(reason) + pack_opaque(data)
            case (
                _Procedure.READ_STATUS_BYTE
                | _Procedure.TRIGGER
                | _Procedure.CLEAR
                | _Procedure.REMOTE
                | _Procedure.LOCAL
            ):
                link = self._find_link(arguments)
                flags, lock_timeout, io_timeout = (arguments.unsigned() for _ in range(3))
                return await _run_simple(procedure, link, flags, lock_timeout, io_timeout)
            case _Procedure.LOCK:
                link = self._find_link(arguments)
                await link.lock(arguments.unsigned(), arguments.unsigned())
                return b""
            case _Procedure.UNLOCK:
                self._find_link(arguments).unlock()
                return b""
            case _Procedure.DESTROY_LINK:
                link_id = arguments.signed()
                if link_id not in self._links:
                    raise DeviceError(ErrorCode.INVALID_LINK)
                self._destroy_link(link_id)
                return b""
            case _Procedure.ENABLE_SERVICE_REQUEST:
                self._enable_service_requests(arguments)
                return b""
            case _Procedure.CREATE_INTERRUPT_CHANNEL:
                if self._interrupts is not None:
                    raise DeviceError(ErrorCode.CHANNEL_EXISTS)
                host = self._writer.get_extra_info("peername")[0]
                self._interrupts = await InterruptChannel.open(host, arguments)
                return b""
            case _Procedure.DESTROY_INTERRUPT_CHANNEL:
                if self._interrupts is None:
                    raise DeviceError(ErrorCode.NO_CHANNEL)
                self._interrupts.close()
                self._interrupts = None
                return b""
            case _Procedure.DO_COMMAND:
                # Only for gateways to other devices
                raise DeviceError(ErrorCode.NOT_SUPPORTED)
        raise RpcError(AcceptStatus.PROCEDURE_UNAVAILABLE)

    def _find_link(self, arguments: Arguments) -> Link:
        # Only the links of this connection
        link = self._links.get(arguments.signed())
        if link is None:
            raise DeviceError(ErrorCode.INVALID_LINK)
        return link

    def _enable_service_requests(self, arguments: Arguments) -> None:
        link = self._find_link(arguments)
        is_enabled = arguments.boolean()
        handle = arguments.opaque()
        if len(handle) > _MAX_HANDLE_LENGTH:
            raise DeviceError(ErrorCode.INVALID_PARAMETER)

        def notify() -> None:
            # The client can open the channel later, or close it
            if self._interrupts is not None:
                self._interrupts.request_service(handle)

        link.enable_service_requests(notify if is_enabled else None)

    async def _create_link(self, arguments: Arguments) -> bytes:
        # The number that the client gives itself is of no use here
        arguments.signed()
        wants_lock = arguments.boolean()
        lock_timeout = arguments.unsigned()
        name = arguments.opaque().decode("latin-1")
        link_id, link = self._server.create_link(name, self._tasks)
        self._links[link_id] = link
        if self._is_closed:
            link.note_disconnection()
        if wants_lock:
            try:
                await link.lock(Flag.WAIT_FOR_LOCK, lock_timeout)
            except DeviceError:
                self._destroy_link(link_id)
                raise
        return pack_unsigned(link_id, self._server.abort_port, _MAX_DATA_LENGTH)

    def _destroy_link(self, link_id: int) -> None:
        task = self._tasks.create_task(self._links.pop(link_id).finish())
        # Also if the server closes, which cancels the task
        task.add_done_callback(lambda _: self._server.remove_link(link_id))


async def _run_simple(
    procedure: int, link: Link, flags: int, lock_timeout: int, io_timeout: int
) -> bytes:
    match procedure:
        case _Procedure.READ_STATUS_BYTE:
            return pack_unsigned(await link.read_status_byte(flags, lock_timeout))
        case _Procedure.TRIGGER:
            await link.trigger(flags, io_timeout, lock_timeout)
        case _Procedure.CLEAR:
            await link.clear(flags, lock_timeout)
        case _:
            await link.check_access(flags, lock_timeout)
    return b""
