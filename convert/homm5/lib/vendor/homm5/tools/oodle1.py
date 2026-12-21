"""Oodle1 decompression -- the codec Granny packs GR2 sections with in HoMM5.

This is a Python port of `vendor/homm5-editor-main/src/format/oodle.ts`, which is
itself written from the open specification at github.com/LunaticInAHat/liboodle
(Unlicense) and then corrected against the game's own `bin/granny2.dll`
(disassembly anchor: `0x50046540`, `cmp ax, [esi+8]` -- see SymbolCoder.decode).

Why this port exists: every file under `bin/Skeletons/` and about a sixth of
`bin/animations/` is Oodle1-packed, so without it the bone hierarchy and every
clip are unreadable. The alternative -- calling GrannyDecompressData in the
game's 32-bit `granny2.dll` -- would put a foreign binary in the pipeline.

Verification is NOT "it did not throw" (the upstream notes record a decoder that
threw nothing and corrupted everything). The checks that matter live in
`tools/gr2_selftest.py`:
  * GR2 header arithmetic (headerSize == 88 + 44*sectionCount),
  * the type tree's member NAMES come out of the LAST decompressed stream, so
    readable field names prove that stream decoded,
  * skin bind matrices recompose against the bone transforms.

Evidence: homm5/notes/01-formats.md §3.
"""

from __future__ import annotations

import struct


class OodleHeader:
    __slots__ = ('literal_alphabet_size', 'window_size', 'unique_literals',
                 'largest_1k_offset', 'unique_repeat_lengths')

    def __init__(self, literal_alphabet_size, window_size, unique_literals,
                 largest_1k_offset, unique_repeat_lengths):
        self.literal_alphabet_size = literal_alphabet_size
        self.window_size = window_size
        self.unique_literals = unique_literals
        self.largest_1k_offset = largest_1k_offset
        self.unique_repeat_lengths = unique_repeat_lengths

    def __repr__(self):
        return ('OodleHeader(literals=%d, window=%d, unique=%d, largest1K=%d, '
                'repeat=%s)' % (self.literal_alphabet_size, self.window_size,
                                self.unique_literals, self.largest_1k_offset,
                                list(self.unique_repeat_lengths)))


def read_oodle_header(buf, at):
    """Read one 12-byte Oodle1 stream header."""
    w0, w1, w2 = struct.unpack_from('<III', buf, at)
    return OodleHeader(
        literal_alphabet_size=w0 & 0x1ff,
        window_size=w0 >> 9,
        unique_literals=w1 & 0x1ff,
        # Stored as a byte offset, always a multiple of 1024, and used as a
        # count of kilobytes: as a byte count it would exceed the coder's
        # alphabet (11264 for an alphabet of 257) and the coder would never
        # learn a symbol at all.
        largest_1k_offset=((w1 >> 9) & 0xfffff) >> 10,
        unique_repeat_lengths=((w2 >> 24) & 0xff, (w2 >> 16) & 0xff,
                               (w2 >> 8) & 0xff, w2 & 0xff),
    )


ONE = 0x4000  # fixed-point 1.0 for the symbol coder's spans


class BitStream:
    """The arithmetic coder's bit reader with the '7+1 split'.

    `register` is the value, `modulus` the full scale it is measured against.
    Both stay below 2**31, so plain Python ints are exact.
    """

    __slots__ = ('input', 'at', 'register', 'modulus', 'held')

    def __init__(self, data, start):
        self.input = data
        self.at = start
        first = self._next_byte()
        self.register = first >> 1
        self.held = first & 1
        self.modulus = 0x80

    @property
    def position(self):
        return self.at

    def _next_byte(self):
        # Reading past the end yields zeroes: the spec pads the input, and the
        # last symbols routinely need bytes that were never written.
        b = self.input[self.at] if self.at < len(self.input) else 0
        self.at += 1
        return b

    def _ingest(self):
        while self.modulus <= 0x800000:
            b = self._next_byte()
            # The held-back bit first, then seven bits of the new byte.
            self.register = self.register * 2 + self.held
            self.register = self.register * 128 + (b >> 1)
            self.held = b & 1
            self.modulus *= 256

    def peek(self, f):
        self._ingest()
        scale = self.modulus // f
        v = self.register // scale
        return f - 1 if v >= f else v

    def consume(self, low, span, f):
        scale = self.modulus // f
        scaled = low * scale
        self.register -= scaled
        if low < f - span:
            self.modulus = span * scale
        else:
            self.modulus -= scaled

    def get(self, f):
        if f <= 1:
            return 0
        self._ingest()
        scale = self.modulus // f
        z = self.register // scale
        if z >= f:
            z = f - 1
        scaled = z * scale
        self.register -= scaled
        if z < f - 1:
            self.modulus = scale
        else:
            self.modulus -= scaled
        return z


