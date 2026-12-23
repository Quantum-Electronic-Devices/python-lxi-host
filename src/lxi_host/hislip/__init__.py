"""HiSLIP, the High-Speed LAN Instrument Protocol 2.0 (IVI-6.1)."""

from .messages import ErrorCode, FatalErrorCode, HislipError, Message, MessageType, read_message

__all__ = [
    "ErrorCode",
    "FatalErrorCode",
    "HislipError",
    "Message",
    "MessageType",
    "read_message",
]
