# -*- coding: utf-8 -*-
"""最小二维码编码器（byte 模式 / 纠错等级 M / 版本 1~6）—— 纯标准库，零依赖。

只用来给扫码登录的二维码图兜底（网易云登录要自己把链接画成二维码）：
qrcode 库没装 / 装不上时也能出图，不用再让玩家折腾 pip。

用法：
    from nr.qr_mini import make_png
    png_bytes = make_png("https://music.163.com/login?codekey=xxxx")
"""
import struct
import zlib

_PAD0, _PAD1 = 0xEC, 0x11
# 纠错等级 M：版本 → (块数, 每块总码字数, 每块数据码字数)
_BLOCKS = {
    1: (1, 26, 16), 2: (1, 44, 28), 3: (1, 70, 44),
    4: (2, 50, 32), 5: (2, 67, 43), 6: (4, 43, 27),
}
# 纠错等级 M：版本 → byte 模式最大字节数（已扣掉模式/长度头）
_CAP = {1: 14, 2: 26, 3: 42, 4: 62, 5: 84, 6: 106}
# 校正图形中心坐标（版本 1 没有）
_ALIGN = {1: (), 2: (6, 18), 3: (6, 22), 4: (6, 26), 5: (6, 30), 6: (6, 34)}
# 纠错等级 M 的格式信息编码 = 0b00
_ECC_BITS = 0
_G15 = 0b10100110111
_G15_MASK = 0b101010000010010


def _gf_tables():
    exp = [0] * 512
    log = [0] * 256
    x = 1
    for i in range(255):
        exp[i] = x
        log[x] = i
        x <<= 1
        if x & 0x100:
            x ^= 0x11D
    for i in range(255, 512):
        exp[i] = exp[i - 255]
    return exp, log


_GF_EXP, _GF_LOG = _gf_tables()


def _rs_generator(n):
    """(x - a^0)(x - a^1)…(x - a^(n-1)) 的系数（最高次在前）。"""
    poly = [1]
    for i in range(n):
        nxt = [0] * (len(poly) + 1)
        for j, c in enumerate(poly):
            nxt[j] ^= c
            if c:
                nxt[j + 1] ^= _GF_EXP[(_GF_LOG[c] + i) % 255]
        poly = nxt
    return poly


def _rs_ecc(data, n):
    """data 后补 n 个 Reed-Solomon 纠错码字。"""
    gen = _rs_generator(n)
    rem = list(data) + [0] * n
    for i in range(len(data)):
        coef = rem[i]
        if not coef:
            continue
        lc = _GF_LOG[coef]
        for j in range(1, len(gen)):
            if gen[j]:
                rem[i + j] ^= _GF_EXP[lc + _GF_LOG[gen[j]]]
    return rem[len(data):]


def _encode(payload, version):
    """把字节串编成最终码字序列（数据块 + 纠错块交错）。"""
    blocks, _total, data_cw = _BLOCKS[version]
    limit = blocks * data_cw * 8
    bits = []

    def put(val, n):
        for i in range(n - 1, -1, -1):
            bits.append((val >> i) & 1)

    put(0b0100, 4)               # byte 模式
    put(len(payload), 8)         # 版本 1~9：长度 8 位
    for b in payload:
        put(b, 8)
    if len(bits) > limit:
        raise ValueError("内容太长（%d 字节放不进版本 %d）" % (len(payload), version))
    for _ in range(min(4, limit - len(bits))):
        bits.append(0)           # 终止符
    while len(bits) % 8:
        bits.append(0)           # 补到整字节
    data = bytearray()
    for i in range(0, len(bits), 8):
        v = 0
        for b in bits[i:i + 8]:
            v = (v << 1) | b
        data.append(v)
    k = 0
    while len(data) < blocks * data_cw:
        data.append(_PAD0 if k % 2 == 0 else _PAD1)
        k += 1

    ecc_n = _total - data_cw
    dc, ec = [], []
    for i in range(blocks):
        chunk = list(data[i * data_cw:(i + 1) * data_cw])
        dc.append(chunk)
        ec.append(_rs_ecc(chunk, ecc_n))
    out = []
    for i in range(data_cw):
        for b in dc:
            out.append(b[i])
    for i in range(ecc_n):
        for b in ec:
            out.append(b[i])
    return out


def _bch_format(data):
    d = data << 10
    while d.bit_length() >= _G15.bit_length():
        d ^= _G15 << (d.bit_length() - _G15.bit_length())
    return ((data << 10) | d) ^ _G15_MASK


def _base_matrix(version):
    """功能图形（定位/分隔/时序/校正/格式信息区留空 None 待填）。"""
    size = 17 + 4 * version
    m = [[None] * size for _ in range(size)]

    def finder(row, col):
        for r in range(-1, 8):
            rr = row + r
            if rr < 0 or rr >= size:
                continue
            for c in range(-1, 8):
                cc = col + c
                if cc < 0 or cc >= size:
                    continue
                dark = ((0 <= r <= 6 and c in (0, 6))
                        or (0 <= c <= 6 and r in (0, 6))
                        or (2 <= r <= 4 and 2 <= c <= 4))
                m[rr][cc] = 1 if dark else 0

    finder(0, 0)
    finder(size - 7, 0)
    finder(0, size - 7)

    pos = _ALIGN[version]
    for r0 in pos:
        for c0 in pos:
            if m[r0][c0] is not None:
                continue
            for r in range(-2, 3):
                for c in range(-2, 3):
                    dark = abs(r) == 2 or abs(c) == 2 or (r == 0 and c == 0)
                    m[r0 + r][c0 + c] = 1 if dark else 0

    for i in range(8, size - 8):
        if m[i][6] is None:
            m[i][6] = 1 if i % 2 == 0 else 0
        if m[6][i] is None:
            m[6][i] = 1 if i % 2 == 0 else 0
    return m


