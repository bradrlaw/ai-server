#!/usr/bin/env python3
"""Non-privileged RAM sanity check: repeat large in-memory copies and count corrupted ones.

Fills N x 64 MiB buffers with random data, then copies each one repeatedly
(glibc memcpy, which uses non-temporal stores for buffers this size) and
compares the copy with the source. On healthy RAM the result is 0 corrupted.

Found 2026-12-14 (ADR-0035 addendum): this host flipped bit 5 (xor 0x20) of one byte in
roughly 1 copy out of 30-100 (about one flip per 2-6 GB copied), on every CPU core.

Usage: scripts/memcpy-bitflip-check.py [seconds=60] [buffers=64]
Exit status 1 if any copy was corrupted.
"""
import os
import sys
import time

CHUNK = 1 << 26


def first_diff(a, b):
    lo, hi = 0, len(a)
    while hi - lo > 64:
        mid = (lo + hi) // 2
        if a[lo:mid] != b[lo:mid]:
            hi = mid
        else:
            lo = mid
    for i in range(lo, hi):
        if a[i] != b[i]:
            return i
    return -1


def main():
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 60
    buffers = int(sys.argv[2]) if len(sys.argv) > 2 else 64
    src = [os.urandom(CHUNK) for _ in range(buffers)]
    copies = bad = 0
    start = time.time()
    while time.time() - start < seconds:
        for i, s in enumerate(src):
            d = bytes(bytearray(s))
            copies += 1
            if d != s:
                bad += 1
                off = first_diff(d, s)
                print(f"corrupted copy: buffer {i} offset {off:#x} xor {d[off] ^ s[off]:#04x}", flush=True)
    gib = copies * CHUNK / (1 << 30)
    print(f"{copies} copies ({gib:.0f} GiB), {bad} corrupted, {time.time() - start:.0f} s")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
