#!/usr/bin/env python3
"""Small QR code generator with no third party dependencies.

Byte mode, versions 1 to 10, error correction levels L, M, Q and H.
Writes an 8 bit RGB PNG.

Usage:
    python3 qr.py <text or url> <out.png> [--scale N] [--fg RRGGBB]
                  [--bg RRGGBB] [--ecc L|M|Q|H]
"""

import struct
import sys
import zlib

# ---------------------------------------------------------------------------
# Reed Solomon block structure, versions 1 to 10.
# version: {level: (ecc codewords per block, [(block count, data codewords), ...])}
# ---------------------------------------------------------------------------
RS_BLOCKS = {
    1: {"L": (7, [(1, 19)]), "M": (10, [(1, 16)]), "Q": (13, [(1, 13)]), "H": (17, [(1, 9)])},
    2: {"L": (10, [(1, 34)]), "M": (16, [(1, 28)]), "Q": (22, [(1, 22)]), "H": (28, [(1, 16)])},
    3: {"L": (15, [(1, 55)]), "M": (26, [(1, 44)]), "Q": (18, [(2, 17)]), "H": (22, [(2, 13)])},
    4: {"L": (20, [(1, 80)]), "M": (18, [(2, 32)]), "Q": (26, [(2, 24)]), "H": (16, [(4, 9)])},
    5: {"L": (26, [(1, 108)]), "M": (24, [(2, 43)]), "Q": (18, [(2, 15), (2, 16)]), "H": (22, [(2, 11), (2, 12)])},
    6: {"L": (18, [(2, 68)]), "M": (16, [(4, 27)]), "Q": (24, [(4, 19)]), "H": (28, [(4, 15)])},
    7: {"L": (20, [(2, 78)]), "M": (18, [(4, 31)]), "Q": (18, [(2, 14), (4, 15)]), "H": (26, [(4, 13), (1, 14)])},
    8: {"L": (24, [(2, 97)]), "M": (22, [(2, 38), (2, 39)]), "Q": (22, [(4, 18), (2, 19)]), "H": (26, [(4, 14), (2, 15)])},
    9: {"L": (30, [(2, 116)]), "M": (22, [(3, 36), (2, 37)]), "Q": (20, [(4, 16), (4, 17)]), "H": (24, [(4, 12), (4, 13)])},
    10: {"L": (18, [(2, 68), (2, 69)]), "M": (26, [(4, 43), (1, 44)]), "Q": (24, [(6, 19), (2, 20)]), "H": (28, [(6, 15), (2, 16)])},
}

ALIGN = {
    1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30],
    6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42], 9: [6, 26, 46], 10: [6, 28, 50],
}

REMAINDER_BITS = {1: 0, 2: 7, 3: 7, 4: 7, 5: 7, 6: 7, 7: 0, 8: 0, 9: 0, 10: 0}

# error correction level indicator as it appears in the format information
EC_FORMAT = {"L": 1, "M": 0, "Q": 3, "H": 2}

G15 = 0x537
G18 = 0x1F25
G15_MASK = 0x5412


# ---------------------------------------------------------------------------
# Galois field arithmetic over GF(256), polynomial 0x11D
# ---------------------------------------------------------------------------
def _gf_mul(a, b):
    result = 0
    while b:
        if b & 1:
            result ^= a
        b >>= 1
        a <<= 1
        if a & 0x100:
            a ^= 0x11D
    return result


def _gf_pow(power):
    value = 1
    for _ in range(power):
        value = _gf_mul(value, 2)
    return value


def _poly_mul(p, q):
    out = [0] * (len(p) + len(q) - 1)
    for i, a in enumerate(p):
        if a == 0:
            continue
        for j, b in enumerate(q):
            if b:
                out[i + j] ^= _gf_mul(a, b)
    return out


def _generator(n):
    poly = [1]
    for i in range(n):
        poly = _poly_mul(poly, [1, _gf_pow(i)])
    return poly


