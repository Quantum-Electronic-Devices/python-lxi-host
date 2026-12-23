"""A HiSLIP server (IVI-6.1)."""

import asyncio
import logging
import secrets
import ssl
import weakref
from collections.abc import Mapping
from pathlib import Path
from typing import NamedTuple, override

from .._server import StreamServer
from .._tls import create_ssl_context, end_point_binding
from ..client_certificates import ClientCertificates
from ..scpi import Instrument, ScpiError, Session
from .channel import Channel
from .lock import InstrumentLock, LockResult, Signal
from .login import Anonymous, External, LoginError, Mechanism, PasswordCheck, Plain
from .messages import (
    ErrorCode,
    FatalErrorCode,
    HislipError,
    Message,
    MessageType,
    read_message,
)
from .scram import MECHANISM, Scram, ScramKeyLookup

DEFAULT_PORT = 4880
# Major and minor version. Version 2.0 adds encryption and login.
PROTOCOL_VERSION = 0x0200
_FIRST_SECURE_VERSION = 0x0200

_FIRST_ID = 0xFFFFFF00
# Stands for the last message before the first one
_BEFORE_FIRST_ID = _FIRST_ID - 2
_HEADER_SIZE = 16
_MAX_ASYNC_PAYLOAD = 1024
_MAX_QUEUED_MESSAGES = 16
_MAX_REMOTE_LOCAL_CODE = 6
# The control codes for the mode in the initialization and in the messages of a device clear
_OVERLAPPED = 1
_ENCRYPTION_IS_REQUIRED = 2
# The control code of AsyncInitializeResponse
_CAN_ENCRYPT = 1
# The control codes of AsyncStartTLSResponse and AsyncEndTLSResponse
_SWITCH_BUSY = 0
_SWITCH_SUCCESS = 1
_SWITCH_ERROR = 3
# What a client may send before a required encryption, and at any time during a switch
_ERRORS = (MessageType.ERROR, MessageType.FATAL_ERROR)
_UNENCRYPTED = (
    *_ERRORS,
    MessageType.ASYNC_MAXIMUM_MESSAGE_SIZE,
    MessageType.ASYNC_START_TLS,
    MessageType.START_TLS,
    MessageType.GET_DESCRIPTORS,
)
# The types of the descriptors
_TLS_VERSIONS = 0
_TLS_INFORMATION = 1
_TLS_LAST_ERROR = 2
# The control codes of AsyncLock
_RELEASE = 0
_REQUEST = 1
_SETUP_TIMEOUT = 10
# Slows down those who try many passwords
_REFUSAL_DELAY = 1
_CLOSE_TIMEOUT = 5

# What a client may send before a required login
_BEFORE_LOGIN = (
    *_UNENCRYPTED,
    MessageType.GET_SASL_MECHANISM_LIST,
    MessageType.AUTHENTICATION_START,
    MessageType.AUTHENTICATION_EXCHANGE,
)

_logger = logging.getLogger(__name__)


class _Security(NamedTuple):
    """What a client can do and has to do to make its connection secure."""

    ssl_context: ssl.SSLContext | None
    requires_encryption: bool
    requires_login: bool
    check_password: PasswordCheck | None
    find_scram_keys: ScramKeyLookup | None
    client_certificates: ClientCertificates | None
    end_point_binding: bytes = b""


