"""Wire protocol of the Locking-Center mutex service.

A request is one TCP connection: connect, write the request bytes, read
exactly one answer byte, close. Strings on the wire are length-prefixed with
a single byte that holds the number of bytes that follow.
"""

from __future__ import annotations

from enum import IntEnum
from typing import Optional

# The server reads a size as a signed byte, so 127 is the largest key or
# source address a request can carry. Anything above it can never be sent and
# is a caller mistake, not a transient failure.
MAX_VALUE_SIZE = 127

ANSWER_SUCCESS = b"+"
ANSWER_FAILURE = b"-"
ANSWER_NOT_ACQUIRED = b"#"


class Action(IntEnum):
    """First byte of every request."""

    LOCK = 1
    UNLOCK = 2
    RESET_BY_KEY = 3
    RESET_BY_SOURCE = 4
    TRY_LOCK = 5


_KEYED_ACTIONS = frozenset({Action.LOCK, Action.TRY_LOCK, Action.UNLOCK, Action.RESET_BY_KEY})
_SOURCED_ACTIONS = frozenset({Action.LOCK, Action.TRY_LOCK, Action.RESET_BY_SOURCE})


def check_key(key: str) -> None:
    """Fail fast on a key that can never succeed, rather than letting the
    keep-trying loops spin on it forever."""
    if not isinstance(key, str):
        raise TypeError(f"key must be a str, not {type(key).__name__}")
    if len(key) == 0:
        raise ValueError("key can not be empty")
    if len(key.encode("utf-8")) > MAX_VALUE_SIZE:
        raise ValueError(f"key can not be longer than {MAX_VALUE_SIZE} bytes")


def check_source(source: Optional[str]) -> None:
    """A source address is optional, but when given it has the same size limit
    as a key."""
    if source is None:
        return
    if not isinstance(source, str):
        raise TypeError(f"source must be a str or None, not {type(source).__name__}")
    if len(source.encode("utf-8")) > MAX_VALUE_SIZE:
        raise ValueError(f"source address can not be longer than {MAX_VALUE_SIZE} bytes")


def _write_string(buffer: bytearray, value: str) -> None:
    # The size prefix must be the number of bytes that follow, so it is taken
    # from the UTF-8 encoding, not from len(value) which counts code points.
    # For a non ASCII value the two differ and the server would read a
    # truncated value and desync on the rest of the packet.
    encoded = value.encode("utf-8")
    if len(encoded) > MAX_VALUE_SIZE:
        raise ValueError(f"value can not be longer than {MAX_VALUE_SIZE} bytes")
    buffer.append(len(encoded))
    buffer.extend(encoded)


def build_request(action: Action, key: str = "", source: Optional[str] = None) -> bytes:
    """Encode one request exactly as the server expects it.

    Layout per action (sizes are one byte each):

    * ``LOCK``            ``[1][keySize][key][sourceSize][source]``
    * ``UNLOCK``          ``[2][keySize][key]``
    * ``RESET_BY_KEY``    ``[3][keySize][key]``
    * ``RESET_BY_SOURCE`` ``[4][sourceSize][source]``
    * ``TRY_LOCK``        ``[5][keySize][key][sourceSize][source]``

    A ``None`` (or empty) source is written as a zero size byte, which tells
    the server to fall back to the connection's peer address.
    """
    action = Action(action)
    buffer = bytearray([int(action)])

    if action in _KEYED_ACTIONS:
        _write_string(buffer, key)

    if action in _SOURCED_ACTIONS:
        _write_string(buffer, source if source is not None else "")

    return bytes(buffer)
