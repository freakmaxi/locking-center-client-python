"""The Locking-Center client.

Mirrors the Go client: every call is one short-lived TCP connection, the
blocking calls keep retrying until the server answers ``+`` and ``try_lock``
is a single attempt that never blocks on a held key.
"""

from __future__ import annotations

import logging
import socket
import time
from typing import Optional, Tuple

from .protocol import (
    ANSWER_SUCCESS,
    Action,
    build_request,
    check_key,
    check_source,
)

__all__ = ["LockingCenter", "QUEUE_RETRY_SECONDS"]

_log = logging.getLogger(__name__)

# Delay between attempts of the keep-trying calls, so a down server or a
# rejected request does not turn the loop into a busy wait that pegs a core.
QUEUE_RETRY_SECONDS = 0.5

# Only the constructor's reachability check is bounded; a request is never.
_PING_TIMEOUT_SECONDS = 10.0


def _parse_address(address: str) -> Tuple[str, int]:
    """Split ``host:port`` (``[v6]:port`` is accepted too) into its parts."""
    if not isinstance(address, str) or not address:
        raise ValueError("address must be given as 'host:port'")

    host, sep, port_text = address.rpartition(":")
    if not sep:
        raise ValueError(f"address {address!r} is not in 'host:port' form")
    try:
        port = int(port_text)
    except ValueError:
        raise ValueError(f"address {address!r} has a non numeric port") from None
    if not 0 < port <= 0xFFFF:
        raise ValueError(f"address {address!r} has a port out of range")

    host = host.strip("[]") or "localhost"
    return host, port


class LockingCenter:
    """A handle on a Locking-Center server.

    The object holds no socket, only the server address and the optional
    source address, so one instance can be shared freely between threads.
    Each call opens its own connection and closes it before returning.
    """

    def __init__(self, address: str, source: Optional[str] = None) -> None:
        self._address = _parse_address(address)
        check_source(source)
        self._source = source
        self._ping()

    @property
    def address(self) -> Tuple[str, int]:
        """The ``(host, port)`` the client talks to."""
        return self._address

    @property
    def source(self) -> Optional[str]:
        """The source address sent with lock requests, ``None`` if unset."""
        return self._source

    def __repr__(self) -> str:
        host, port = self._address
        return f"LockingCenter({host}:{port}, source={self._source!r})"

    # -- transport --------------------------------------------------------

    def _ping(self) -> None:
        """Dial the server once so a wrong address fails here, not in the
        first (endlessly retrying) call."""
        host, port = self._address
        try:
            sock = socket.create_connection((host, port), timeout=_PING_TIMEOUT_SECONDS)
        except OSError as err:
            raise ConnectionError(f"unable to connect to locking-center at {host}:{port}: {err}") from err
        sock.close()

    def _query(self, action: Action, key: str = "", source: Optional[str] = None) -> bool:
        """Send one request and report whether the server answered ``+``.

        ``False`` covers a held key on try-lock (``#``), a rejected request
        (``-``) and any connection failure; the callers decide what that
        means for them.
        """
        payload = build_request(action, key, source)
        try:
            with socket.create_connection(self._address) as sock:
                # A lock request stays open for as long as the current owner
                # holds the key, which is unbounded, so there must not be any
                # read timeout on the connection (a global default timeout set
                # through socket.setdefaulttimeout() is undone here).
                sock.settimeout(None)
                sock.sendall(payload)
                answer = sock.recv(1)
        except OSError as err:
            _log.warning("%s failure (connection): %s", action.name.lower(), err)
            return False

        # An empty read means the server closed the connection without an
        # answer, which is a failure just like a '-'.
        return answer == ANSWER_SUCCESS

    def _retry(self, action: Action, key: str = "", source: Optional[str] = None) -> None:
        """Repeat a request until it succeeds. A successful lock blocks on the
        server rather than spinning here, so the delay is only paid on
        failure."""
        while not self._query(action, key, source):
            _log.warning("%s did not succeed, retrying in %.1fs", action.name.lower(), QUEUE_RETRY_SECONDS)
            time.sleep(QUEUE_RETRY_SECONDS)

    # -- public API ---------------------------------------------------------

    def lock(self, key: str) -> None:
        """Acquire ``key``, waiting in the server's queue until it is free.

        Keeps trying through connection failures, so it returns only once the
        key is held. Raises ``ValueError`` before any network I/O when the key
        is empty or longer than 127 UTF-8 bytes.
        """
        check_key(key)
        self._retry(Action.LOCK, key, self._source)

    def try_lock(self, key: str) -> bool:
        """Acquire ``key`` only if it is free right now.

        One attempt, no retry, never blocks on a held key. Returns ``True``
        when the key was acquired and ``False`` when it is held by somebody
        else or the server could not be reached, so the caller decides
        whether to retry, wait or do something else.
        """
        check_key(key)
        return self._query(Action.TRY_LOCK, key, self._source)

    def unlock(self, key: str) -> None:
        """Release ``key`` so the next queued request, if any, acquires it.

        Keeps trying every 500 ms until the server confirms. Raises
        ``ValueError`` before any network I/O when the key is empty or
        longer than 127 UTF-8 bytes.
        """
        check_key(key)
        self._retry(Action.UNLOCK, key)

    def wait(self, key: str) -> None:
        """Block until ``key`` is free, then release it right away without keeping it.

        It is :meth:`lock` followed by :meth:`unlock`: a way to pause until
        whoever holds the key is done, when there is no work of your own to
        protect. Raises ``ValueError`` before any network I/O when the key is
        empty or longer than 127 UTF-8 bytes.
        """
        self.lock(key)
        self.unlock(key)

    def reset_by_key(self, key: str) -> None:
        """Force release ``key`` no matter who holds it.

        The queued requests then contend for it again. A lock is not tied to
        its connection, so a client that crashes while holding a key leaves it
        locked; this is how an operator or a supervisor clears such a stuck
        lock. Keeps trying every 500 ms until the server confirms. Raises
        ``ValueError`` before any network I/O when the key is empty or longer
        than 127 UTF-8 bytes.
        """
        check_key(key)
        self._retry(Action.RESET_BY_KEY, key)

    def reset_by_source(self, source: Optional[str] = None) -> None:
        """Force release every key held by the owner identified by ``source``.

        ``source`` is the address a client was constructed with. It is the
        recovery path for a whole instance that went away, on Kubernetes
        typically a crashed pod's IP. ``None`` lets the server fall back to
        this connection's peer address. Keeps trying every 500 ms until the
        server confirms. Raises ``ValueError`` before any network I/O when the
        source is longer than 127 UTF-8 bytes.
        """
        check_source(source)
        self._retry(Action.RESET_BY_SOURCE, "", source)
