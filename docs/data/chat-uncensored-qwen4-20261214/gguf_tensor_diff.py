#!/usr/bin/env python3
"""Compare two GGUF files tensor by tensor (metadata, layout, then data hashes).

Usage: gguf_tensor_diff.py STOCK.gguf CANDIDATE.gguf
Prints metadata keys that differ, tensors whose name/shape/type/offset differ,
tensors whose bytes differ, and whether either file has bytes after its last
tensor (an appended payload). Exit 0 always; read the report.
"""
import hashlib, mmap, os, struct, sys

SCALAR = {0: 'B', 1: 'b', 2: 'H', 3: 'h', 4: 'I', 5: 'i', 6: 'f', 7: '?', 10: 'Q', 11: 'q', 12: 'd'}
try:  # exact tensor byte lengths (padding between tensors excluded) when gguf-py is importable
    from gguf.constants import GGML_QUANT_SIZES
except ImportError:
    GGML_QUANT_SIZES = None


def parse(path):
    f = open(path, 'rb')
    m = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
    o = 0

    def rd(fmt):
        nonlocal o
        v = struct.unpack_from('<' + fmt, m, o)[0]
        o += struct.calcsize(fmt)
        return v

    def rs():
        nonlocal o
        n = rd('Q')
        s = bytes(m[o:o + n]).decode('utf-8', 'replace')
        o += n
        return s

    def rv(t):
        if t == 8:
            return rs()
        if t == 9:
            at = rd('I')
            n = rd('Q')
            return [rv(at) for _ in range(n)]
        return rd(SCALAR[t])

    assert m[:4] == b'GGUF', path
    o = 4
    rd('I')
    nt, nkv = rd('Q'), rd('Q')
    kv = {}
    for _ in range(nkv):
        k = rs()
        kv[k] = rv(rd('I'))
    tens = []
    for _ in range(nt):
        n = rs()
        dims = [rd('Q') for _ in range(rd('I'))]
        tens.append((n, dims, rd('I'), rd('Q')))
    align = kv.get('general.alignment', 32)
    data = (o + align - 1) // align * align
    return m, kv, tens, data


def digest(fd, start, end, chunk=1 << 24):
    # pread, not mmap slices: on this host large mmap copies showed transient single-bit
    # flips (2026-12-14, ADR-0047) while read()/pread and sha256sum stayed stable.
    h = hashlib.blake2b()
    for pos in range(start, end, chunk):
        h.update(os.pread(fd, min(chunk, end - pos), pos))
    return h.digest()


def main(a_path, b_path):
    ma, kva, ta, da = parse(a_path)
    mb, kvb, tb, db = parse(b_path)
    fa, fb = os.open(a_path, os.O_RDONLY), os.open(b_path, os.O_RDONLY)
    for k in sorted(set(kva) | set(kvb)):
        if kva.get(k) != kvb.get(k):
            print('KV DIFF', k, str(kva.get(k))[:120], '=>', str(kvb.get(k))[:120])
    if [t[:3] + (t[3],) for t in ta] != [t[:3] + (t[3],) for t in tb] or da != db:
        print('LAYOUT DIFF (names/shapes/types/offsets) - stopping')
        return
    offs = sorted(t[3] for t in ta)
    changed = []
    pad_changed = []
    for i, (name, dims, typ, off) in enumerate(ta):
        nxt = [x for x in offs if x > off]
        end_a = da + (nxt[0] if nxt else len(ma) - da)
        end_b = db + (nxt[0] if nxt else len(mb) - db)
        if GGML_QUANT_SIZES is not None:
            from gguf.constants import GGMLQuantizationType
            blk, nbytes = GGML_QUANT_SIZES[GGMLQuantizationType(typ)]
            n = 1
            for d in dims:
                n *= d
            end_a = da + off + n // blk * nbytes
            end_b = db + off + n // blk * nbytes
            pad_a = digest(fa, end_a, da + (nxt[0] if nxt else len(ma) - da))
            pad_b = digest(fb, end_b, db + (nxt[0] if nxt else len(mb) - db))
            if pad_a != pad_b:
                pad_changed.append(name)
        sa = digest(fa, da + off, end_a)
        sb = digest(fb, db + off, end_b)
        if sa != sb:
            changed.append(name)
    print(f'tensors: {len(ta)}  changed: {len(changed)}  sizes: {len(ma)} vs {len(mb)}')
    for n in changed:
        print('  CHANGED', n)
    for n in pad_changed:
        print('  PADDING AFTER TENSOR DIFFERS (not tensor data)', n)
    print('file sizes equal' if len(ma) == len(mb) else 'FILE SIZE DIFFERS (appended data?)')


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2])