class HislipServer(StreamServer):
    """Lets clients send commands to one or more instruments with HiSLIP.

    The keys are the sub-addresses in lower case, such as hislip0 for the VISA address
    TCPIP::192.168.1.2::hislip0::INSTR. A client that gives none gets the first instrument. The
    server looks an instrument up when a client connects, so the mapping can change at any time.
    """

    def __init__(
        self,
        instruments: Mapping[str, Instrument],
        host: str | None = None,
        port: int = DEFAULT_PORT,
        *,
        max_message_length: int = 1 << 20,
        max_clients: int = 64,
        certificate: Path | None = None,
        key: Path | None = None,
        require_encryption: bool = False,
        check_password: PasswordCheck | None = None,
        find_scram_keys: ScramKeyLookup | None = None,
        client_certificates: ClientCertificates | None = None,
        require_login: bool = False,
    ) -> None:
        """Without a host, the server listens on all interfaces. Port 0 picks a free port.

        With a certificate and its private key, which are PEM files, clients can encrypt the
        connection. If encryption is required, clients without it can't do anything.

        With a password check, SCRAM keys or client certificates, clients can log in once the
        connection is encrypted.
        If the login is required, encryption is too. Otherwise, commands of other clients get None
        as the user. With SCRAM, the password never leaves the client.
        """
        super().__init__(host, port)
        if (certificate is None) != (key is None):
            raise ValueError("The certificate and its key belong together")
        if require_encryption and certificate is None:
            raise ValueError("Encryption needs a certificate")
        has_login = any((check_password, find_scram_keys, client_certificates))
        if has_login and certificate is None:
            raise ValueError("A login needs encryption, and with it a certificate")
        if require_login and not has_login:
            raise ValueError("A login needs a password check, SCRAM keys or client certificates")
        self._certificate = certificate
        self._key = key
        self._security = _Security(
            None,
            require_encryption or require_login,
            require_login,
            check_password,
            find_scram_keys,
            client_certificates,
        )
        self._instruments = instruments
        self._max_message_length = max_message_length
        self._max_clients = max_clients
        self._clients: dict[int, _Client] = {}
        self._locks: weakref.WeakKeyDictionary[Instrument, InstrumentLock] = (
            weakref.WeakKeyDictionary()
        )

    @override
    async def start(self) -> None:
        """Start to listen. Raises an OSError if the port is in use or a file can't be read."""
        if self._certificate is not None:
            self.reload_certificate()
        await super().start()

    def reload_certificate(self) -> None:
        """Read all certificate files again, and use them for clients that connect from now on.

        Raises an OSError if this is not possible. Then the server keeps the old certificate.
        """
        if self._certificate is None or self._key is None:
            raise RuntimeError("The server has no certificate")
        context = create_ssl_context(self._certificate, self._key)
        if (client_certificates := self._security.client_certificates) is not None:
            # There are other ways to log in, so this one is never required
            client_certificates.add_to(context, are_required=False)
        self._security = self._security._replace(
            ssl_context=context,
            end_point_binding=end_point_binding(self._certificate),
        )

    @override
    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        channel = Channel(reader, writer)
        # A client opens two connections: first the synchronous channel for the commands and
        # answers, then the asynchronous one for everything that must not wait for them.
        try:
            async with asyncio.timeout(_SETUP_TIMEOUT):
                message = await read_message(channel, _MAX_ASYNC_PAYLOAD)
            if message is None:
                return
            if message.type is MessageType.INITIALIZE:
                await self._serve_synchronous(message, channel)
            elif message.type is MessageType.ASYNC_INITIALIZE:
                client = self._clients.get(message.parameter)
                if client is None or client.is_complete:
                    raise HislipError(
                        FatalErrorCode.INVALID_INITIALIZATION, "There is no such session"
                    )
                await client.serve_asynchronous(channel)
            else:
                raise HislipError(
                    FatalErrorCode.INVALID_INITIALIZATION, "The first message must be Initialize"
                )
        except HislipError as error:
            channel.write(bytes(error.reply))
        except (TimeoutError, asyncio.IncompleteReadError):
            _logger.info("A client did not complete its first message")
        finally:
            channel.close()

    async def _serve_synchronous(self, message: Message, channel: Channel) -> None:
        name = message.payload.decode("latin-1").lower()
        instrument = self._instruments.get(name or next(iter(self._instruments), ""))
        if instrument is None:
            raise HislipError(
                FatalErrorCode.INVALID_INITIALIZATION, f"There is no instrument {name}"
            )
        if len(self._clients) >= self._max_clients:
            raise HislipError(FatalErrorCode.TOO_MANY_CLIENTS, "Too many clients")
        version = min(message.parameter >> 16, PROTOCOL_VERSION)
        security = self._security
        if version < _FIRST_SECURE_VERSION:
            security = security._replace(ssl_context=None)
        if security.requires_encryption and security.ssl_context is None:
            raise HislipError(
                FatalErrorCode.SECURE_CONNECTION_FAILED,
                "Encryption is required, and needs HiSLIP 2.0",
            )
        session_id = secrets.randbelow(1 << 16)
        while session_id in self._clients:
            session_id = secrets.randbelow(1 << 16)
        lock = self._locks.setdefault(instrument, InstrumentLock())
        client = _Client(Session(instrument), lock, channel, self._max_message_length, security)
        self._clients[session_id] = client
        try:
            response = Message(
                MessageType.INITIALIZE_RESPONSE, client.mode, version << 16 | session_id
            )
            channel.write(bytes(response))
            await client.serve_synchronous()
        finally:
            del self._clients[session_id]


