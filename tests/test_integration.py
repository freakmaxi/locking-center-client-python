"""Real TCP against a locking-center server started for each test.

The server binary is located through ``LOCKD_SERVER`` and bound to
``LOCKD_PORT`` (default 29300). The server also opens PORT+1 and PORT+2 for
its manager and metrics endpoints. Without ``DATA_PATH`` it keeps locks in
memory only, so every test starts from a clean lock table.
"""

from __future__ import annotations

import os
import socket
import subprocess
import threading
import time
import unittest
from unittest import mock

from lockingcenter import LockingCenter

# The server binary under test. Build it from the server repository with
# `go build -o lockd-server ./mutex` and point LOCKD_SERVER at it. Without it
# the integration tests are skipped with a message rather than failing.
SERVER_BINARY = os.environ.get("LOCKD_SERVER", "")
HOST = "127.0.0.1"
PORT = int(os.environ.get("LOCKD_PORT", "29300"))
ADDRESS = f"{HOST}:{PORT}"

STARTUP_TIMEOUT = 10.0
# try_lock on a held key must come back at once; anything near this is a hang
NON_BLOCKING_BUDGET = 1.0


def _port_open() -> bool:
    try:
        with socket.create_connection((HOST, PORT), timeout=0.2):
            return True
    except OSError:
        return False