class SymbolCoder:
    """One adaptive arithmetic symbol coder (escape + active + probationary)."""

    __slots__ = ('symbols', 'spans', 'weights', 'total', 'next_renormalize',
                 'decay_threshold', 'renormalize_interval', 'rapid_interval',
                 'highest', 'highest_at_renormalize', 'unique_symbols')

    def __init__(self, alphabet_size, unique_symbols):
        self.unique_symbols = unique_symbols
        size = alphabet_size + 2
        self.symbols = [0] * size
        self.weights = [0] * size
        self.spans = [ONE] * size
        self.spans[0] = 0
        self.weights[0] = 4
        self.total = 4
        self.next_renormalize = 8
        self.decay_threshold = max(256, min((alphabet_size - 1) * 32, 15160))
        # max(128, min(...)) and NOT a clamp: the two differ exactly when the
        # upper bound falls below 128, which happens for the four-symbol
        # byte-offset coder. That coder runs on every match, so renormalizing it
        # a third too often drifts out of step with the encoder.
        self.renormalize_interval = max(
            128, min((alphabet_size - 1) * 2, self.decay_threshold // 2 - 32))
        self.rapid_interval = 4
        self.highest = 0
        self.highest_at_renormalize = 0

    def _decay(self):
        weights = self.weights
        symbols = self.symbols
        weights[0] //= 2
        self.total = weights[0]
        heaviest = 0
        heaviest_at = 0
        i = 1
        while i <= self.highest:
            while weights[i] <= 1:
                if i < self.highest:
                    weights[i] = weights[self.highest]
                    weights[self.highest] = 0
                    symbols[i] = symbols[self.highest]
                    self.highest -= 1
                else:
                    weights[i] = 0
                    self.highest -= 1
                    break
            weights[i] //= 2
            self.total += weights[i]
            if weights[i] > heaviest:
                heaviest = weights[i]
                heaviest_at = i
            i += 1
        if heaviest and heaviest_at != self.highest:
            h = self.highest
            weights[h], weights[heaviest_at] = weights[heaviest_at], weights[h]
            symbols[h], symbols[heaviest_at] = symbols[heaviest_at], symbols[h]
        # Keep escaping possible while symbols remain unlearned.
        if self.highest != self.unique_symbols and weights[0] == 0:
            weights[0] = 1
            self.total += 1

    def _renormalize(self):
        weights = self.weights
        spans = self.spans
        # Scaled by 0x20000 rather than 0x4000 and divided back down by 8: the
        # extra three bits keep integer division from collapsing small weights
        # to a zero-width span.
        q = 0x20000 // self.total
        spans[0] = 0
        acc = (weights[0] * q) // 8
        for i in range(1, self.highest + 1):
            spans[i] = acc
            acc += (weights[i] * q) // 8
        if self.rapid_interval * 2 < self.renormalize_interval:
            self.rapid_interval *= 2
            self.next_renormalize = self.total + self.rapid_interval
        else:
            self.next_renormalize = self.total + self.renormalize_interval
        self.highest_at_renormalize = self.highest
        for i in range(self.highest + 1, len(spans)):
            spans[i] = ONE

    def decode(self, bits, effective_alphabet):
        if self.total >= self.next_renormalize:
            # Decay is gated on the RENORMALIZATION THRESHOLD, not on the live
            # total -- granny2.dll compares the threshold (0x50046540,
            # `cmp ax, [esi+8]` with ax = nextRenormalize).
            if self.next_renormalize >= self.decay_threshold:
                self._decay()
            self._renormalize()
        z = bits.peek(ONE)
        spans = self.spans
        weights = self.weights
        symbols = self.symbols
        # Spans are cumulative and sorted; binary search for the last one whose
        # start is <= z (a linear scan is what made the reference port slow).
        lo = 0
        hi = self.highest_at_renormalize + 1
        while lo < hi:
            mid = (lo + hi + 1) >> 1
            if spans[mid] <= z:
                lo = mid
            else:
                hi = mid - 1
        i = lo
        bits.consume(spans[i], spans[i + 1] - spans[i], ONE)
        weights[i] += 1
        self.total += 1
        if i != 0:
            return symbols[i]
        # Escape: a probationary symbol costs one bit plus its index; anything
        # else is a symbol never seen before, read out at full width.
        if self.highest != self.highest_at_renormalize and bits.get(2):
            j = bits.get(self.highest - self.highest_at_renormalize) \
                + self.highest_at_renormalize + 1
            weights[j] += 2
            self.total += 2
            return symbols[j]
        self.highest += 1
        symbols[self.highest] = bits.get(effective_alphabet)
        # Two rather than one, so a symbol just learned survives the next decay.
        weights[self.highest] += 2
        self.total += 2
        if self.highest == self.unique_symbols:
            self.total -= weights[0]
            weights[0] = 0
        return symbols[self.highest]


# Length code -> match length. Codes above 60 jump: there is no 62..127.
LENGTH_TABLE = [0] * 65
for _c in range(1, 61):
    LENGTH_TABLE[_c] = _c + 1
LENGTH_TABLE[61] = 128
LENGTH_TABLE[62] = 192
LENGTH_TABLE[63] = 256
LENGTH_TABLE[64] = 512

ONE_BYTE_ALPHABET = 4  # offsets are (1k * 1024) + (4b * 4) + 1b


class OodleError(Exception):
    pass


def decompress_stream(bits, header, out, start, length):
    """Decompress one stream into `out` at `start`, for `length` bytes."""
    literals = header.literal_alphabet_size
    window_size = header.window_size
    unique_literals = header.unique_literals
    unique_repeat_lengths = header.unique_repeat_lengths

    # Literals are coded by output position mod 4 -- a cheap stand-in for the
    # column of a table, and the reason a structure array compresses at all.
    literal_coders = [SymbolCoder(literals, unique_literals) for _ in range(4)]
    # 65 length coders, chosen by the PREVIOUS length code, in four banks of 16.
    length_coders = []
    for bank in range(4):
        for _ in range(16):
            length_coders.append(SymbolCoder(65, unique_repeat_lengths[bank]))
    length_coders.append(SymbolCoder(65, unique_repeat_lengths[3]))
    byte_offset_coder = SymbolCoder(ONE_BYTE_ALPHABET, ONE_BYTE_ALPHABET)
    quad_alphabet = min(256, window_size // 4 + 1)
    quad_offset_coders = [SymbolCoder(quad_alphabet, quad_alphabet)
                          for _ in range(256)]
    kilo_alphabet = window_size // 1024 + 1
    kilo_offset_coder = SymbolCoder(kilo_alphabet, header.largest_1k_offset + 1)

    # Counted from the start of THIS stream, not of the section: Granny builds a
    # fresh compressor per data-width run. The output buffer, though, is SHARED,
    # and a match may reach back over the boundary into the run before it.
    end = length
    produced = 0
    length_code = 0
    while produced < end:
        length_code = length_coders[length_code].decode(bits, 65)
        if length_code == 0:
            out[start + produced] = literal_coders[produced & 3].decode(bits, literals)
            produced += 1
            continue
        match_length = LENGTH_TABLE[length_code]
        # Offsets can only reach back as far as there IS output; the alphabets
        # narrow with the window, so encoder and decoder must agree on
        # `produced` exactly.
        reach = window_size if produced > window_size else produced
        byte = byte_offset_coder.decode(bits, ONE_BYTE_ALPHABET) + 1
        kilo = kilo_offset_coder.decode(bits, reach // 1024 + 1)
        quad = quad_offset_coders[kilo].decode(
            bits, min(256, reach // 4 + 1))
        offset = kilo * 1024 + quad * 4 + byte
        if offset > start + produced:
            raise OodleError('match at %d reaches %d back, before the section'
                             % (start + produced, offset))
        # Byte at a time on purpose: a match may overlap its own tail (offset 1
        # repeating a byte is how runs are coded), so a block copy is wrong.
        src = start + produced - offset
        stop = produced + match_length
        if stop > end:
            stop = end
        while produced < stop:
            out[start + produced] = out[src]
            produced += 1
            src += 1
    return bits.position


def decompress_section(data, offset, compressed_size, raw_size, stop0, stop1):
    """Decompress a whole GR2 section (three width runs, one bit reader)."""
    headers = [read_oodle_header(data, offset + i * 12) for i in range(3)]
    lengths = [stop0, stop1 - stop0, raw_size - stop1]
    if any(n < 0 for n in lengths) or stop1 > raw_size:
        raise OodleError('section stops (%d, %d) do not fit %d bytes'
                         % (stop0, stop1, raw_size))
    out = bytearray(raw_size)
    # ONE bit reader across all three streams: the arithmetic coder never
    # flushes between them, so a transition lands mid-byte and only the symbol
    # coders start fresh.
    bits = BitStream(data, offset + 36)
    written = 0
    for i in range(3):
        length = lengths[i]
        if length == 0:
            continue
        decompress_stream(bits, headers[i], out, written, length)
        written += length
        if bits.position > offset + compressed_size + 8:
            raise OodleError('stream %d read past the end of the section' % i)
    return bytes(out)
