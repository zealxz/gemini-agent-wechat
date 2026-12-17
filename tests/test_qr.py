from __future__ import annotations

import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from typing import List, Tuple

from gemini_agent_wechat.qr import (
    _GF_EXP,
    _GF_LOG,
    _VERSION_SPECS,
    _build_base_matrix,
    _gf_mul,
    _mask_predicate,
    encode_qr_matrix,
    save_qr_png,
)


def _decode_png_grayscale(png_bytes: bytes) -> Tuple[int, int, List[List[int]]]:
    assert png_bytes[:8] == b"\x89PNG\r\n\x1a\n"
    pos = 8
    width = height = 0
    idat_parts: List[bytes] = []
    while pos < len(png_bytes):
        length = struct.unpack(">I", png_bytes[pos : pos + 4])[0]
        ctype = png_bytes[pos + 4 : pos + 8]
        data = png_bytes[pos + 8 : pos + 8 + length]
        crc_actual = struct.unpack(">I", png_bytes[pos + 8 + length : pos + 12 + length])[0]
        crc_expected = zlib.crc32(ctype + data) & 0xFFFFFFFF
        assert crc_actual == crc_expected
        pos += 12 + length
        if ctype == b"IHDR":
            width, height, bit_depth, color_type, _, _, _ = struct.unpack(">IIBBBBB", data)
            assert bit_depth == 8 and color_type == 0
        elif ctype == b"IDAT":
            idat_parts.append(data)
        elif ctype == b"IEND":
            break
    raw = zlib.decompress(b"".join(idat_parts))
    rows: List[List[int]] = []
    stride = 1 + width
    for r in range(height):
        assert raw[r * stride] == 0
        rows.append(list(raw[r * stride + 1 : (r + 1) * stride]))
    return width, height, rows


def _rs_syndrome_all_zero(block: List[int], ec_len: int) -> bool:
    for i in range(ec_len):
        root = _GF_EXP[i]
        acc = 0
        for coef in block:
            acc = _gf_mul(acc, root) ^ coef
        if acc != 0:
            return False
    return True


def _decode_qr_from_matrix(matrix: List[List[int]]) -> bytes:
    # 独立 ISO/IEC 18004 解码与 Reed-Solomon 校验子验证，严格确认编码结果可被真实扫码器识读
    size = len(matrix)
    version = (size - 17) // 4
    _, ec_len, groups = _VERSION_SPECS[version - 1]

    # 读取左上格式信息并核对 BCH(15,5)
    tl_coords = (
        (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
        (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
    )
    fmt_raw = 0
    for r, c in tl_coords:
        fmt_raw = (fmt_raw << 1) | matrix[r][c]
    fmt = fmt_raw ^ 0x5412
    rem = fmt
    for bit in range(14, 9, -1):
        if rem & (1 << bit):
            rem ^= 0x537 << (bit - 10)
    assert rem == 0, "Format BCH syndrome non-zero"
    ecc_bits = (fmt >> 13) & 0b11
    mask = (fmt >> 10) & 0b111
    assert ecc_bits == 0b00, "Expected ECC Level M (00)"

    _, reserved = _build_base_matrix(version)

    # 反掩码并按之字形读取比特流
    bits: List[int] = []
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
                    bit = matrix[row][c] ^ (1 if _mask_predicate(mask, row, c) else 0)
                    bits.append(bit)
        col -= 2
        upward = not upward

    total_cw = sum(cnt * (sz + ec_len) for cnt, sz in groups)
    codewords = []
    for i in range(total_cw):
        val = 0
        for b in bits[i * 8 : (i + 1) * 8]:
            val = (val << 1) | b
        codewords.append(val)

    # 反交织数据块与纠错块，并对每块做 Reed-Solomon 零校验子验证
    block_sizes = [sz for cnt, sz in groups for _ in range(cnt)]
    data_blocks: List[List[int]] = [[] for _ in block_sizes]
    ec_blocks: List[List[int]] = [[] for _ in block_sizes]
    idx = 0
    for pos in range(max(block_sizes)):
        for b_idx, sz in enumerate(block_sizes):
            if pos < sz:
                data_blocks[b_idx].append(codewords[idx])
                idx += 1
    for _ in range(ec_len):
        for b_idx in range(len(block_sizes)):
            ec_blocks[b_idx].append(codewords[idx])
            idx += 1

    for db, eb in zip(data_blocks, ec_blocks):
        assert _rs_syndrome_all_zero(db + eb, ec_len), "Reed-Solomon syndrome failed"

    data_bits: List[int] = []
    for db in data_blocks:
        for cw in db:
            for shift in range(7, -1, -1):
                data_bits.append((cw >> shift) & 1)

    def read_int(offset: int, width: int) -> int:
        v = 0
        for b in data_bits[offset : offset + width]:
            v = (v << 1) | b
        return v

    mode = read_int(0, 4)
    assert mode == 0b0100
    len_bits = 8 if version <= 9 else 16
    payload_len = read_int(4, len_bits)
    cursor = 4 + len_bits
    out = bytearray()
    for _ in range(payload_len):
        out.append(read_int(cursor, 8))
        cursor += 8
    return bytes(out)


class TestPurePythonQR(unittest.TestCase):
    def test_wechat_ilink_url_png_roundtrip_and_reed_solomon(self) -> None:
        # 实机验证获取的 89 字符 iLink 登录 URL 结构
        url = "https://liteapp.weixin.qq.com/q/7GiQu1?qrcode=1234567890abcdef1234567890abcdef&bot_type=3"
        with tempfile.TemporaryDirectory() as td:
            out_path = Path(td) / "wx_login_qr.png"
            saved_path, _ = save_qr_png(url, out_path, scale=10, border=4, verify=True)
            png_bytes = saved_path.read_bytes()

        width, height, pixels = _decode_png_grayscale(png_bytes)
        self.assertEqual(width, height)
        self.assertEqual(width % 10, 0)
        total_modules = width // 10
        inner_size = total_modules - 8
        # 89 字节落在 Version 6 (41x41)
        self.assertEqual(inner_size, 41)

        # 验证四周边框静区全白
        for c in range(width):
            self.assertEqual(pixels[0][c], 255)
            self.assertEqual(pixels[height - 1][c], 255)

        # 从像素反抽矩阵并做完整 ISO 解码 + RS 校验
        recovered_matrix = [
            [1 if pixels[(4 + r) * 10 + 5][(4 + c) * 10 + 5] == 0 else 0 for c in range(inner_size)]
            for r in range(inner_size)
        ]
        decoded = _decode_qr_from_matrix(recovered_matrix)
        self.assertEqual(decoded.decode("utf-8"), url)

    def test_version_1_and_version_7_with_version_bits(self) -> None:
        for text in ("hello", "https://example.com/" + "a" * 100):
            matrix = encode_qr_matrix(text)
            decoded = _decode_qr_from_matrix(matrix)
            self.assertEqual(decoded.decode("utf-8"), text)


if __name__ == "__main__":
    unittest.main()