@unittest.skipUnless(
    os.path.isfile(SERVER_BINARY),
    "integration tests need the server: build it with `go build -o lockd-server ./mutex` "
    "in the server repository and set LOCKD_SERVER=/path/to/lockd-server"
    + (f" (got {SERVER_BINARY!r})" if SERVER_BINARY else ""),
)
class LockingCenterIntegrationTests(unittest.TestCase):
    server: subprocess.Popen

    def setUp(self) -> None:
        self.assertFalse(_port_open(), f"something is already listening on {ADDRESS}")
        self.server = subprocess.Popen(
            [SERVER_BINARY],
            env={**os.environ, "BIND_ADDRESS": ADDRESS, "DATA_PATH": ""},
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + STARTUP_TIMEOUT
        while not _port_open():
            if self.server.poll() is not None:
                self.fail(f"server exited early with code {self.server.returncode}")
            if time.monotonic() > deadline:
                self._stop_server()
                self.fail(f"server did not start listening on {ADDRESS} within {STARTUP_TIMEOUT}s")
            time.sleep(0.05)

    def tearDown(self) -> None:
        self._stop_server()

    def _stop_server(self) -> None:
        if self.server.poll() is None:
            self.server.terminate()
            try:
                self.server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.server.kill()
                self.server.wait(timeout=5)
        # make sure the port is really free for the next test's server
        deadline = time.monotonic() + STARTUP_TIMEOUT
        while _port_open() and time.monotonic() < deadline:
            time.sleep(0.05)

    # -- constructor --------------------------------------------------------

    def test_constructor_pings_the_server(self) -> None:
        m = LockingCenter(ADDRESS)
        self.assertEqual(m.address, (HOST, PORT))
        self.assertIsNone(m.source)

        with_source = LockingCenter(ADDRESS, "10.0.0.4")
        self.assertEqual(with_source.source, "10.0.0.4")

    def test_constructor_fails_when_unreachable(self) -> None:
        self._stop_server()
        with self.assertRaises(ConnectionError):
            LockingCenter(ADDRESS)

    def test_constructor_rejects_bad_input_before_dialing(self) -> None:
        with mock.patch("socket.create_connection", side_effect=AssertionError("network used")):
            with self.assertRaises(ValueError):
                LockingCenter(ADDRESS, "s" * 128)
            with self.assertRaises(ValueError):
                LockingCenter("no-port-here")
            with self.assertRaises(ValueError):
                LockingCenter("localhost:notaport")

    # -- lock / try_lock / unlock ---------------------------------------------

    def test_lock_acquires(self) -> None:
        m = LockingCenter(ADDRESS)
        m.lock("orders/batch-7")  # returns only on '+'
        # a second owner can not have it now
        self.assertFalse(m.try_lock("orders/batch-7"))
        m.unlock("orders/batch-7")

    def test_try_lock_on_free_key_returns_true(self) -> None:
        m = LockingCenter(ADDRESS)
        self.assertTrue(m.try_lock("free-key"))
        m.unlock("free-key")

    def test_try_lock_on_held_key_returns_false_immediately(self) -> None:
        holder = LockingCenter(ADDRESS, "holder")
        other = LockingCenter(ADDRESS, "other")
        holder.lock("held-key")

        started = time.monotonic()
        got_it = other.try_lock("held-key")
        elapsed = time.monotonic() - started

        self.assertFalse(got_it)
        self.assertLess(elapsed, NON_BLOCKING_BUDGET, f"try_lock blocked for {elapsed:.2f}s")
        holder.unlock("held-key")

    def test_unlock_releases_so_a_following_try_lock_succeeds(self) -> None:
        m = LockingCenter(ADDRESS)
        m.lock("release-me")
        self.assertFalse(m.try_lock("release-me"))
        m.unlock("release-me")
        self.assertTrue(m.try_lock("release-me"))
        m.unlock("release-me")

    def test_try_lock_holds_the_key_like_lock(self) -> None:
        m = LockingCenter(ADDRESS)
        self.assertTrue(m.try_lock("try-held"))
        self.assertFalse(m.try_lock("try-held"))
        m.unlock("try-held")
        self.assertTrue(m.try_lock("try-held"))
        m.unlock("try-held")

    def test_lock_blocks_until_the_holder_unlocks(self) -> None:
        holder = LockingCenter(ADDRESS)
        waiter = LockingCenter(ADDRESS)
        holder.lock("queued-key")

        acquired_at: list[float] = []

        def wait_for_it() -> None:
            waiter.lock("queued-key")
            acquired_at.append(time.monotonic())

        t = threading.Thread(target=wait_for_it, daemon=True)
        t.start()
        time.sleep(0.6)
        self.assertEqual(acquired_at, [], "lock returned while the key was still held")

        released_at = time.monotonic()
        holder.unlock("queued-key")
        t.join(timeout=5)
        self.assertFalse(t.is_alive(), "lock did not return after the holder unlocked")
        self.assertGreaterEqual(acquired_at[0], released_at)

        # the waiter holds it now
        self.assertFalse(holder.try_lock("queued-key"))
        waiter.unlock("queued-key")

    def test_wait_returns_once_free_and_does_not_hold(self) -> None:
        holder = LockingCenter(ADDRESS)
        watcher = LockingCenter(ADDRESS)
        holder.lock("migration-done")

        threading.Timer(0.4, holder.unlock, args=("migration-done",)).start()
        started = time.monotonic()
        watcher.wait("migration-done")
        self.assertGreaterEqual(time.monotonic() - started, 0.3, "wait returned while the key was held")

        # wait released it again, so it is free now
        self.assertTrue(holder.try_lock("migration-done"))
        holder.unlock("migration-done")

    # -- keys ---------------------------------------------------------------

    def test_non_ascii_key_round_trips(self) -> None:
        key = "café-ключ"
        self.assertNotEqual(len(key), len(key.encode("utf-8")))  # the case that matters

        m = LockingCenter(ADDRESS)
        m.lock(key)
        self.assertFalse(m.try_lock(key))
        # if the size prefix had been the character count the server would
        # have read a truncated key and the two requests would not have met
        # on the same key, or the packet would have been rejected with '-'
        m.unlock(key)
        self.assertTrue(m.try_lock(key))
        m.unlock(key)

    def test_bad_keys_fail_fast_without_any_network_call(self) -> None:
        m = LockingCenter(ADDRESS)  # dials once here, before the patch
        with mock.patch("socket.create_connection", side_effect=AssertionError("network used")) as dial:
            for bad_key in ("", "k" * 200):
                with self.subTest(key=bad_key or "<empty>"):
                    with self.assertRaises(ValueError):
                        m.lock(bad_key)
                    with self.assertRaises(ValueError):
                        m.try_lock(bad_key)
                    with self.assertRaises(ValueError):
                        m.unlock(bad_key)
                    with self.assertRaises(ValueError):
                        m.wait(bad_key)
                    with self.assertRaises(ValueError):
                        m.reset_by_key(bad_key)
            with self.assertRaises(ValueError):
                m.reset_by_source("s" * 200)
            self.assertEqual(dial.call_count, 0)

    def test_max_size_key_works(self) -> None:
        key = "k" * 127
        m = LockingCenter(ADDRESS)
        m.lock(key)
        self.assertFalse(m.try_lock(key))
        m.unlock(key)
        self.assertTrue(m.try_lock(key))
        m.unlock(key)

    # -- reset ------------------------------------------------------------

    def test_reset_by_key_releases_a_held_key(self) -> None:
        holder = LockingCenter(ADDRESS, "crashed-pod")
        supervisor = LockingCenter(ADDRESS, "supervisor")
        holder.lock("stuck-key")
        self.assertFalse(supervisor.try_lock("stuck-key"))

        supervisor.reset_by_key("stuck-key")  # returns only on '+'

        self.assertTrue(supervisor.try_lock("stuck-key"))
        supervisor.unlock("stuck-key")

    def test_reset_by_key_on_unknown_key_succeeds(self) -> None:
        LockingCenter(ADDRESS).reset_by_key("never-locked")

    def test_reset_by_source_releases_everything_that_owner_held(self) -> None:
        crashed = LockingCenter(ADDRESS, "10.0.0.9")
        survivor = LockingCenter(ADDRESS, "10.0.0.4")
        supervisor = LockingCenter(ADDRESS, "supervisor")

        crashed.lock("crashed/a")
        crashed.lock("crashed/b")
        survivor.lock("survivor/c")
        self.assertFalse(supervisor.try_lock("crashed/a"))
        self.assertFalse(supervisor.try_lock("crashed/b"))

        supervisor.reset_by_source("10.0.0.9")  # returns only on '+'

        self.assertTrue(supervisor.try_lock("crashed/a"))
        self.assertTrue(supervisor.try_lock("crashed/b"))
        # the other owner's key is untouched
        self.assertFalse(supervisor.try_lock("survivor/c"))

        supervisor.unlock("crashed/a")
        supervisor.unlock("crashed/b")
        survivor.unlock("survivor/c")

    def test_reset_by_source_without_source_succeeds(self) -> None:
        LockingCenter(ADDRESS).reset_by_source()
        LockingCenter(ADDRESS).reset_by_source(None)

    # -- retry loop -------------------------------------------------------

    def test_unlock_keeps_retrying_until_the_server_is_back(self) -> None:
        m = LockingCenter(ADDRESS)
        m.lock("retry-key")
        self._stop_server()

        done = threading.Event()

        def unlock_it() -> None:
            m.unlock("retry-key")
            done.set()

        t = threading.Thread(target=unlock_it, daemon=True)
        t.start()
        time.sleep(0.8)
        self.assertFalse(done.is_set(), "unlock returned while the server was down")

        self.setUp()  # bring the server back on the same port
        self.assertTrue(done.wait(timeout=5), "unlock did not succeed once the server was back")

    # -- concurrency ------------------------------------------------------

    def test_one_shared_client_serializes_many_threads(self) -> None:
        m = LockingCenter(ADDRESS)
        counter = {"value": 0, "inside": 0, "overlap": False}
        counter_lock = threading.Lock()

        def worker() -> None:
            for _ in range(5):
                m.lock("shared-counter")
                try:
                    with counter_lock:
                        counter["inside"] += 1
                        if counter["inside"] > 1:
                            counter["overlap"] = True
                    value = counter["value"]
                    time.sleep(0.002)
                    counter["value"] = value + 1
                    with counter_lock:
                        counter["inside"] -= 1
                finally:
                    m.unlock("shared-counter")

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
            self.assertFalse(t.is_alive(), "a worker never finished")

        self.assertFalse(counter["overlap"], "two threads were inside the locked section at once")
        self.assertEqual(counter["value"], 20)


if __name__ == "__main__":
    unittest.main()