def _ecc_bytes(data, n):
    gen = _generator(n)
    buf = list(data) + [0] * n
    for i in range(len(data)):
        coef = buf[i]
        if coef:
            for j, g in enumerate(gen):
                buf[i + j] ^= _gf_mul(g, coef)
    return buf[len(data):]


# ---------------------------------------------------------------------------
# bit buffer
# ---------------------------------------------------------------------------
class Bits(list):
    def put(self, value, length):
        for i in range(length - 1, -1, -1):
            self.append((value >> i) & 1)


def _capacity_bits(version, level):
    _, groups = RS_BLOCKS[version][level]
    return sum(count * size for count, size in groups) * 8


def _pick_version(byte_len, level):
    for version in sorted(RS_BLOCKS):
        header = 4 + (8 if version < 10 else 16)
        if header + byte_len * 8 <= _capacity_bits(version, level):
            return version
    raise SystemExit(
        "text is too long for this generator (limit is about 270 bytes)")


def _encode_data(data, version, level):
    bits = Bits()
    bits.put(4, 4)  # byte mode
    bits.put(len(data), 8 if version < 10 else 16)
    for byte in data:
        bits.put(byte, 8)

    capacity = _capacity_bits(version, level)
    if len(bits) > capacity:
        raise SystemExit("data does not fit in the chosen version")

    # terminator, at most four zero bits
    for _ in range(min(4, capacity - len(bits))):
        bits.append(0)
    # pad to a byte boundary
    while len(bits) % 8:
        bits.append(0)

    codewords = []
    for i in range(0, len(bits), 8):
        value = 0
        for bit in bits[i:i + 8]:
            value = (value << 1) | bit
        codewords.append(value)

    pad = [0xEC, 0x11]
    i = 0
    while len(codewords) < capacity // 8:
        codewords.append(pad[i % 2])
        i += 1
    return codewords


def _interleave(codewords, version, level):
    ecc_len, groups = RS_BLOCKS[version][level]
    blocks, ecc_blocks = [], []
    pos = 0
    for count, size in groups:
        for _ in range(count):
            block = codewords[pos:pos + size]
            pos += size
            blocks.append(block)
            ecc_blocks.append(_ecc_bytes(block, ecc_len))

    out = []
    for i in range(max(len(b) for b in blocks)):
        for block in blocks:
            if i < len(block):
                out.append(block[i])
    for i in range(ecc_len):
        for block in ecc_blocks:
            out.append(block[i])
    return out


# ---------------------------------------------------------------------------
# matrix
# ---------------------------------------------------------------------------
def _bch(data, poly, bits):
    value = data << bits
    while value.bit_length() - 1 >= bits:
        value ^= poly << (value.bit_length() - 1 - bits)
    return (data << bits) | value


