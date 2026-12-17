from __future__ import annotations

import struct
import zlib
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

# ISO/IEC 18004 纠错等级 M（字节模式），覆盖 Version 1–10（最高 213 字节，足够容纳 89 字符 iLink 登录 URL）
_VERSION_SPECS: Tuple[Tuple[int, int, Tuple[Tuple[int, int], ...]], ...] = (
    # (version, ec_codewords_per_block, ((block_count, data_codewords), ...))
    (1, 10, ((1, 16),)),
    (2, 16, ((1, 28),)),
    (3, 26, ((1, 44),)),
    (4, 18, ((2, 32),)),
    (5, 24, ((2, 43),)),
    (6, 16, ((4, 27),)),
    (7, 18, ((4, 31),)),
    (8, 22, ((2, 38), (2, 39))),
    (9, 22, ((3, 36), (2, 37))),
    (10, 26, ((4, 43), (1, 44))),
)

_ALIGNMENT_CENTERS: Tuple[Tuple[int, ...], ...] = (
    (),
    (6, 18),
    (6, 22),
    (6, 26),
    (6, 30),
    (6, 34),
    (6, 22, 38),
    (6, 24, 42),
    (6, 26, 46),
    (6, 28, 50),
)

# GF(256) 本原多项式 x^8 + x^4 + x^3 + x^2 + 1 (0x11D)
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256


def _init_gf_tables() -> None:
    val = 1
    for i in range(255):
        _GF_EXP[i] = val
        _GF_LOG[val] = i
        val <<= 1
        if val & 0x100:
            val ^= 0x11D
    for i in range(255, 512):
        _GF_EXP[i] = _GF_EXP[i - 255]


_init_gf_tables()


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator(degree: int) -> List[int]:
    poly = [1]
    for i in range(degree):
        root = _GF_EXP[i]
        nxt = [0] * (len(poly) + 1)
        for j, coef in enumerate(poly):
            nxt[j] ^= coef
            nxt[j + 1] ^= _gf_mul(coef, root)
        poly = nxt
    return poly


def _rs_remainder(data: Sequence[int], ec_len: int) -> List[int]:
    gen = _rs_generator(ec_len)
    rem = list(data) + [0] * ec_len
    for i in range(len(data)):
        factor = rem[i]
        if factor != 0:
            for j in range(1, len(gen)):
                rem[i + j] ^= _gf_mul(gen[j], factor)
    return rem[len(data) :]


def _select_version(payload_len: int) -> Tuple[int, int, Tuple[Tuple[int, int], ...]]:
    for version, ec_len, groups in _VERSION_SPECS:
        total_data_cw = sum(cnt * size for cnt, size in groups)
        count_bits = 8 if version <= 9 else 16
        # 模式指示 4 bit + 长度字段 count_bits + 数据 8*N <= 总数据位容量
        max_bytes = (total_data_cw * 8 - 4 - count_bits) // 8
        if payload_len <= max_bytes:
            return version, ec_len, groups
    raise ValueError(f"QR payload too long ({payload_len} bytes; max 213 bytes)")


def _encode_data_codewords(payload: bytes, version: int, total_data_cw: int) -> List[int]:
    bits: List[int] = []

    def append_bits(value: int, width: int) -> None:
        for shift in range(width - 1, -1, -1):
            bits.append((value >> shift) & 1)

    # 字节模式指示符 0100
    append_bits(0b0100, 4)
    append_bits(len(payload), 8 if version <= 9 else 16)
    for b in payload:
        append_bits(b, 8)

    capacity_bits = total_data_cw * 8
    terminator = min(4, capacity_bits - len(bits))
    append_bits(0, terminator)
    while len(bits) % 8 != 0:
        bits.append(0)

    codewords = []
    for i in range(0, len(bits), 8):
        byte_val = 0
        for bit in bits[i : i + 8]:
            byte_val = (byte_val << 1) | bit
        codewords.append(byte_val)

    pad_cycle = (0xEC, 0x11)
    pad_idx = 0
    while len(codewords) < total_data_cw:
        codewords.append(pad_cycle[pad_idx])
        pad_idx ^= 1
    return codewords


def _interleave_blocks(
    data_cw: Sequence[int],
    ec_len: int,
    groups: Tuple[Tuple[int, int], ...],
) -> List[int]:
    data_blocks: List[List[int]] = []
    ec_blocks: List[List[int]] = []
    offset = 0
    for count, size in groups:
        for _ in range(count):
            blk = list(data_cw[offset : offset + size])
            offset += size
            data_blocks.append(blk)
            ec_blocks.append(_rs_remainder(blk, ec_len))

    result: List[int] = []
    max_data_len = max(len(b) for b in data_blocks)
    for i in range(max_data_len):
        for blk in data_blocks:
            if i < len(blk):
                result.append(blk[i])
    for i in range(ec_len):
        for blk in ec_blocks:
            result.append(blk[i])
    return result


def _format_bits_ecc_m(mask: int) -> int:
    # ISO/IEC 18004 Table 12: ECC Level M 编码为 00
    data = (0b00 << 3) | mask
    rem = data << 10
    for bit in range(14, 9, -1):
        if rem & (1 << bit):
            rem ^= 0x537 << (bit - 10)
    return ((data << 10) | rem) ^ 0x5412


