"""Python client for Locking-Center, a TCP mutex server.

>>> from lockingcenter import LockingCenter
>>> m = LockingCenter("localhost:22119")
>>> m.lock("locking-key")
>>> try:
...     ...  # exclusive work
... finally:
...     m.unlock("locking-key")
"""

from .mutex import QUEUE_RETRY_SECONDS, LockingCenter
from .protocol import MAX_VALUE_SIZE, Action, build_request

__all__ = [
    "LockingCenter",
    "Action",
    "build_request",
    "MAX_VALUE_SIZE",
    "QUEUE_RETRY_SECONDS",
]

__version__ = "1.0.0"