class QR:
    def __init__(self, text, level="M"):
        self.level = level
        data = text.encode("utf-8")
        self.version = _pick_version(len(data), level)
        self.count = self.version * 4 + 17
        codewords = _encode_data(data, self.version, level)
        self.data = _interleave(codewords, self.version, level)

    # -- function patterns --------------------------------------------------
    def _blank(self):
        return [[None] * self.count for _ in range(self.count)]

    def _finder(self, row, col):
        for r in range(-1, 8):
            if not 0 <= row + r < self.count:
                continue
            for c in range(-1, 8):
                if not 0 <= col + c < self.count:
                    continue
                if (0 <= r <= 6 and c in (0, 6)) or (r in (0, 6) and 0 <= c <= 6) or (2 <= r <= 4 and 2 <= c <= 4):
                    self.m[row + r][col + c] = 1
                else:
                    self.m[row + r][col + c] = 0

    def _timing(self):
        for i in range(8, self.count - 8):
            if self.m[i][6] is None:
                self.m[i][6] = 1 if i % 2 == 0 else 0
            if self.m[6][i] is None:
                self.m[6][i] = 1 if i % 2 == 0 else 0

    def _alignment(self):
        positions = ALIGN[self.version]
        for row in positions:
            for col in positions:
                if self.m[row][col] is not None:
                    continue
                for r in range(-2, 3):
                    for c in range(-2, 3):
                        self.m[row + r][col + c] = 1 if max(abs(r), abs(c)) != 1 else 0

    def _format_areas(self):
        # reserve the format information modules so data skips them
        for i in range(9):
            if self.m[8][i] is None:
                self.m[8][i] = 0
            if self.m[i][8] is None:
                self.m[i][8] = 0
        for i in range(8):
            if self.m[8][self.count - 1 - i] is None:
                self.m[8][self.count - 1 - i] = 0
            if self.m[self.count - 1 - i][8] is None:
                self.m[self.count - 1 - i][8] = 0
        self.m[self.count - 8][8] = 1  # the dark module

        if self.version >= 7:
            for i in range(6):
                for j in range(3):
                    self.m[self.count - 11 + j][i] = 0
                    self.m[i][self.count - 11 + j] = 0

    def _version_info(self):
        if self.version < 7:
            return
        bits = _bch(self.version, G18, 12)
        for i in range(18):
            bit = (bits >> i) & 1
            self.m[self.count - 11 + i % 3][i // 3] = bit
            self.m[i // 3][self.count - 11 + i % 3] = bit

    def _format_info(self, mask):
        bits = _bch((EC_FORMAT[self.level] << 3) | mask, G15, 10) ^ G15_MASK
        for i in range(15):
            bit = (bits >> i) & 1
            if i < 6:
                self.m[i][8] = bit
            elif i < 8:
                self.m[i + 1][8] = bit
            else:
                self.m[self.count - 15 + i][8] = bit

            if i < 8:
                self.m[8][self.count - i - 1] = bit
            elif i < 9:
                self.m[8][15 - i - 1 + 1] = bit
            else:
                self.m[8][15 - i - 1] = bit
        self.m[self.count - 8][8] = 1

    # -- data ---------------------------------------------------------------
    @staticmethod
    def _mask_bit(mask, row, col):
        if mask == 0:
            return (row + col) % 2 == 0
        if mask == 1:
            return row % 2 == 0
        if mask == 2:
            return col % 3 == 0
        if mask == 3:
            return (row + col) % 3 == 0
        if mask == 4:
            return (row // 2 + col // 3) % 2 == 0
        if mask == 5:
            return (row * col) % 2 + (row * col) % 3 == 0
        if mask == 6:
            return ((row * col) % 2 + (row * col) % 3) % 2 == 0
        return ((row + col) % 2 + (row * col) % 3) % 2 == 0

    def _map_data(self, mask):
        inc = -1
        row = self.count - 1
        bit_index = 7
        byte_index = 0
        for col in range(self.count - 1, 0, -2):
            if col <= 6:
                col -= 1
            while True:
                for c in range(2):
                    if self.m[row][col - c] is None:
                        dark = 0
                        if byte_index < len(self.data):
                            dark = (self.data[byte_index] >> bit_index) & 1
                        if self._mask_bit(mask, row, col - c):
                            dark ^= 1
                        self.m[row][col - c] = dark
                        bit_index -= 1
                        if bit_index == -1:
                            byte_index += 1
                            bit_index = 7
                row += inc
                if row < 0 or self.count <= row:
                    row -= inc
                    inc = -inc
                    break

    # -- penalty ------------------------------------------------------------
    def _penalty(self):
        m, n = self.m, self.count
        score = 0

        for row in range(n):
            run = 1
            for col in range(1, n):
                if m[row][col] == m[row][col - 1]:
                    run += 1
                else:
                    if run >= 5:
                        score += 3 + (run - 5)
                    run = 1
            if run >= 5:
                score += 3 + (run - 5)

        for col in range(n):
            run = 1
            for row in range(1, n):
                if m[row][col] == m[row - 1][col]:
                    run += 1
                else:
                    if run >= 5:
                        score += 3 + (run - 5)
                    run = 1
            if run >= 5:
                score += 3 + (run - 5)

        for row in range(n - 1):
            for col in range(n - 1):
                total = m[row][col] + m[row + 1][col] + m[row][col + 1] + m[row + 1][col + 1]
                if total in (0, 4):
                    score += 3

        pattern = [1, 0, 1, 1, 1, 0, 1]
        for row in range(n):
            for col in range(n - 6):
                if [m[row][col + i] for i in range(7)] == pattern:
                    before = [m[row][col - i] for i in range(1, 5) if col - i >= 0]
                    after = [m[row][col + 7 + i] for i in range(4) if col + 7 + i < n]
                    if len(before) == 4 and not any(before):
                        score += 40
                    if len(after) == 4 and not any(after):
                        score += 40
        for col in range(n):
            for row in range(n - 6):
                if [m[row + i][col] for i in range(7)] == pattern:
                    before = [m[row - i][col] for i in range(1, 5) if row - i >= 0]
                    after = [m[row + 7 + i][col] for i in range(4) if row + 7 + i < n]
                    if len(before) == 4 and not any(before):
                        score += 40
                    if len(after) == 4 and not any(after):
                        score += 40

        dark = sum(sum(r) for r in m)
        ratio = dark * 100 // (n * n)
        score += 10 * (abs(ratio - 50) // 5)
        return score

    def build(self, mask=None):
        base = self._blank()
        self.m = base
        self._finder(0, 0)
        self._finder(self.count - 7, 0)
        self._finder(0, self.count - 7)
        self._alignment()
        self._timing()
        self._format_areas()
        self._version_info()

        if mask is None:
            best, best_score = None, None
            for candidate in range(8):
                self.m = [list(r) for r in base]
                self._map_data(candidate)
                self._format_info(candidate)
                self._version_info()
                score = self._penalty()
                if best_score is None or score < best_score:
                    best, best_score = candidate, score
            mask = best
            self.m = [list(r) for r in base]
        self._map_data(mask)
        self._format_info(mask)
        self._version_info()
        return self.m


# ---------------------------------------------------------------------------
# PNG output
# ---------------------------------------------------------------------------
def _png(path, rows, fg, bg):
    height = len(rows)
    width = len(rows[0])
    raw = bytearray()
    for row in rows:
        raw.append(0)
        for cell in row:
            raw.extend(fg if cell else bg)

    def chunk(tag, payload):
        return (struct.pack(">I", len(payload)) + tag + payload
                + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    with open(path, "wb") as handle:
        handle.write(b"\x89PNG\r\n\x1a\n")
        handle.write(chunk(b"IHDR", header))
        handle.write(chunk(b"IDAT", zlib.compress(bytes(raw), 9)))
        handle.write(chunk(b"IEND", b""))


def _rgb(value):
    value = value.lstrip("#")
    return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))


def make_png(text, path, scale=12, border=4, fg="#000000", bg="#ffffff", level="M"):
    qr = QR(text, level)
    matrix = qr.build()
    rows = []
    blank = [0] * ((len(matrix) + border * 2) * scale)
    for _ in range(border * scale):
        rows.append(list(blank))
    for row in matrix:
        line = [0] * (border * scale)
        for cell in row:
            line.extend([cell] * scale)
        line.extend([0] * (border * scale))
        for _ in range(scale):
            rows.append(list(line))
    for _ in range(border * scale):
        rows.append(list(blank))
    _png(path, rows, _rgb(fg), _rgb(bg))
    return len(matrix), qr.version


def main(argv):
    args = [a for a in argv[1:]]
    if len(args) < 2:
        raise SystemExit(__doc__.strip())
    text, path = args[0], args[1]
    opts = {"--scale": 12, "--border": 4, "--fg": "#000000", "--bg": "#ffffff", "--ecc": "M"}
    i = 2
    while i < len(args):
        key = args[i]
        if key not in opts:
            raise SystemExit("unknown option: %s" % key)
        opts[key] = args[i + 1]
        i += 2

    make_png(text, path, scale=int(opts["--scale"]), border=int(opts["--border"]),
             fg=opts["--fg"], bg=opts["--bg"], level=str(opts["--ecc"]).upper())
    print("wrote %s for %s" % (path, text))


if __name__ == "__main__":
    main(sys.argv)