def _version_bits(version: int) -> int:
    rem = version << 12
    for bit in range(17, 11, -1):
        if rem & (1 << bit):
            rem ^= 0x1F25 << (bit - 12)
    return (version << 12) | rem


def _mask_predicate(mask: int, r: int, c: int) -> bool:
    if mask == 0:
        return (r + c) % 2 == 0
    if mask == 1:
        return r % 2 == 0
    if mask == 2:
        return c % 3 == 0
    if mask == 3:
        return (r + c) % 3 == 0
    if mask == 4:
        return ((r // 2) + (c // 3)) % 2 == 0
    if mask == 5:
        return ((r * c) % 2) + ((r * c) % 3) == 0
    if mask == 6:
        return (((r * c) % 2) + ((r * c) % 3)) % 2 == 0
    return (((r + c) % 2) + ((r * c) % 3)) % 2 == 0


def _build_base_matrix(version: int) -> Tuple[List[List[int]], List[List[bool]]]:
    size = 17 + 4 * version
    modules = [[0] * size for _ in range(size)]
    reserved = [[False] * size for _ in range(size)]

    def set_fn(r: int, c: int, dark: int) -> None:
        modules[r][c] = dark
        reserved[r][c] = True

    # 三个定位符与分隔符
    for top, left in ((0, 0), (0, size - 7), (size - 7, 0)):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = top + dr, left + dc
                if 0 <= r < size and 0 <= c < size:
                    in_outer = 0 <= dr <= 6 and 0 <= dc <= 6
                    on_border = dr in (0, 6) or dc in (0, 6)
                    in_center = 2 <= dr <= 4 and 2 <= dc <= 4
                    set_fn(r, c, 1 if (in_outer and (on_border or in_center)) else 0)

    # 定时图案
    for i in range(8, size - 8):
        bit = 1 if i % 2 == 0 else 0
        if not reserved[6][i]:
            set_fn(6, i, bit)
        if not reserved[i][6]:
            set_fn(i, 6, bit)

    # 校正图案（Version >= 2）
    centers = _ALIGNMENT_CENTERS[version - 1]
    for cr in centers:
        for cc in centers:
            if reserved[cr][cc]:
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    dark = 1 if max(abs(dr), abs(dc)) in (0, 2) else 0
                    set_fn(cr + dr, cc + dc, dark)

    # 固定暗模块
    set_fn(size - 8, 8, 1)

    # 预留格式信息区域（掩码选定后回填）
    for i in range(9):
        if i != 6:
            reserved[8][i] = True
            reserved[i][8] = True
    for i in range(8):
        reserved[8][size - 1 - i] = True
        reserved[size - 1 - i][8] = True

    # 版本信息区域（Version >= 7）
    if version >= 7:
        vbits = _version_bits(version)
        for i in range(18):
            bit = (vbits >> i) & 1
            r = i // 3
            c = size - 11 + (i % 3)
            set_fn(r, c, bit)
            set_fn(c, r, bit)

    return modules, reserved


def _apply_format_bits(modules: List[List[int]], mask: int) -> None:
    size = len(modules)
    fbits = _format_bits_ecc_m(mask)

    # 副本 1：左上定位符周围（bit 14 -> 0）
    tl_coords = (
        (8, 0),
        (8, 1),
        (8, 2),
        (8, 3),
        (8, 4),
        (8, 5),
        (8, 7),
        (8, 8),
        (7, 8),
        (5, 8),
        (4, 8),
        (3, 8),
        (2, 8),
        (1, 8),
        (0, 8),
    )
    for idx, (r, c) in enumerate(tl_coords):
        modules[r][c] = (fbits >> (14 - idx)) & 1

    # 副本 2：左下竖条（bit 14 -> 8）与右上横条（bit 7 -> 0）
    for i in range(7):
        modules[size - 1 - i][8] = (fbits >> (14 - i)) & 1
    for i in range(8):
        modules[8][size - 8 + i] = (fbits >> (7 - i)) & 1


def _place_codewords(
    modules: List[List[int]],
    reserved: List[List[bool]],
    codewords: Sequence[int],
) -> None:
    size = len(modules)
    bit_stream: List[int] = []
    for cw in codewords:
        for shift in range(7, -1, -1):
            bit_stream.append((cw >> shift) & 1)

    bit_idx = 0
    col = size - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        row_range = range(size - 1, -1, -1) if upward else range(size)
        for row in row_range:
            for dc in (0, -1):
                c = col + dc
                if not reserved[row][c]:
                    modules[row][c] = bit_stream[bit_idx] if bit_idx < len(bit_stream) else 0
                    bit_idx += 1
        col -= 2
        upward = not upward


def _penalty_score(modules: List[List[int]]) -> int:
    size = len(modules)
    score = 0

    # 规则 1：同行/同列连续 5 个以上同色块
    for line in modules:
        run_color = line[0]
        run_len = 1
        for cell in line[1:]:
            if cell == run_color:
                run_len += 1
            else:
                if run_len >= 5:
                    score += 3 + (run_len - 5)
                run_color = cell
                run_len = 1
        if run_len >= 5:
            score += 3 + (run_len - 5)

    for c in range(size):
        run_color = modules[0][c]
        run_len = 1
        for r in range(1, size):
            cell = modules[r][c]
            if cell == run_color:
                run_len += 1
            else:
                if run_len >= 5:
                    score += 3 + (run_len - 5)
                run_color = cell
                run_len = 1
        if run_len >= 5:
            score += 3 + (run_len - 5)

    # 规则 2：2x2 同色块
    for r in range(size - 1):
        row_a = modules[r]
        row_b = modules[r + 1]
        for c in range(size - 1):
            v = row_a[c]
            if v == row_a[c + 1] == row_b[c] == row_b[c + 1]:
                score += 3

    # 规则 3：类定位符 1:1:3:1:1 序列
    pat_a = (1, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0)
    pat_b = (0, 0, 0, 0, 1, 0, 1, 1, 1, 0, 1)
    for r in range(size):
        row = modules[r]
        for c in range(size - 10):
            seg = tuple(row[c : c + 11])
            if seg == pat_a or seg == pat_b:
                score += 40
    for c in range(size):
        for r in range(size - 10):
            seg = tuple(modules[r + k][c] for k in range(11))
            if seg == pat_a or seg == pat_b:
                score += 40

    # 规则 4：暗模块占比偏离 50%
    dark_count = sum(sum(row) for row in modules)
    total = size * size
    deviation = abs((dark_count * 100 // total) - 50) // 5
    score += deviation * 10
    return score


def encode_qr_matrix(text: str) -> List[List[int]]:
    payload = text.encode("utf-8")
    version, ec_len, groups = _select_version(len(payload))
    total_data_cw = sum(cnt * size for cnt, size in groups)
    data_cw = _encode_data_codewords(payload, version, total_data_cw)
    final_cw = _interleave_blocks(data_cw, ec_len, groups)

    base, reserved = _build_base_matrix(version)
    _place_codewords(base, reserved, final_cw)

    size = len(base)
    best_matrix: Optional[List[List[int]]] = None
    best_score = 1 << 30
    for mask in range(8):
        cand = [row[:] for row in base]
        for r in range(size):
            for c in range(size):
                if not reserved[r][c] and _mask_predicate(mask, r, c):
                    cand[r][c] ^= 1
        _apply_format_bits(cand, mask)
        sc = _penalty_score(cand)
        if sc < best_score:
            best_score = sc
            best_matrix = cand
    assert best_matrix is not None
    return best_matrix


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def render_matrix_to_png_bytes(
    matrix: Sequence[Sequence[int]],
    scale: int = 10,
    border: int = 4,
) -> bytes:
    if scale < 1 or border < 0:
        raise ValueError("scale must be >= 1 and border must be >= 0")
    modules_n = len(matrix)
    dim = (modules_n + 2 * border) * scale
    white_row = b"\x00" + (b"\xFF" * dim)

    raw_rows: List[bytes] = []
    for _ in range(border * scale):
        raw_rows.append(white_row)

    quiet_px = b"\xFF" * (border * scale)
    dark_px = b"\x00" * scale
    light_px = b"\xFF" * scale
    for row in matrix:
        body = b"".join(dark_px if cell else light_px for cell in row)
        scanline = b"\x00" + quiet_px + body + quiet_px
        for _ in range(scale):
            raw_rows.append(scanline)

    for _ in range(border * scale):
        raw_rows.append(white_row)

    # 8-bit 灰度 PNG（color_type=0），无需任何第三方图像库且兼容全平台预览器与 pyzbar
    ihdr = struct.pack(">IIBBBBB", dim, dim, 8, 0, 0, 0, 0)
    compressed = zlib.compress(b"".join(raw_rows), level=9)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", compressed)
        + _png_chunk(b"IEND", b"")
    )


def save_qr_png(
    text: str,
    output_path: Path,
    scale: int = 10,
    border: int = 4,
    verify: bool = True,
) -> Tuple[Path, bool]:
    matrix = encode_qr_matrix(text)
    png_bytes = render_matrix_to_png_bytes(matrix, scale=scale, border=border)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = output_path.with_suffix(output_path.suffix + ".tmp")
    tmp_path.write_bytes(png_bytes)
    tmp_path.replace(output_path)

    verified = False
    if verify:
        verified = verify_qr_png(output_path, expected_text=text)
    return output_path, verified


def verify_qr_png(png_path: Path, expected_text: str) -> bool:
    # 若运行环境已预装 pyzbar + Pillow（如 Gemini PA 沙盒），反解核验二维码无损
    try:
        from PIL import Image
        from pyzbar.pyzbar import decode as zbar_decode
    except ImportError:
        return False

    with Image.open(png_path) as img:
        decoded = zbar_decode(img)
    if not decoded:
        raise RuntimeError(f"QR verification failed: pyzbar could not decode {png_path}")
    actual = decoded[0].data.decode("utf-8", errors="replace")
    if actual != expected_text:
        raise RuntimeError("QR verification mismatch between encoded URL and decoded PNG")
    return True