class _Entry(NamedTuple):
    """A message that waits for its turn."""

    clears: int
    """The number of device clears before it. The next device clear makes it obsolete."""
    message: Message
    is_incomplete: bool = False
    """True if the payload was too large and is lost."""


class _Client:
    """The two channels of one client.

    One task reads the synchronous channel and puts the messages into a queue. A second one runs
    them. The asynchronous channel has a task of its own, so it answers while a command runs.
    """

    def __init__(
        self,
        session: Session,
        lock: InstrumentLock,
        channel: Channel,
        max_message_length: int,
        security: _Security,
    ) -> None:
        self._session = session
        self._status = session.status
        self._status.on_service_request = self._request_service
        self._lock = lock
        self._synchronous = channel
        self._asynchronous: Channel | None = None
        self._max_message_length = max_message_length
        self._max_answer_payload = max_message_length

        # None marks the end of the connection
        self._queue: asyncio.Queue[_Entry | None] = asyncio.Queue(_MAX_QUEUED_MESSAGES)
        self._interrupting: _Entry | None = None
        self._clears = 0
        self._is_clearing = False
        self._last_id: int | None = None
        self._last_answer_id = _BEFORE_FIRST_ID
        self._is_closed = False

        self._security = security
        # The message that must come next on the synchronous channel to switch the encryption
        self._expected_switch: MessageType | None = None
        self._last_tls_error = ""
        # The login that is not finished
        self._login: Mechanism | None = None
        self._is_logged_in = False

        # In the synchronized mode, a client reads each answer before it sends the next message. In
        # the overlapped mode, it can send several and read the answers later. The client chooses
        # the mode with a device clear.
        self._is_overlapped = False
        self._next_answer_id = _FIRST_ID

        # The lock request that waits for its answer
        self._lock_task: asyncio.Task[None] | None = None
        self._lock_request: Message | None = None
        self._completed_id: int | None = None
        self._progress = Signal()

    @property
    def is_complete(self) -> bool:
        """True once the client has opened the asynchronous channel."""
        return self._asynchronous is not None

    @property
    def mode(self) -> int:
        """The control code that tells the client how the connection works."""
        mode = _OVERLAPPED if self._is_overlapped else 0
        return mode | _ENCRYPTION_IS_REQUIRED if self._security.requires_encryption else mode

    async def serve_synchronous(self) -> None:
        """Run until the client closes the connection and all its commands have ended."""
        runner = asyncio.create_task(self._run_messages())
        setup_timer = asyncio.get_running_loop().call_later(_SETUP_TIMEOUT, self._check_setup)
        try:
            await self._read_synchronous()
            self._is_closed = True
            self._lock.signal.notify()
            await self._queue.put(None)
            await runner
        finally:
            setup_timer.cancel()
            runner.cancel()
            await asyncio.gather(runner, return_exceptions=True)
            if self._lock_task is not None:
                self._lock_task.cancel()
                await asyncio.gather(self._lock_task, return_exceptions=True)
            while self._lock.is_held_by(self):
                self._lock.release(self)
            if self._asynchronous is not None:
                self._asynchronous.close()

    def _check_setup(self) -> None:
        if not self.is_complete:
            self._synchronous.abort()

    async def _read_synchronous(self) -> None:
        while True:
            try:
                message = await read_message(self._synchronous, self._max_message_length)
                if message is None:
                    return
                await self._receive(message)
            except HislipError as error:
                await self._send(self._synchronous, error.reply)
                if error.is_fatal:
                    await self._send(self._asynchronous, error.reply)
                    return
                if (
                    error.type_number in (MessageType.DATA, MessageType.DATA_END)
                    and not self._is_clearing
                ):
                    # Without this part, the program message could mean something else
                    message = Message(MessageType(error.type_number))
                    await self._queue.put(_Entry(self._clears, message, is_incomplete=True))
            except (OSError, asyncio.IncompleteReadError) as error:
                _logger.info("Lost the connection to a client: %s", error)
                return

    async def _receive(self, message: Message) -> None:
        if not self.is_complete:
            raise HislipError(
                FatalErrorCode.CHANNELS_NOT_ESTABLISHED, "The asynchronous channel is missing"
            )
        self._check_access(self._synchronous, message)
        if self._expected_switch and message.type not in (self._expected_switch, *_ERRORS):
            raise HislipError(
                FatalErrorCode.SECURE_CONNECTION_FAILED,
                f"{self._expected_switch.name} must come before {message.type.name}",
            )
        match message.type:
            case MessageType.DATA | MessageType.DATA_END | MessageType.TRIGGER:
                if self._is_clearing:
                    return
                self._last_id = message.parameter
                if not self._is_overlapped:
                    if self._status.message_available and not message.control_code & 1:
                        # The client did not wait for the answer, and drops it by itself
                        self._session.errors.push(ScpiError(-410))
                    self._status.message_available = False
            case MessageType.DEVICE_CLEAR_COMPLETE:
                self._is_clearing = False
                self._last_id = None
                self._is_overlapped = bool(message.control_code & _OVERLAPPED)
                self._next_answer_id = _FIRST_ID
            case MessageType.START_TLS if self._expected_switch and self._security.ssl_context:
                self._expected_switch = None
                await self._synchronous.start_tls(self._security.ssl_context)
                return
            case MessageType.END_TLS if self._expected_switch:
                self._expected_switch = None
                await self._synchronous.end_tls()
                self._log_out()
                return
            case (
                MessageType.GET_SASL_MECHANISM_LIST
                | MessageType.AUTHENTICATION_START
                | MessageType.AUTHENTICATION_EXCHANGE
            ) if self._synchronous.is_encrypted:
                await self._send(self._synchronous, await self._receive_login(message))
                return
            case MessageType.GET_DESCRIPTORS:
                await self._send(self._synchronous, self._describe())
                return
            case _:
                _handle_other(message)
                return
        await self._queue.put(_Entry(self._clears, message))

    def _log_out(self) -> None:
        self._login = None
        self._is_logged_in = False
        self._session.user = None

    async def _receive_login(self, message: Message) -> Message | None:
        """Handle a message of the login, and return the answer to it."""
        if self._is_clearing or self._completed_id != self._last_id:
            raise HislipError(
                FatalErrorCode.SECURE_CONNECTION_FAILED, "The last command is not finished"
            )
        mechanisms: dict[str, Mechanism] = {}
        certificates, tls = self._security.client_certificates, self._synchronous.tls
        if certificates is not None and tls is not None and tls.getpeercert(True) is not None:
            mechanisms["EXTERNAL"] = External(certificates, tls)
        if (find_keys := self._security.find_scram_keys) is not None:
            bindings = {"tls-server-end-point": self._security.end_point_binding}
            if (tls_unique := self._synchronous.tls_unique) is not None:
                bindings["tls-unique"] = tls_unique
            mechanisms[f"{MECHANISM}-PLUS"] = Scram(find_keys, bindings, is_plus=True)
            mechanisms[MECHANISM] = Scram(find_keys, bindings, is_plus=False)
        if self._security.check_password is not None:
            mechanisms["PLAIN"] = Plain(self._security.check_password)
        if not self._security.requires_login:
            mechanisms["ANONYMOUS"] = Anonymous()
        if message.type is MessageType.GET_SASL_MECHANISM_LIST:
            # The best one comes first
            names = " ".join(mechanisms).encode("ascii")
            return Message(MessageType.GET_SASL_MECHANISM_LIST_RESPONSE, payload=names)
        if message.type is MessageType.AUTHENTICATION_START:
            self._log_out()
            self._login = mechanisms.get(message.payload.decode("latin-1"))
            if self._login is None:
                raise HislipError(ErrorCode.AUTHENTICATION_FAILED, "Unknown login mechanism")
            return None
        login, self._login = self._login, None
        if login is None:
            raise HislipError(
                FatalErrorCode.SECURE_CONNECTION_FAILED, "AuthenticationStart must come first"
            )
        try:
            result = await login.answer(message.payload)
        except LoginError as error:
            await asyncio.sleep(_REFUSAL_DELAY)
            text = str(error).encode("ascii")
            return Message(MessageType.AUTHENTICATION_RESULT, 0, payload=text)
        except ValueError as error:
            raise HislipError(
                FatalErrorCode.SECURE_CONNECTION_FAILED, "The login has a wrong format"
            ) from error
        if isinstance(result, bytes):
            self._login = login
            return Message(MessageType.AUTHENTICATION_EXCHANGE, payload=result)
        self._session.user = result.user
        self._is_logged_in = True
        return Message(MessageType.AUTHENTICATION_RESULT, 1, payload=result.data)

    async def _run_messages(self) -> None:
        program = bytearray()
        is_too_long = False
        while (entry := await self._next_entry()) is not None:
            message = entry.message
            if message.type is MessageType.DEVICE_CLEAR_COMPLETE:
                program.clear()
                is_too_long = False
                self._completed_id = None
                self._last_answer_id = _BEFORE_FIRST_ID
                await self._send(
                    self._synchronous, Message(MessageType.DEVICE_CLEAR_ACKNOWLEDGE, self.mode)
                )
                continue
            if not await self._may_run(entry):
                continue
            if message.type is MessageType.TRIGGER:
                await self._run("*TRG", message.parameter)
                self._complete(message.parameter)
                continue
            program += message.payload
            if entry.is_incomplete or len(program) > self._max_message_length:
                is_too_long = True
            if is_too_long:
                program.clear()
            if message.type is MessageType.DATA_END:
                if is_too_long:
                    self._session.errors.push(ScpiError(-363))
                text = program.decode("latin-1")
                program.clear()
                is_too_long = False
                await self._run(text, message.parameter)
            self._complete(message.parameter)

    async def _may_run(self, entry: _Entry) -> bool:
        """Wait while another client has locked the instrument.

        Return False if the message is obsolete, because of a device clear or because the client is
        gone. The one who has the lock would not expect a command from someone who has given up.
        """
        await self._lock.signal.wait_for(
            lambda: (
                not self._lock.is_blocked(self) or self._is_closed or entry.clears != self._clears
            )
        )
        return entry.clears == self._clears and not self._lock.is_blocked(self)

    def _complete(self, message_id: int) -> None:
        self._completed_id = message_id
        self._progress.notify()

    def _is_completed(self, message_id: int) -> bool:
        if self._completed_id is None:
            # Before its first message, a client sends 0xFFFFFEFE, and some send 0
            return message_id in (_BEFORE_FIRST_ID, 0)
        # The numbers start again at 0 after the highest one
        return (self._completed_id - message_id) & 0xFFFFFFFF < 1 << 31

    async def _next_entry(self) -> _Entry | None:
        entry, self._interrupting = self._interrupting, None
        return entry or await self._queue.get()

    async def _run(self, text: str, message_id: int) -> None:
        """Run a program message and send the answer, unless the client does not wait for it."""
        clears = self._clears
        answer = None
        for line in text.split("\n"):
            if not line.strip():
                continue
            if answer is not None:
                self._session.errors.push(ScpiError(-410))
            answer = await self._session.execute(line)
            if self._clears != clears:
                return
            if self._is_overlapped and answer is not None:
                await self._send_answer(answer, message_id)
                answer = None
        if answer is None:
            return
        if not self._queue.empty():
            # The client has already sent something else instead of reading the answer
            self._interrupting = self._queue.get_nowait()
            if self._interrupting is None:
                self._queue.put_nowait(None)
            else:
                self._session.errors.push(ScpiError(-410))
                next_id = self._interrupting.message.parameter
                await self._send(self._synchronous, Message(MessageType.INTERRUPTED, 0, next_id))
                await self._send(
                    self._asynchronous, Message(MessageType.ASYNC_INTERRUPTED, 0, next_id)
                )
                return
        await self._send_answer(answer, message_id)

    async def _send_answer(self, text: str, message_id: int) -> None:
        answer = text.encode("ascii", "replace") + b"\n"
        clears = self._clears
        self._status.message_available = True
        while self._clears == clears:
            part = answer[: self._max_answer_payload]
            answer = answer[self._max_answer_payload :]
            message_type = MessageType.DATA if answer else MessageType.DATA_END
            if self._is_overlapped:
                # The answers have numbers of their own
                message_id = self._next_answer_id
                self._next_answer_id = (message_id + 2) & 0xFFFFFFFF
            self._last_answer_id = message_id
            await self._send(self._synchronous, Message(message_type, 0, message_id, part))
            if not answer:
                return

    async def _send(self, channel: Channel | None, message: Message | None) -> None:
        if channel is None or message is None:
            return
        try:
            channel.write(bytes(message))
            await channel.drain()
        except OSError:
            # The client is gone. What it sent before is still carried out.
            pass

    async def serve_asynchronous(self, channel: Channel) -> None:
        """Answer on the asynchronous channel until one of the channels is closed."""
        self._asynchronous = channel
        features = _CAN_ENCRYPT if self._security.ssl_context else 0
        await self._send(channel, Message(MessageType.ASYNC_INITIALIZE_RESPONSE, features))
        try:
            while True:
                try:
                    message = await read_message(channel, _MAX_ASYNC_PAYLOAD)
                    if message is None:
                        return
                    self._check_access(channel, message)
                    if message.type in (MessageType.ASYNC_START_TLS, MessageType.ASYNC_END_TLS):
                        await self._switch_encryption(channel, message)
                        continue
                    reply = self._receive_asynchronous(message)
                except HislipError as error:
                    if error.is_fatal:
                        await self._send(self._synchronous, error.reply)
                        await self._send(channel, error.reply)
                        return
                    reply = error.reply
                await self._send(channel, reply)
        except asyncio.IncompleteReadError:
            return
        finally:
            # The client closes both channels, but commands can still be on their way on the other
            asyncio.get_running_loop().call_later(_CLOSE_TIMEOUT, self._synchronous.abort)

    def _receive_asynchronous(self, message: Message) -> Message | None:
        match message.type:
            case MessageType.ASYNC_MAXIMUM_MESSAGE_SIZE:
                if len(message.payload) != 8:
                    raise HislipError(ErrorCode.UNIDENTIFIED, "The size must have 8 bytes")
                size = int.from_bytes(message.payload, "big")
                # Whether the size includes the header is not clear, so assume the worse case
                self._max_answer_payload = min(
                    max(size - _HEADER_SIZE, 1), self._max_message_length
                )
                return Message(
                    MessageType.ASYNC_MAXIMUM_MESSAGE_SIZE_RESPONSE,
                    payload=self._max_message_length.to_bytes(8, "big"),
                )
            case MessageType.ASYNC_STATUS_QUERY:
                if self._is_overlapped:
                    # The client names the last part of an answer that it has read
                    is_available = (message.parameter + 2) & 0xFFFFFFFF != self._next_answer_id
                    if not is_available:
                        self._status.message_available = False
                elif message.control_code & 1 or message.parameter != self._last_id:
                    # The client has read the answer, or does not know yet that there is one
                    is_available = False
                else:
                    is_available = self._status.message_available
                if message.control_code & 1 and not self._is_overlapped:
                    self._status.message_available = False
                return Message(MessageType.ASYNC_STATUS_RESPONSE, self._status.poll(is_available))
            case MessageType.ASYNC_DEVICE_CLEAR:
                self._clears += 1
                self._is_clearing = True
                self._session.device_clear()
                self._end_lock_request()
                self._lock.signal.notify()
                self._status.message_available = False
                return Message(MessageType.ASYNC_DEVICE_CLEAR_ACKNOWLEDGE, self.mode)
            case MessageType.ASYNC_LOCK:
                self._start_lock_request(message)
                return None
            case MessageType.ASYNC_LOCK_INFO:
                return Message(
                    MessageType.ASYNC_LOCK_INFO_RESPONSE,
                    int(self._lock.is_exclusive),
                    self._lock.holder_count,
                )
            case MessageType.ASYNC_REMOTE_LOCAL_CONTROL:
                # There is no front panel that could be locked
                if message.control_code > _MAX_REMOTE_LOCAL_CODE:
                    raise HislipError(
                        ErrorCode.UNKNOWN_CONTROL_CODE,
                        f"Unknown control code {message.control_code}",
                    )
                return Message(MessageType.ASYNC_REMOTE_LOCAL_RESPONSE)
            case MessageType.GET_DESCRIPTORS:
                return self._describe()
            case _:
                _handle_other(message)
                return None

    def _check_access(self, channel: Channel, message: Message) -> None:
        if self._security.requires_encryption and not channel.is_encrypted:
            step = "encryption"
            allowed: tuple[MessageType, ...] = _UNENCRYPTED
        elif self._security.requires_login and not self._is_logged_in:
            step = "login"
            allowed = _BEFORE_LOGIN
        else:
            return
        if message.type not in allowed:
            raise HislipError(
                FatalErrorCode.SECURE_CONNECTION_FAILED,
                f"{message.type.name} is not allowed before the {step}",
            )

    async def _switch_encryption(self, channel: Channel, message: Message) -> None:
        """Start or end TLS on the asynchronous channel, and prepare it for the other one."""
        if len(message.payload) != 4:
            raise HislipError(ErrorCode.UNIDENTIFIED, "The message ID must have 4 bytes")
        starts = message.type is MessageType.ASYNC_START_TLS
        if starts:
            response_type = MessageType.ASYNC_START_TLS_RESPONSE
            is_possible = self._security.ssl_context is not None and not channel.is_encrypted
            reason = "encrypted already" if channel.is_encrypted else "not able to encrypt"
        else:
            response_type = MessageType.ASYNC_END_TLS_RESPONSE
            is_possible = channel.is_encrypted and not self._security.requires_encryption
            reason = "encrypted by requirement" if channel.is_encrypted else "not encrypted"
        if not is_possible:
            result = _SWITCH_ERROR
            self._last_tls_error = f"The connection is {reason}"
        elif not self._is_idle(message.parameter, int.from_bytes(message.payload, "big")):
            result = _SWITCH_BUSY
        else:
            result = _SWITCH_SUCCESS
        # From here to the start of TLS, no other message may be sent, so do not wait in between
        channel.write(bytes(Message(response_type, result)))
        if result != _SWITCH_SUCCESS:
            return
        self._status.message_available = False
        if starts:
            assert self._security.ssl_context is not None
            self._expected_switch = MessageType.START_TLS
            await channel.start_tls(self._security.ssl_context)
        else:
            self._expected_switch = MessageType.END_TLS
            await channel.end_tls()

    def _describe(self) -> Message:
        """Tell the client more about the encryption (IVI-6.1, chapter 5)."""
        descriptors = {}
        if self._security.ssl_context is not None:
            versions = ssl.TLSVersion.TLSv1_2, ssl.TLSVersion.TLSv1_3
            descriptors[_TLS_VERSIONS] = b"".join(
                version.to_bytes(2, "big") for version in versions
            )
            descriptors[_TLS_INFORMATION] = ssl.OPENSSL_VERSION.encode("ascii")
        if self._last_tls_error:
            descriptors[_TLS_LAST_ERROR] = self._last_tls_error.encode("ascii")
        payload = b"".join(
            len(content).to_bytes(2, "big") + bytes([number]) + content
            for number, content in descriptors.items()
        )
        return Message(MessageType.GET_DESCRIPTORS_RESPONSE, payload=payload)

    def _is_idle(self, sent_id: int, received_id: int) -> bool:
        """True if no message is on its way or waits for its turn on the synchronous channel.

        The IDs are those of the last messages that the client has sent and received.
        """
        assert self._asynchronous is not None
        return (
            not self._is_clearing
            and self._expected_switch is None
            and self._synchronous.is_encrypted == self._asynchronous.is_encrypted
            and self._completed_id == self._last_id
            and sent_id == (_BEFORE_FIRST_ID if self._last_id is None else self._last_id)
            and received_id == self._last_answer_id
        )

    def _request_service(self) -> None:
        # The conditions of the instrument can still change after the client is gone
        if self._asynchronous is not None and not self._asynchronous.is_closing():
            message = Message(MessageType.ASYNC_SERVICE_REQUEST, self._status.byte)
            self._asynchronous.write(bytes(message))

    def _start_lock_request(self, message: Message) -> None:
        if message.control_code not in (_RELEASE, _REQUEST):
            raise HislipError(
                ErrorCode.UNKNOWN_CONTROL_CODE, f"Unknown control code {message.control_code}"
            )
        if self._lock_request is not None:
            raise HislipError(ErrorCode.UNIDENTIFIED, "The last lock request is not finished")
        # A task of its own, because the client can ask for other things while it waits
        self._lock_request = message
        self._lock_task = asyncio.create_task(self._run_lock_request(message))

    async def _run_lock_request(self, message: Message) -> None:
        if message.control_code == _REQUEST:
            # The parameter is the time to wait in milliseconds
            result = await self._lock.acquire(self, message.payload, message.parameter / 1000)
        elif not self._lock.is_held_by(self):
            result = LockResult.ERROR
        else:
            # The parameter is the last message that needs the lock. It can still be on its way.
            await self._progress.wait_for(lambda: self._is_completed(message.parameter))
            result = self._lock.release(self)
        self._lock_request = None
        await self._send(self._asynchronous, Message(MessageType.ASYNC_LOCK_RESPONSE, result))

    def _end_lock_request(self) -> None:
        """Finish the lock request because of a device clear."""
        message, self._lock_request = self._lock_request, None
        if message is None:
            return
        assert self._lock_task is not None and self._asynchronous is not None
        self._lock_task.cancel()
        if message.control_code == _RELEASE:
            # HiSLIP does not want a confirmation in this case
            self._lock.release(self)
        else:
            response = Message(MessageType.ASYNC_LOCK_RESPONSE, LockResult.FAILED)
            self._asynchronous.write(bytes(response))


def _handle_other(message: Message) -> None:
    """Handle a message that is the same on both channels, or that has no place there."""
    match message.type:
        case MessageType.ERROR:
            _logger.info("A client reported an error: %r", message.payload)
        case MessageType.FATAL_ERROR:
            raise ConnectionAbortedError(f"The client reported {message.payload!r}")
        case MessageType.INITIALIZE | MessageType.ASYNC_INITIALIZE:
            raise HislipError(
                FatalErrorCode.INVALID_INITIALIZATION, "The session is already initialized"
            )
        case _:
            raise HislipError(
                ErrorCode.UNKNOWN_MESSAGE_TYPE, f"{message.type.name} is not supported here"
            )