def _apply_format(m, mask, size):
    bits = _bch_format((_ECC_BITS << 3) | mask)
    for i in range(15):
        dark = (bits >> i) & 1
        if i < 6:
            m[i][8] = dark
        elif i < 8:
            m[i + 1][8] = dark
        else:
            m[size - 15 + i][8] = dark
    for i in range(15):
        dark = (bits >> i) & 1
        if i < 8:
            m[8][size - i - 1] = dark
        elif i < 9:
            m[8][15 - i] = dark
        else:
            m[8][15 - i - 1] = dark
    m[size - 8][8] = 1


def _mask_bit(mask, i, j):
    if mask == 0:
        return (i + j) % 2 == 0
    if mask == 1:
        return i % 2 == 0
    if mask == 2:
        return j % 3 == 0
    if mask == 3:
        return (i + j) % 3 == 0
    if mask == 4:
        return (i // 2 + j // 3) % 2 == 0
    if mask == 5:
        return (i * j) % 2 + (i * j) % 3 == 0
    if mask == 6:
        return ((i * j) % 2 + (i * j) % 3) % 2 == 0
    return ((i * j) % 3 + (i + j) % 2) % 2 == 0


def _map_data(m, codewords, mask, size):
    bits = []
    for b in codewords:
        for i in range(7, -1, -1):
            bits.append((b >> i) & 1)
    bi = 0
    row = size - 1
    inc = -1
    for col0 in range(size - 1, 0, -2):
        col = col0 - 1 if col0 <= 6 else col0
        while True:
            for c in (col, col - 1):
                if m[row][c] is None:
                    dark = bits[bi] if bi < len(bits) else 0
                    if _mask_bit(mask, row, c):
                        dark ^= 1
                    m[row][c] = dark
                    bi += 1
            row += inc
            if row < 0 or row >= size:
                row -= inc
                inc = -inc
                break


def _penalty(m):
    n = len(m)
    score = 0
    # 规则 1：同色连续 ≥5
    for r in range(n):
        run, prev = 1, m[r][0]
        for c in range(1, n):
            if m[r][c] == prev:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                prev, run = m[r][c], 1
        if run >= 5:
            score += run - 2
    for c in range(n):
        run, prev = 1, m[0][c]
        for r in range(1, n):
            if m[r][c] == prev:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                prev, run = m[r][c], 1
        if run >= 5:
            score += run - 2
    # 规则 2：2x2 同色块
    for r in range(n - 1):
        for c in range(n - 1):
            v = m[r][c]
            if v == m[r][c + 1] == m[r + 1][c] == m[r + 1][c + 1]:
                score += 3
    # 规则 3：类似定位图形的 10111010000 / 00001011101
    p1 = (1, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0)
    p2 = (0, 0, 0, 0, 1, 0, 1, 1, 1, 0, 1)
    for r in range(n):
        row = m[r]
        for c in range(n - 10):
            seg = tuple(row[c:c + 11])
            if seg == p1 or seg == p2:
                score += 40
    for c in range(n):
        for r in range(n - 10):
            seg = tuple(m[r + k][c] for k in range(11))
            if seg == p1 or seg == p2:
                score += 40
    # 规则 4：黑白比例偏离 50%
    dark = sum(sum(row) for row in m)
    percent = dark * 100.0 / (n * n)
    score += int(abs(percent - 50) / 5) * 10
    return score


def make_matrix(text):
    """文本 → 二维码模块矩阵（1=黑，0=白，不含静区）。"""
    payload = text.encode("utf-8") if not isinstance(text, bytes) else text
    version = None
    for v in range(1, 7):
        if len(payload) <= _CAP[v]:
            version = v
            break
    if version is None:
        raise ValueError("内容太长（%d 字节，最多 %d）" % (len(payload), _CAP[6]))
    codewords = _encode(payload, version)
    size = 17 + 4 * version
    base = _base_matrix(version)
    best, best_score = None, None
    for mask in range(8):
        m = [row[:] for row in base]
        _apply_format(m, mask, size)
        _map_data(m, codewords, mask, size)
        sc = _penalty(m)
        if best_score is None or sc < best_score:
            best, best_score = m, sc
    return best


def _png(gray_rows, width, height):
    raw = bytearray()
    for row in gray_rows:
        raw.append(0)
        raw.extend(row)

    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b""))


def make_png(text, scale=6, border=4):
    """文本 → 二维码 PNG 字节（白底黑块，带 4 模块静区）。"""
    m = make_matrix(text)
    n = len(m)
    total = (n + border * 2) * scale
    white = b"\xff" * total
    rows = [white] * (border * scale)
    for r in range(n):
        line = bytearray()
        line.extend(b"\xff" * (border * scale))
        for c in range(n):
            line.extend((b"\x00" if m[r][c] else b"\xff") * scale)
        line.extend(b"\xff" * (border * scale))
        rows.extend([bytes(line)] * scale)
    rows.extend([white] * (border * scale))
    return _png(rows, total, total)


if __name__ == "__main__":
    import sys
    out = sys.argv[1] if len(sys.argv) > 1 else "qr_test.png"
    data = sys.argv[2] if len(sys.argv) > 2 else "https://music.163.com/login?codekey=test"
    with open(out, "wb") as f:
        f.write(make_png(data))
    print("written", out, len(make_png(data)), "bytes")
