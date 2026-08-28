"""Exact bytes of every request, no network involved."""

import unittest

from lockingcenter import MAX_VALUE_SIZE, Action, build_request
from lockingcenter.protocol import check_key, check_source

KEY = "locking-me"
KEY_BYTES = [108, 111, 99, 107, 105, 110, 103, 45, 109, 101]  # 10 bytes
SOURCE = "10.0.0.4"
SOURCE_BYTES = [49, 48, 46, 48, 46, 48, 46, 52]  # 8 bytes

# "café-ключ" is 9 characters but 14 UTF-8 bytes; the size byte must say 14.
UNICODE_KEY = "café-ключ"
UNICODE_KEY_BYTES = list(UNICODE_KEY.encode("utf-8"))


class BuildRequestTests(unittest.TestCase):
    def test_lock_without_source(self) -> None:
        self.assertEqual(
            build_request(Action.LOCK, KEY),
            bytes([1, 10, *KEY_BYTES, 0]),
        )
        self.assertEqual(
            build_request(Action.LOCK, KEY),
            bytes([1, 10, 108, 111, 99, 107, 105, 110, 103, 45, 109, 101, 0]),
        )

    def test_lock_with_source(self) -> None:
        self.assertEqual(
            build_request(Action.LOCK, KEY, SOURCE),
            bytes([1, 10, *KEY_BYTES, 8, *SOURCE_BYTES]),
        )

    def test_lock_with_empty_source_is_same_as_none(self) -> None:
        self.assertEqual(build_request(Action.LOCK, KEY, ""), build_request(Action.LOCK, KEY, None))

    def test_try_lock_without_source(self) -> None:
        self.assertEqual(
            build_request(Action.TRY_LOCK, KEY),
            bytes([5, 10, *KEY_BYTES, 0]),
        )

    def test_try_lock_with_source(self) -> None:
        self.assertEqual(
            build_request(Action.TRY_LOCK, KEY, SOURCE),
            bytes([5, 10, *KEY_BYTES, 8, *SOURCE_BYTES]),
        )

    def test_unlock_carries_only_the_key(self) -> None:
        self.assertEqual(build_request(Action.UNLOCK, KEY), bytes([2, 10, *KEY_BYTES]))
        # the source is not part of an unlock even when one is given
        self.assertEqual(build_request(Action.UNLOCK, KEY, SOURCE), bytes([2, 10, *KEY_BYTES]))

    def test_reset_by_key_carries_only_the_key(self) -> None:
        self.assertEqual(build_request(Action.RESET_BY_KEY, KEY), bytes([3, 10, *KEY_BYTES]))
        self.assertEqual(build_request(Action.RESET_BY_KEY, KEY, SOURCE), bytes([3, 10, *KEY_BYTES]))

    def test_reset_by_source(self) -> None:
        self.assertEqual(
            build_request(Action.RESET_BY_SOURCE, source=SOURCE),
            bytes([4, 8, *SOURCE_BYTES]),
        )

    def test_reset_by_source_without_source_sends_zero_size(self) -> None:
        self.assertEqual(build_request(Action.RESET_BY_SOURCE), bytes([4, 0]))
        self.assertEqual(build_request(Action.RESET_BY_SOURCE, source=None), bytes([4, 0]))
        # a key is never part of a reset-by-source
        self.assertEqual(build_request(Action.RESET_BY_SOURCE, KEY, None), bytes([4, 0]))

    def test_size_prefix_is_utf8_byte_count_not_character_count(self) -> None:
        self.assertEqual(len(UNICODE_KEY), 9)
        self.assertEqual(len(UNICODE_KEY_BYTES), 14)
        self.assertEqual(
            build_request(Action.LOCK, UNICODE_KEY),
            bytes([1, 14, *UNICODE_KEY_BYTES, 0]),
        )
        self.assertEqual(
            build_request(Action.RESET_BY_SOURCE, source=UNICODE_KEY),
            bytes([4, 14, *UNICODE_KEY_BYTES]),
        )

    def test_max_size_value_encodes(self) -> None:
        key = "k" * MAX_VALUE_SIZE
        packet = build_request(Action.LOCK, key)
        self.assertEqual(packet[0], 1)
        self.assertEqual(packet[1], 127)
        self.assertEqual(packet[2:129], key.encode())
        self.assertEqual(packet[129], 0)
        self.assertEqual(len(packet), 130)

    def test_oversized_value_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            build_request(Action.LOCK, "k" * (MAX_VALUE_SIZE + 1))
        with self.assertRaises(ValueError):
            build_request(Action.RESET_BY_SOURCE, source="s" * (MAX_VALUE_SIZE + 1))

    def test_plain_int_action_is_accepted(self) -> None:
        self.assertEqual(build_request(1, KEY), build_request(Action.LOCK, KEY))  # type: ignore[arg-type]

    def test_unknown_action_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            build_request(9, KEY)  # type: ignore[arg-type]

    def test_action_values(self) -> None:
        self.assertEqual(
            [Action.LOCK, Action.UNLOCK, Action.RESET_BY_KEY, Action.RESET_BY_SOURCE, Action.TRY_LOCK],
            [1, 2, 3, 4, 5],
        )


class ValidationTests(unittest.TestCase):
    def test_empty_key(self) -> None:
        with self.assertRaises(ValueError):
            check_key("")

    def test_key_at_limit_is_fine(self) -> None:
        check_key("a" * 127)

    def test_key_over_limit(self) -> None:
        with self.assertRaises(ValueError):
            check_key("a" * 128)
        with self.assertRaises(ValueError):
            check_key("a" * 200)

    def test_key_limit_counts_utf8_bytes(self) -> None:
        # 64 two-byte characters are 64 characters but 128 bytes
        with self.assertRaises(ValueError):
            check_key("é" * 64)
        check_key("é" * 63)  # 126 bytes

    def test_key_must_be_a_string(self) -> None:
        with self.assertRaises(TypeError):
            check_key(b"bytes")  # type: ignore[arg-type]
        with self.assertRaises(TypeError):
            check_key(None)  # type: ignore[arg-type]

    def test_source_may_be_none_or_empty(self) -> None:
        check_source(None)
        check_source("")

    def test_source_over_limit(self) -> None:
        check_source("s" * 127)
        with self.assertRaises(ValueError):
            check_source("s" * 128)
        with self.assertRaises(ValueError):
            check_source("é" * 64)


if __name__ == "__main__":
    unittest.main()
