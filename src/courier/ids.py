"""UUIDv7: time-ordered ids, so new rows land at the end of the btree.

Python 3.14 ships uuid.uuid7() and Postgres 18 ships uuidv7(); this helper
covers Python 3.12/3.13 and Postgres 16 until then.
"""

import os
import time
import uuid


def uuid7() -> uuid.UUID:
    ms = time.time_ns() // 1_000_000
    rand = int.from_bytes(os.urandom(10), "big")  # 80 random bits
    value = (ms & ((1 << 48) - 1)) << 80 | rand
    value = (value & ~(0xF << 76)) | (0x7 << 76)  # version 7
    value = (value & ~(0x3 << 62)) | (0x2 << 62)  # RFC 4122 variant
    return uuid.UUID(int=value)
