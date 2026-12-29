# -*- coding: utf-8 -*-
"""玩家三反馈回归测试（2026-12-28）。

覆盖：
  问题 1：切回云电台随机换曲并避开最近播放、避开开局固定第 0 首、点播兜底队列与手动点歌让行；
  问题 2：Cave A 磁盘轮询优化（800ms 节流、状态放私有 VirtualAlloc 堆块、路径只解析一次、
          .text 0xCC 填充槽 STATE_PTR 显式清零、UTF-8 中文、去重与清空重播、空 files_ 不丢 FLAG），
          Cave B 双通道选曲与原 cmp/jne 尾跳、WIDEBUF 与 READBUF 零重叠（越界/重叠 UB 防护）；
  问题 3：歌单页菜单「设置」标签三档开关（1 全部开 / 2 仅轮盘内显示 / 3 全部关闭）的持久化、
          跨脚本 bridge 同步与只门控 draw_hints 提示卡（不影响歌词与切歌逻辑）。

分两层：
  A. 纯标准库机器码行为测试（必跑，CI 零第三方依赖可直接跑）：内嵌精简 x86-64 解释器与离线
     capstone 生成的指令长度表，直接执行 apply_all(.orig) 产物映像中的真实机器码、真实 Hook E9
     跳转与 IAT 间接调用；mock WinAPI 故意破坏易失寄存器并严格核对指令边界、栈对齐与非易失寄存器。
  B. Lua VM 行为测试：安装了 lupa 时直接加载执行真实的三个 .luau 脚本全文（可选通过环境变量
     NR_LUPA_PATH 指定 lupa 包所在目录）；没有 lupa 的环境（如默认 CI）打印 SKIP 并只跑 A 层与静态检查。
"""

import base64
import contextlib
import io
import os
import random
import struct
import sys
import time
import zlib

TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(TOOLS_DIR)
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

MOD_DIR = os.path.join(REPO_ROOT, "mod")
SCRIPTS_DIR = os.path.join(MOD_DIR, "scripts")
LIB_DIR = os.path.join(SCRIPTS_DIR, "lib")
RADIO_INI = os.path.join(MOD_DIR, "plugins", "gta6-custom-radio", "radio.ini")

CUSTOM_HASH = 0xF60CF1EA

# x86-64 寄存器索引（与内嵌解释器一致）
BASE = 0x180000000
VA_HOOK_A = 0x18008d90b
VA_HOOK_B = 0x18008fb34
VA_CAVE_A = 0x18007aad8
VA_CAVE_B = 0x18009fe98
VA_RESUME_A = 0x18008d916
VA_RESUME_B_NZERO = 0x18008ffb0
VA_RESUME_B_ZERO = 0x18008fb40
VA_STATE_PTR = 0x18007ae48
VA_PAGE_A = 0x18007a000

IAT_RVA = {
    "ReadFile": 0x166468,
    "CreateFileW": 0x1664f0,
    "GetModuleFileNameW": 0x166618,
    "MultiByteToWideChar": 0x166888,
    "GetTickCount64": 0x166998,
    "VirtualProtect": 0x166aa8,
    "VirtualAlloc": 0x166ab0,
    "CloseHandle": 0x166ae8,
}
API_VA = {name: 0x600000000000 + i * 0x10 for i, name in enumerate(sorted(IAT_RVA))}
API_BY_VA = {va: name for name, va in API_VA.items()}

STACK_LO = 0x800000000000
STACK_HI = 0x800000200000
PLAYER_OBJ = 0x500000000000
HEAP_NEXT = 0x700000000000


def build_patched_image():
    """从仓库 .orig 调 localize_custom_radio.apply_all，返回与磁盘 .asi 比对的完整字节。"""
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "localize_custom_radio", os.path.join(TOOLS_DIR, "localize_custom_radio.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    orig_path = os.path.join(MOD_DIR, "plugins", "gta6-custom-radio.asi.orig")
    with open(orig_path, "rb") as f:
        orig = f.read()
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        new, fails, _missing = mod.apply_all(orig)
    assert not fails, "apply_all reported failures: %d" % len(fails)
    assert len(new) == len(orig) == 2070016, (len(new), len(orig))
    asi_path = os.path.join(MOD_DIR, "plugins", "gta6-custom-radio.asi")
    with open(asi_path, "rb") as f:
        disk = f.read()
    assert bytes(new) == disk, "仓库 .asi 不是当前 localize_custom_radio.py --build 产物（请先跑 --build）"
    return orig, bytes(new)


def pe_sections(data):
    e_lfanew = struct.unpack_from("<I", data, 0x3C)[0]
    nsec = struct.unpack_from("<H", data, e_lfanew + 6)[0]
    opt_size = struct.unpack_from("<H", data, e_lfanew + 20)[0]
    pos = e_lfanew + 24 + opt_size
    out = []
    for i in range(nsec):
        _name, vsize, va, rawsize, praw = struct.unpack_from("<8sIIII", data, pos + i * 40)
        out.append((va, vsize, praw, rawsize))
    return out


def read_wstr(mem, addr, max_chars=600):
    out = bytearray()
    for i in range(max_chars):
        w = mem.rdint(addr + i * 2, 2)
        if w == 0:
            break
        out.extend(w.to_bytes(2, "little"))
    return out.decode("utf-16-le", "replace")


def write_wstr(mem, addr, text, capacity_chars=600):
    raw = text.encode("utf-16-le")[: capacity_chars * 2 - 2]
    raw += b"\x00" * (capacity_chars * 2 - len(raw))
    mem.write(addr, raw)

RAX, RCX, RDX, RBX, RSP, RBP, RSI, RDI = range(8)
R8, R9, R10, R11, R12, R13, R14, R15 = range(8, 16)
M64 = (1 << 64) - 1


def sgn(v, bits):
    v &= (1 << bits) - 1
    return v - (1 << bits) if v & (1 << (bits - 1)) else v


class X64Mem:
    """64KB 分页稀疏内存（纯标准库 bytearray，映射整段 PE 也快）。"""

    PAGE_SHIFT = 16
    PAGE_SIZE = 1 << 16
    PAGE_MASK = PAGE_SIZE - 1

    def __init__(self):
        self.pages = {}
        self.write_log = None

    def _pg(self, p):
        pg = self.pages.get(p)
        if pg is None:
            pg = bytearray(self.PAGE_SIZE)
            self.pages[p] = pg
        return pg

    def write(self, addr, b):
        if self.write_log is not None:
            self.write_log.append((addr, len(b)))
        if not isinstance(b, (bytes, bytearray)):
            b = bytes(b)
        n = len(b)
        pos = 0
        while pos < n:
            a = addr + pos
            off = a & self.PAGE_MASK
            take = min(n - pos, self.PAGE_SIZE - off)
            self._pg(a >> self.PAGE_SHIFT)[off:off + take] = b[pos:pos + take]
            pos += take

    def read(self, addr, n):
        out = bytearray(n)
        pos = 0
        while pos < n:
            a = addr + pos
            off = a & self.PAGE_MASK
            take = min(n - pos, self.PAGE_SIZE - off)
            pg = self.pages.get(a >> self.PAGE_SHIFT)
            if pg is not None:
                out[pos:pos + take] = pg[off:off + take]
            pos += take
        return bytes(out)

    def wrint(self, addr, val, size):
        self.write(addr, (val & ((1 << (size * 8)) - 1)).to_bytes(size, 'little'))

    def rdint(self, addr, size):
        return int.from_bytes(self.read(addr, size), 'little')


class X64Cpu:
    def __init__(self, mem, apis=None):
        self.mem = mem
        self.apis = apis or {}
        self.r = [0] * 16
        self.zf = 0
        self.cf = 0
        self.sf = 0
        self.last_end = 0

    def getr(self, idx, size):
        v = self.r[idx]
        return v & ((1 << (size * 8)) - 1)

    def setr(self, idx, val, size):
        val &= (1 << (size * 8)) - 1
        if size == 8:
            self.r[idx] = val
        elif size == 4:
            self.r[idx] = val  # 32-bit 写零扩展到 64 位
        elif size == 2:
            self.r[idx] = (self.r[idx] & ~0xffff) | val
        else:
            self.r[idx] = (self.r[idx] & ~0xff) | val

    def push(self, v):
        self.r[RSP] = (self.r[RSP] - 8) & M64
        self.mem.wrint(self.r[RSP], v, 8)

    def pop(self):
        v = self.mem.rdint(self.r[RSP], 8)
        self.r[RSP] = (self.r[RSP] + 8) & M64
        return v

    def _zsp(self, res, bits):
        res &= (1 << bits) - 1
        self.zf = 1 if res == 0 else 0
        self.sf = (res >> (bits - 1)) & 1

    def _cmp(self, a, b, bits):
        m = (1 << bits) - 1
        a &= m
        b &= m
        self.cf = 1 if a < b else 0
        self._zsp(a - b, bits)

    def _sub(self, a, b, bits):
        m = (1 << bits) - 1
        a &= m
        b &= m
        self.cf = 1 if a < b else 0
        r = (a - b) & m
        self._zsp(r, bits)
        return r

    def _add(self, a, b, bits):
        m = (1 << bits) - 1
        a &= m
        b &= m
        s = a + b
        self.cf = 1 if s > m else 0
        r = s & m
        self._zsp(r, bits)
        return r

    def step(self, pc):
        """执行 pc 处一条指令（call 会压返回地址并返回目标地址，由 run_until 负责调用 mock API 和 pop 返回）。"""
        b = self.mem.read(pc, 15)
        i = 0
        rex = 0
        p16 = False
        rep = False
        while True:
            c = b[i]
            if c == 0xf3:
                rep = True
                i += 1
            elif c == 0xf0:
                i += 1
            elif c == 0x66:
                p16 = True
                i += 1
            elif 0x40 <= c <= 0x4f:
                rex = c
                i += 1
            else:
                break
        rw = bool(rex & 8)
        rr = (rex >> 2) & 1
        rx = (rex >> 1) & 1
        rb = rex & 1

        def osize():
            return 8 if rw else (2 if p16 else 4)

        def modrm(pos, size):
            m = b[pos]
            mod, reg, rm = m >> 6, ((m >> 3) & 7) | (rr * 8), (m & 7) | (rb * 8)
            q = pos + 1
            if mod == 3:
                return reg, None, rm, q
            rmn = m & 7
            is_rip = False
            base_val = 0
            disp = 0
            if rmn == 4:
                sib = b[q]
                q += 1
                sc = sib >> 6
                idx = ((sib >> 3) & 7) | (rx * 8)
                base = (sib & 7) | (rb * 8)
                if idx != RSP:
                    base_val += (self.r[idx] << sc) & M64
                if base == RBP and mod == 0:
                    disp = sgn(int.from_bytes(b[q:q + 4], 'little'), 32)
                    q += 4
                else:
                    base_val = (base_val + self.r[base]) & M64
            elif rmn == 5 and mod == 0:
                is_rip = True
                disp = sgn(int.from_bytes(b[q:q + 4], 'little'), 32)
                q += 4
            else:
                base_val = self.r[rm]
            if mod == 1:
                disp += sgn(b[q], 8)
                q += 1
            elif mod == 2:
                disp += sgn(int.from_bytes(b[q:q + 4], 'little'), 32)
                q += 4
            if is_rip:
                return reg, ('rip', disp), None, q
            return reg, (base_val + disp) & M64, None, q

        def rdop(addr, rmr, size):
            return self.getr(rmr, size) if addr is None else self.mem.rdint(addr, size)

        def wrop(addr, rmr, val, size):
            if addr is None:
                self.setr(rmr, val, size)
            else:
                self.mem.wrint(addr, val, size)

        def maddr(addr, end_off):
            return ((pc + end_off + addr[1]) & M64) if isinstance(addr, tuple) else addr

        op = b[i]
        if 0x50 <= op <= 0x57:
            self.push(self.r[(op - 0x50) | (rb * 8)])
            end = i + 1
        elif 0x58 <= op <= 0x5f:
            self.r[(op - 0x58) | (rb * 8)] = self.pop()
            end = i + 1
        elif op == 0xfc:
            end = i + 1
        elif op in (0x88, 0x89, 0x8a, 0x8b):
            size = 1 if op in (0x88, 0x8a) else osize()
            reg, addr, rmr, q = modrm(i + 1, size)
            a = maddr(addr, q)
            if op in (0x88, 0x89):
                wrop(a, rmr, self.getr(reg, size), size)
            else:
                self.setr(reg, rdop(a, rmr, size), size)
            end = q
        elif op == 0x63:
            reg, addr, rmr, q = modrm(i + 1, 4)
            a = maddr(addr, q)
            self.r[reg] = sgn(rdop(a, rmr, 4), 32) & M64
            end = q
        elif op == 0x8d:
            reg, addr, rmr, q = modrm(i + 1, 8)
            self.r[reg] = maddr(addr, q) & M64
            end = q
        elif 0xb8 <= op <= 0xbf:
            r = (op - 0xb8) | (rb * 8)
            if rw:
                self.r[r] = int.from_bytes(b[i + 1:i + 9], 'little')
                end = i + 9
            elif p16:
                self.setr(r, int.from_bytes(b[i + 1:i + 3], 'little'), 2)
                end = i + 3
            else:
                self.setr(r, int.from_bytes(b[i + 1:i + 5], 'little'), 4)
                end = i + 5
        elif op in (0xc6, 0xc7):
            size = 1 if op == 0xc6 else (2 if p16 else (8 if rw else 4))
            ilen = 1 if size == 1 else (2 if size == 2 else 4)
            reg, addr, rmr, q0 = modrm(i + 1, size)
            a = maddr(addr, q0 + ilen)
            imm = int.from_bytes(b[q0:q0 + ilen], 'little', signed=(ilen == 4))
            wrop(a, rmr, imm, size)
            end = q0 + ilen
        elif op == 0xa5 and rep:
            cnt = self.r[RCX]
            sb = 2 if p16 else (8 if rw else 4)
            for _ in range(cnt):
                self.mem.wrint(self.r[RDI], self.mem.rdint(self.r[RSI], sb), sb)
                self.r[RSI] = (self.r[RSI] + sb) & M64
                self.r[RDI] = (self.r[RDI] + sb) & M64
            self.r[RCX] = 0
            end = i + 1
        elif op in (0x81, 0x83):
            size = osize()
            ilen = 4 if op == 0x81 else 1
            reg, addr, rmr, q0 = modrm(i + 1, size)
            a = maddr(addr, q0 + ilen)
            imm = int.from_bytes(b[q0:q0 + ilen], 'little', signed=True)
            a_v = rdop(a, rmr, size)
            bits = size * 8
            sub = reg & 7
            if sub == 0:
                wrop(a, rmr, self._add(a_v, imm, bits), size)
            elif sub == 4:
                res = a_v & (imm & ((1 << bits) - 1))
                self._zsp(res, bits)
                self.cf = 0
                wrop(a, rmr, res, size)
            elif sub == 5:
                wrop(a, rmr, self._sub(a_v, imm, bits), size)
            elif sub == 7:
                self._cmp(a_v, imm, bits)
            else:
                raise AssertionError('group1 /%d at %x' % (sub, pc))
            end = q0 + ilen
        elif op in (0x29, 0x2b, 0x31, 0x39, 0x3b):
            size = osize()
            reg, addr, rmr, q = modrm(i + 1, size)
            a = maddr(addr, q)
            bits = size * 8
            if op == 0x29:
                wrop(a, rmr, self._sub(rdop(a, rmr, size), self.getr(reg, size), bits), size)
            elif op == 0x2b:
                self.setr(reg, self._sub(self.getr(reg, size), rdop(a, rmr, size), bits), size)
            elif op == 0x31:
                res = rdop(a, rmr, size) ^ self.getr(reg, size)
                self._zsp(res, bits)
                self.cf = 0
                wrop(a, rmr, res, size)
            elif op == 0x39:
                self._cmp(rdop(a, rmr, size), self.getr(reg, size), bits)
            else:
                self._cmp(self.getr(reg, size), rdop(a, rmr, size), bits)
            end = q
        elif op == 0x3c:
            self._cmp(self.r[RAX] & 0xff, b[i + 1], 8)
            end = i + 2
        elif op in (0x84, 0x85):
            size = 1 if op == 0x84 else osize()
            reg, addr, rmr, q = modrm(i + 1, size)
            a = maddr(addr, q)
            self._zsp(rdop(a, rmr, size) & self.getr(reg, size), size * 8)
            self.cf = 0
            end = q
        elif op == 0xc1:
            size = osize()
            reg, addr, rmr, q0 = modrm(i + 1, size)
            a = maddr(addr, q0 + 1)
            imm = b[q0]
            val = rdop(a, rmr, size)
            sub = reg & 7
            r = ((val << imm) if sub == 4 else (val >> imm)) & ((1 << (size * 8)) - 1)
            wrop(a, rmr, r, size)
            end = q0 + 1
        elif op == 0xff:
            sub = (b[i + 1] >> 3) & 7
            size = 8 if sub == 2 else osize()
            reg, addr, rmr, q = modrm(i + 1, size)
            a = maddr(addr, q)
            if sub == 2:
                target = self.mem.rdint(a, 8) if a is not None else self.r[rmr]
                self.push(pc + q)
                assert (self.r[RSP] % 16) == 8, 'stack misaligned at call: %x' % self.r[RSP]
                self.last_end = pc + q
                return target
            elif sub in (0, 1):
                bits = size * 8
                delta = 1 if sub == 0 else -1
                r = (rdop(a, rmr, size) + delta) & ((1 << bits) - 1)
                self._zsp(r, bits)
                wrop(a, rmr, r, size)
                end = q
            else:
                raise AssertionError('ff /%d at %x' % (sub, pc))
        elif op in (0x74, 0x75, 0x72, 0x76, 0xeb):
            rel = sgn(b[i + 1], 8)
            e = pc + i + 2
            dest = (e + rel) & M64
            take = {0x74: self.zf == 1, 0x75: self.zf == 0, 0x72: self.cf == 1,
                    0x76: (self.cf == 1 or self.zf == 1), 0xeb: True}[op]
            end = (dest - pc) if take else (e - pc)
        elif op == 0xe9:
            rel = sgn(int.from_bytes(b[i + 1:i + 5], 'little'), 32)
            end = i + 5 + rel
        elif op == 0x0f:
            op2 = b[i + 1]
            if op2 == 0xb6:
                reg, addr, rmr, q = modrm(i + 2, 1)
                a = maddr(addr, q)
                self.setr(reg, rdop(a, rmr, 1), 8 if rw else 4)
                end = q
            elif op2 in (0x84, 0x85, 0x82):
                rel = sgn(int.from_bytes(b[i + 2:i + 6], 'little'), 32)
                dest = pc + i + 6 + rel
                take = (self.zf == 1) if op2 == 0x84 else ((self.zf == 0) if op2 == 0x85 else (self.cf == 1))
                end = (dest - pc) if take else (i + 6)
            else:
                raise AssertionError('0f %02x at %x' % (op2, pc))
        else:
            raise AssertionError('op %02x at %x bytes=%s' % (op, pc, b[:8].hex()))

        self.last_end = (pc + end) & M64
        return self.last_end

    def run_until(self, start_pc, stop_vas):
        pc = start_pc
        stop_vas = set(stop_vas)
        while pc not in stop_vas:
            nxt = self.step(pc)
            if nxt in self.apis:
                ret = self.apis[nxt](self)
                if ret is not None:
                    self.r[RAX] = ret & M64
                pc = self.pop()
            else:
                pc = nxt
        return pc




class SimCaves:
    """在共享内存里映射真实 .asi 映像，从真实 Hook 入口执行 Cave A / Cave B 并模拟 WinAPI。"""


    def __init__(self, built, module_path=r"D:\测试 目录\VODKA\plugins\gta6-custom-radio.asi"):
        self.built = built
        self.mem = X64Mem()
        for va, _vsize, praw, rawsize in pe_sections(built):
            self.mem.write(BASE + va, built[praw:praw + rawsize])
        for name, rva in IAT_RVA.items():
            self.mem.wrint(BASE + rva, API_VA[name], 8)
        self.tick_ms = 100000
        self.module_path = module_path
        self.disk = {}
        self.handles = {}
        self.next_handle = 0x1000
        self.heap_next = HEAP_NEXT
        self.fail_vp = False
        self.fail_va = False
        self.counts = {name: 0 for name in IAT_RVA}
        self.vp_calls = []
        self.va_calls = []
        self.create_paths = []
        self.mb2wc_ranges = []
        self.rng = random.Random(20261228)

    @staticmethod
    def _clobber(cpu, ret):
        poison = (0xDEADBEEF00000000 + cpu.last_end * 131) & ((1 << 64) - 1)
        for idx in (RCX, RDX, R8, R9, R10, R11):
            cpu.r[idx] = (poison ^ (idx * 0x9E3779B97F4A7C15)) & ((1 << 64) - 1)
        cpu.r[RAX] = ret & ((1 << 64) - 1)
        return None

    def api_VirtualProtect(self, cpu):
        self.counts["VirtualProtect"] += 1
        lp, size, prot, oldp = cpu.r[RCX], cpu.r[RDX], cpu.r[R8], cpu.r[R9]
        self.vp_calls.append((lp, size, prot))
        if self.fail_vp:
            return self._clobber(cpu, 0)
        assert lp % 0x1000 == 0, "VirtualProtect address not page-aligned: %#x" % lp
        assert size == 0x1000 and prot == 0x40, (hex(size), hex(prot))
        assert STACK_LO <= oldp < STACK_HI
        self.mem.wrint(oldp, 0x20, 4)
        return self._clobber(cpu, 1)

    def api_VirtualAlloc(self, cpu):
        self.counts["VirtualAlloc"] += 1
        lp, size, alloc_type, prot = cpu.r[RCX], cpu.r[RDX], cpu.r[R8], cpu.r[R9]
        self.va_calls.append((lp, size, alloc_type, prot))
        if self.fail_va:
            return self._clobber(cpu, 0)
        assert lp == 0 and size == 0x2000 and alloc_type == 0x3000 and prot == 4, (
            hex(lp), hex(size), hex(alloc_type), hex(prot))
        base = self.heap_next
        self.heap_next += 0x10000
        self.mem.write(base, b"\x00" * size)
        return self._clobber(cpu, base)

    def api_GetTickCount64(self, cpu):
        self.counts["GetTickCount64"] += 1
        return self._clobber(cpu, self.tick_ms)

    def api_GetModuleFileNameW(self, cpu):
        self.counts["GetModuleFileNameW"] += 1
        _hmod, buf, nsize = cpu.r[RCX], cpu.r[RDX], cpu.r[R8]
        s = self.module_path
        n = min(len(s), nsize - 1)
        self.mem.write(buf, s[:n].encode("utf-16-le") + b"\x00\x00")
        return self._clobber(cpu, n)

    def api_CreateFileW(self, cpu):
        self.counts["CreateFileW"] += 1
        path = read_wstr(self.mem, cpu.r[RCX])
        self.create_paths.append(path)
        assert cpu.r[RDX] == 0x80000000 and cpu.r[R8] == 3, (hex(cpu.r[RDX]), hex(cpu.r[R8]))
        rsp = cpu.r[RSP]
        assert self.mem.rdint(rsp + 0x28, 8) == 3, "dwCreationDisposition != OPEN_EXISTING"
        assert self.mem.rdint(rsp + 0x30, 8) == 0x80, "dwFlagsAndAttributes != FILE_ATTRIBUTE_NORMAL"
        assert self.mem.rdint(rsp + 0x38, 8) == 0, "hTemplateFile != NULL"
        if path not in self.disk:
            return self._clobber(cpu, 0xFFFFFFFFFFFFFFFF)
        h = self.next_handle
        self.next_handle += 4
        self.handles[h] = [path, self.disk[path]]
        return self._clobber(cpu, h)

    def api_ReadFile(self, cpu):
        self.counts["ReadFile"] += 1
        h, buf, nwant, pnr = cpu.r[RCX], cpu.r[RDX], cpu.r[R8], cpu.r[R9]
        assert self.mem.rdint(cpu.r[RSP] + 0x28, 8) == 0, "lpOverlapped != NULL"
        assert h in self.handles, "ReadFile on unknown/closed handle"
        data = self.handles[h][1][:nwant]
        self.mem.write(buf, data)
        self.mem.wrint(pnr, len(data), 4)
        return self._clobber(cpu, 1)

    def api_CloseHandle(self, cpu):
        self.counts["CloseHandle"] += 1
        h = cpu.r[RCX]
        assert h in self.handles, "double-close or invalid CloseHandle: %#x" % h
        del self.handles[h]
        assert not self.handles, "open file handle leaked"
        return self._clobber(cpu, 1)

    def api_MultiByteToWideChar(self, cpu):
        self.counts["MultiByteToWideChar"] += 1
        cp, flags, src, cb = cpu.r[RCX], cpu.r[RDX], cpu.r[R8], cpu.r[R9]
        rsp = cpu.r[RSP]
        dst = self.mem.rdint(rsp + 0x28, 8)
        cch = self.mem.rdint(rsp + 0x30, 8)
        assert cp == 0xFDE9 and flags == 0 and 1 <= cb <= 120 and cch == 128, (hex(cp), flags, cb, cch)
        self.mb2wc_ranges.append((src, cb, dst, cch * 2))
        assert src + cb <= dst or dst + cch * 2 <= src, (
            "MultiByteToWideChar src/dst overlap (UB): src=[%#x,%#x) dst=[%#x,%#x)"
            % (src, src + cb, dst, dst + cch * 2))
        text = self.mem.read(src, cb).decode("utf-8", "replace")
        units = text.encode("utf-16-le")
        n_units = min(len(units) // 2, cch)
        self.mem.write(dst, units[:n_units * 2])
        return self._clobber(cpu, n_units)

    def _run(self, cpu, start_va, stop_vas, max_steps=50000):
        ltbl_a = self.INSTR_A_B64
        ltbl_b = self.INSTR_B_B64
        pc = start_va
        steps = 0
        while pc not in stop_vas:
            steps += 1
            assert steps <= max_steps, "instruction budget exceeded at pc=%#x" % pc
            if pc in API_BY_VA:
                ret_pc = self.mem.rdint(cpu.r[RSP], 8)
                getattr(self, "api_" + API_BY_VA[pc])(cpu)
                popped = cpu.pop()
                assert popped == ret_pc, "mock API corrupted return address"
                ok_ret = False
                for base_va, tbl in ((VA_CAVE_A, ltbl_a), (VA_CAVE_B, ltbl_b)):
                    if base_va <= popped < base_va + len(tbl) and tbl[popped - base_va] != 0:
                        ok_ret = True
                assert ok_ret, "call returned to non-instruction address %#x" % popped
                pc = popped
                continue
            if pc == VA_HOOK_A or pc == VA_HOOK_B:
                pass
            else:
                in_a = VA_CAVE_A <= pc < VA_CAVE_A + len(ltbl_a) and ltbl_a[pc - VA_CAVE_A] != 0
                in_b = VA_CAVE_B <= pc < VA_CAVE_B + len(ltbl_b) and ltbl_b[pc - VA_CAVE_B] != 0
                assert in_a or in_b, "pc %#x is not a valid cave instruction start" % pc
            pc = cpu.step(pc)
        assert not self.handles, "open handles left after cave exit"
        return pc

    def playlist_json_path(self):
        d = os.path.dirname(os.path.dirname(self.module_path))
        return d + "\\scripts\\.data\\netease_playlist.json"

    def lyrics_json_path(self):
        d = os.path.dirname(os.path.dirname(self.module_path))
        return d + "\\scripts\\.data\\netease_lyrics.json"

    def set_play_request(self, filename):
        import json
        expected = self.playlist_json_path()
        self.disk[expected] = json.dumps(
            {"play_request": filename}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return expected

    def sp(self):
        return self.mem.rdint(VA_STATE_PTR, 8)

    def flag(self):
        sp = self.sp()
        return self.mem.rdint(sp + 0x1A08, 8) if sp else -1

    def pending_w(self):
        sp = self.sp()
        return read_wstr(self.mem, sp, 128) if sp else ""

    def last_w(self):
        sp = self.sp()
        return read_wstr(self.mem, sp + 0x400, 128) if sp else ""

    def station_gen(self):
        return self.mem.rdint(PLAYER_OBJ + 0x310, 4)

    def invoke_a(self, station_gen=100, track_cmd=7):
        cpu = X64Cpu(self.mem)
        rbp = STACK_HI - 0x10000
        rsp_entry = rbp - 0x800
        ptr_gen = STACK_HI - 0x30000
        ptr_cmd = STACK_HI - 0x30100
        self.mem.wrint(ptr_gen, station_gen, 4)
        self.mem.wrint(ptr_cmd, track_cmd, 4)
        self.mem.wrint(rbp - 0x44, 0x77777777, 4)
        self.mem.wrint(rbp - 0x74, 0x77777777, 4)
        for i in range(16):
            cpu.r[i] = (0xA5A5000000000000 + i * 0x1000000001 + self.rng.randrange(0xFFFF)) & ((1 << 64) - 1)
        cpu.r[RSP] = rsp_entry
        cpu.r[RBP] = rbp
        cpu.r[RCX] = ptr_gen
        cpu.r[RDX] = ptr_cmd
        cpu.r[R15] = PLAYER_OBJ
        before = list(cpu.r)
        self.mem.write_log = []
        stop = self._run(cpu, VA_HOOK_A, {VA_RESUME_A})
        assert stop == VA_RESUME_A
        assert cpu.r[RSP] == rsp_entry, "Cave A rsp not restored"
        assert cpu.r[RBP] == rbp, "Cave A rbp not restored"
        # 重做原指令语义：mov eax,[rcx] 令 rax=station_gen_，末尾 mov ecx,[rbp-0x74] 令 ecx=track_cmd，
        # 其余 14 个寄存器（含 rbx/rdx/rsi/rdi/r8-r15/rbp）必须与入口完全一致
        assert cpu.r[RAX] == (station_gen & 0xFFFFFFFF), "Cave A exit rax != station_gen: %#x" % cpu.r[RAX]
        assert cpu.r[RCX] == (track_cmd & 0xFFFFFFFF), "Cave A exit ecx != track_cmd: %#x" % cpu.r[RCX]
        for i in range(16):
            if i not in (RSP, RAX, RCX):
                assert cpu.r[i] == before[i], "Cave A clobbered reg %d" % i
        assert self.mem.rdint(rbp - 0x44, 4) == station_gen, "Cave A [rbp-0x44] mismatch"
        assert self.mem.rdint(rbp - 0x74, 4) == track_cmd, "Cave A [rbp-0x74] mismatch"

        sp_ptr = self.sp()
        allowed = [
            (STACK_LO, STACK_HI),
            (PLAYER_OBJ + 0x310, PLAYER_OBJ + 0x314),
            (VA_STATE_PTR, VA_STATE_PTR + 8),
        ]
        if sp_ptr:
            allowed.append((sp_ptr, sp_ptr + 0x2000))
        for addr, n in self.mem.write_log:
            lo, hi = addr, addr + n
            assert any(a <= lo and hi <= b for a, b in allowed), (
                "Cave A wrote unexpected memory [%#x, %#x)" % (lo, hi))
            assert not (BASE <= lo < BASE + 0x2000000 and not (VA_STATE_PTR <= lo < VA_STATE_PTR + 8)), (
                "Cave A wrote module .data/.bss at %#x" % lo)
        self.mem.write_log = []
        return sp_ptr

    def setup_b_scene(self, files, order, cur_pos, order_pos, loop_flag=0):
        rbp = STACK_HI - 0x10000
        rsp_entry = rbp - 0x800
        files_arr = 0x510000000000
        str_heap = 0x520000000000
        for i, name in enumerate(files):
            entry = files_arr + i * 32
            units = name.encode("utf-16-le")
            nch = len(units) // 2
            if nch <= 7:
                self.mem.write(entry, units + b"\x00" * (16 - len(units)))
                self.mem.wrint(entry + 0x10, nch, 8)
                self.mem.wrint(entry + 0x18, 7 if nch < 7 else 0xF, 8)
            else:
                buf = str_heap + i * 0x400
                self.mem.write(buf, units + b"\x00\x00")
                self.mem.wrint(entry, buf, 8)
                self.mem.wrint(entry + 0x10, nch, 8)
                self.mem.wrint(entry + 0x18, max(16, nch + 8), 8)
        order_arr = 0x530000000000
        for i, idx in enumerate(order):
            self.mem.wrint(order_arr + i * 8, idx, 8)
        self.mem.wrint(PLAYER_OBJ + 0x140, files_arr, 8)
        self.mem.wrint(PLAYER_OBJ + 0x148, files_arr + 32 * len(files), 8)
        self.mem.wrint(rbp - 0x40, order_arr, 8)
        self.mem.wrint(rbp - 0x38, order_arr + 8 * len(order), 8)
        self.mem.wrint(rbp + 0x20, cur_pos, 8)
        self.mem.wrint(rbp - 0x50, order_pos, 8)
        self.mem.wrint(rsp_entry + 0x70, loop_flag, 8)
        return rbp, rsp_entry

    def invoke_b(self):
        rbp = STACK_HI - 0x10000
        rsp_entry = rbp - 0x800
        cpu = X64Cpu(self.mem)
        for i in range(16):
            cpu.r[i] = (0x5A5A000000000000 + i * 0x200000001 + self.rng.randrange(0xFFFF)) & ((1 << 64) - 1)
        cpu.r[RSP] = rsp_entry
        cpu.r[RBP] = rbp
        cpu.r[R15] = PLAYER_OBJ
        before = list(cpu.r)
        stop = self._run(cpu, VA_HOOK_B, {VA_RESUME_B_NZERO, VA_RESUME_B_ZERO})
        assert cpu.r[RSP] == rsp_entry, "Cave B rsp not restored"
        for i in range(1, 16):
            if i != RSP:
                assert cpu.r[i] == before[i], "Cave B clobbered reg %d" % i
        order_pos = self.mem.rdint(rbp - 0x50, 8)
        return stop, order_pos




def test_asi_build_and_patch15_layout(orig, built):
    def at(va, n):
        off = va - BASE - 0xC00
        return built[off:off + n]

    def orig_at(va, n):
        off = va - BASE - 0xC00
        return orig[off:off + n]

    assert len(built) == len(orig) == 2070016
    # Hook A：E9 -> VA_CAVE_A + 6 个 0x90（共 11B），原指令出口 0x8d916 完好
    rel_a = struct.unpack("<i", at(VA_HOOK_A + 1, 4))[0]
    assert VA_HOOK_A + 5 + rel_a == VA_CAVE_A, "Hook A target mismatch"
    assert at(VA_HOOK_A, 1) == b"\xe9" and at(VA_HOOK_A + 5, 6) == b"\x90" * 6
    assert at(VA_RESUME_A, 16) == orig_at(VA_RESUME_A, 16), "original instructions after Hook A modified"
    # Hook B：E9 -> VA_CAVE_B + 7 个 0x90（共 12B），原指令出口 0x8fb40 完好
    rel_b = struct.unpack("<i", at(VA_HOOK_B + 1, 4))[0]
    assert VA_HOOK_B + 5 + rel_b == VA_CAVE_B, "Hook B target mismatch"
    assert at(VA_HOOK_B, 1) == b"\xe9" and at(VA_HOOK_B + 5, 7) == b"\x90" * 7
    assert at(VA_RESUME_B_ZERO, 16) == orig_at(VA_RESUME_B_ZERO, 16), "original instructions after Hook B modified"
    # STATE_PTR 槽是 8B 全零（不能是 0xCC），相邻下一个函数 0x7ae50 字节与 .orig 完全一致
    assert at(VA_STATE_PTR, 8) == b"\x00" * 8, "STATE_PTR slot not zeroed"
    assert built[0x7aad0 - 0xC00] == 0xC3 and built[0x9fe90 - 0xC00] == 0xC3, "C3 ret guards missing"
    assert at(0x18007ae50, 16) == orig_at(0x18007ae50, 16), "neighboring function after Cave A overwritten"
    # Cave 剩余空间全部 0x00 清零（无残留 0xCC）
    tail_a = at(VA_CAVE_A + 818, (0x7ae48 - 0x7aad8) - 818)
    assert tail_a == b"\x00" * len(tail_a) and len(tail_a) > 0
    tail_b = at(VA_CAVE_B + 795, (0xa02f5 - 0x9fe98) - 795)
    assert tail_b == b"\x00" * len(tail_b) and len(tail_b) > 0


def test_cave_a_alloc_throttle_and_failures(built):
    sim = SimCaves(built)
    # VirtualProtect 失败 / VirtualAlloc 失败：安全退出、不崩、STATE_PTR 仍为 0
    sim.fail_vp = True
    sim.invoke_a()
    assert sim.sp() == 0
    sim.fail_vp = False
    sim.fail_va = True
    sim.invoke_a()
    assert sim.sp() == 0
    sim.fail_va = False

    # 首次成功分配（play_request 文件尚不存在 → CreateFileW 返回 -1，也要进入节流不能每轮狂读）
    sim.tick_ms = 100000
    sp = sim.invoke_a(station_gen=1234, track_cmd=55)
    assert sp and sp != 0 and sp != 0xCCCCCCCCCCCCCCCC
    assert sim.sp() == sp
    assert sim.va_calls[-1] == (0, 0x2000, 0x3000, 4)
    assert sim.vp_calls[-1] == (VA_PAGE_A, 0x1000, 0x40)
    assert sim.mem.rdint(sp + 0x1A00, 8) == 100000
    c_create = sim.counts["CreateFileW"]
    c_gmfn = sim.counts["GetModuleFileNameW"]
    assert c_gmfn == 1, "path should be resolved on first successful poll"

    # <800ms 节流：不读盘；>=800ms 才读盘
    sim.tick_ms += 400
    sim.invoke_a()
    assert sim.counts["CreateFileW"] == c_create, "throttled poll still hit CreateFileW at +400ms"
    sim.tick_ms += 401
    sim.invoke_a()
    assert sim.counts["CreateFileW"] == c_create + 1, "poll did not read at +801ms"
    assert sim.mem.rdint(sp + 0x1A00, 8) == 100801

    # 连续 12 次跨 20 秒：GetModuleFileNameW 与 VirtualAlloc 不再重复调用（路径缓存 + 私有堆复用）
    n_va_before, n_gmfn_before = len(sim.va_calls), sim.counts["GetModuleFileNameW"]
    for i in range(12):
        sim.tick_ms += 1700
        sim.invoke_a()
    assert sim.counts["GetModuleFileNameW"] == n_gmfn_before, "module path resolved more than once"
    assert len(sim.va_calls) == n_va_before, "VirtualAlloc called again after success"
print("  [ok] Cave A VirtualAlloc 私有堆 + 800ms 节流 + 缺文件节流 + 失败安全退出 + 路径只解析一次")


def test_cave_a_utf8_dedup_clear_and_replay(built):
    sim = SimCaves(built)
    sim.tick_ms = 200000
    fname1 = "春风十里 - 鹿先森乐队 (Live 现场版) [HD].mp3"
    expected_path = sim.set_play_request(fname1)
    sim.invoke_a()
    assert sim.create_paths[-1] == expected_path, (sim.create_paths[-1], expected_path)
    assert sim.pending_w() == fname1 and sim.last_w() == fname1
    assert sim.flag() == 1 and sim.station_gen() == 1
    # PENDING 在 sp+0，LAST 在 sp+0x400，互不串写
    assert read_wstr(sim.mem, sim.sp() + 0x400, 128) == fname1

    # 同内容重复轮询：不重复 station_gen_++、不重置已置位的 FLAG
    sim.tick_ms += 900
    sim.invoke_a()
    assert sim.station_gen() == 1 and sim.flag() == 1

    # Cave B 消费 FLAG 后，同一内容仍未变化：不应重复触发
    sim.mem.wrint(sim.sp() + 0x1A08, 0, 8)
    sim.tick_ms += 900
    sim.invoke_a()
    assert sim.station_gen() == 1 and sim.flag() == 0

    # 歌单 1.5s 清空 play_request=""：清 LAST，但保留尚未消费的 PENDING/FLAG 语义
    sim.set_play_request(fname1)
    sim.mem.wrint(sim.sp() + 0x1A08, 1, 8)
    sim.tick_ms += 900
    sim.set_play_request("")
    sim.tick_ms += 900
    sim.invoke_a()
    assert sim.last_w() == "", "empty play_request should reset LAST"

    # 清空后玩家再次点同一首：重新触发（解决同歌名去重导致不能再点同一首的问题）
    sim.set_play_request(fname1)
    sim.tick_ms += 900
    sim.invoke_a()
    assert sim.pending_w() == fname1 and sim.last_w() == fname1 and sim.flag() == 1
    assert sim.station_gen() == 2, "replaying same song after clear did not trigger"

    # 第二首新歌
    fname2 = "富士山下 - 陈奕迅.mp3"
    sim.set_play_request(fname2)
    sim.tick_ms += 900
    sim.invoke_a()
    assert sim.pending_w() == fname2 and sim.station_gen() == 3

    # 非 JSON / 短文件 / 无关字段 / 二进制噪声：不崩、不误触发 station_gen_
    noise_cases = [
        b"{}", b'{"other":"xxxxx","more":12345}', bytes(range(200)), b'{"play_req":"bad key name"}',
    ]
    for blob in noise_cases:
        sim.disk[sim.playlist_json_path()] = blob
        sim.tick_ms += 900
        sim.invoke_a()
    assert sim.station_gen() == 3, "noise file content changed station_gen_"
    print("  [ok] Cave A UTF-8 中文歌名 + 路径拼接 + 去重 + 清空重播同名 + 异常输入防护")


def test_cave_b_tail_loop_flag_and_empty_files(built):
    sim = SimCaves(built)
    sim.tick_ms = 100000
    sim.set_play_request("春风十里 - 鹿先森乐队.mp3")
    sim.invoke_a()
    assert sim.flag() == 1 and sim.sp() != 0

    # 1) [rsp+0x70] 循环标志非 0：立即 cb_done，不消费 FLAG、不做任何文件 IO、按原 jne 跳 0x18008ffb0
    c_gmfn, c_create = sim.counts["GetModuleFileNameW"], sim.counts["CreateFileW"]
    sim.setup_b_scene(["春风十里 - 鹿先森乐队.mp3", "b.mp3"], [0, 1], cur_pos=0, order_pos=1, loop_flag=1)
    stop, op = sim.invoke_b()
    assert stop == VA_RESUME_B_NZERO and op == 1
    assert sim.flag() == 1, "loop_flag != 0 must not consume FLAG"
    assert sim.counts["GetModuleFileNameW"] == c_gmfn and sim.counts["CreateFileW"] == c_create

    # 2) FLAG=0 且 order_pos != cur_pos+1：早退 cb_done 不读 lyrics JSON，跳 0x18008fb40
    sim.mem.wrint(sim.sp() + 0x1A08, 0, 8)
    sim.setup_b_scene(["a.mp3", "b.mp3", "c.mp3"], [2, 0, 1], cur_pos=0, order_pos=2, loop_flag=0)
    stop, op = sim.invoke_b()
    assert stop == VA_RESUME_B_ZERO and op == 2
    assert sim.counts["GetModuleFileNameW"] == c_gmfn and sim.counts["CreateFileW"] == c_create

    # 3) FLAG=1 但 files_ 为空（切回电台瞬间歌库未就绪）：保留 FLAG=1、不改 order_pos、不落 next_branch！
    target = "春风十里 - 鹿先森乐队.mp3"
    # 即使 lyrics JSON 里塞了指向其他位置的 next_request，FLAG 分支优先且空 files_ 直接 cb_done
    import json
    sim.disk[sim.lyrics_json_path()] = json.dumps(
        {"next_request": "c.mp3"}, separators=(",", ":")).encode("utf-8")
    sim.mem.wrint(sim.sp() + 0x1A08, 1, 8)
    # 确保私有堆里 PENDING 还是 target（当前还没被消费）
    assert sim.pending_w() == target
    sim.setup_b_scene([], [], cur_pos=0, order_pos=0, loop_flag=0)
    stop, op = sim.invoke_b()
    assert stop == VA_RESUME_B_ZERO and op == 0 and sim.flag() == 1, (
        "empty files_ must preserve FLAG and skip next_request")
    assert sim.counts["GetModuleFileNameW"] == c_gmfn, "empty files_ fell through to next_request disk read"

    # 4) 下一轮（Cave A 800ms 间隔内、不再跑 Cave A）files_ 就绪：同一请求被 Cave B 正确消费并换算 order_pos
    files = ["短歌.mp3", "一二三四五六七", target, "前缀加长版 - 超级长歌名英文版 abcdefghijklmno.mp3", "尾曲.mp3"]
    # files_ 下标 2 是 target；order = [4, 2, 0, 3, 1] 中下标 2 的位次 k=1
    order = [4, 2, 0, 3, 1]
    sim.setup_b_scene(files, order, cur_pos=3, order_pos=99, loop_flag=0)
    stop, op = sim.invoke_b()
    assert stop == VA_RESUME_B_ZERO and sim.flag() == 0 and op == 1, (stop, op, sim.flag())
    print("  [ok] Cave B 循环标志门控 / 原 cmp/jne 双尾跳 / 空 files_ 保 FLAG / 下轮消费与 order 位次换算 / SSO")


def test_cave_b_next_request_and_overlap_safety(built):
    import json
    sim = SimCaves(built)
    sim.tick_ms = 100000
    sim.invoke_a()   # 分配堆，FLAG=0
    files = [
        "歌手甲 - 很短短.mp3",
        "歌手乙 - Song Beta Long Name Edition 2026.mp3",
        "夜曲 - 周杰伦.mp3",
        "晴天 - 周杰伦.mp3",
        "起风了 - 买辣椒也用券 (Live 版).mp3",
        "孤勇者 - 陈奕迅.mp3",
    ]
    order = [5, 2, 0, 4, 1, 3]
    # next_request 指向 files[4] → 在 order 里位次 k = order.index(4) = 3
    target_fn = files[4]
    nr_key = b'"next_request":"'
    head = b'{"lyrics_on":true,'
    prefix_pad = b'"pad":"' + b"a" * (950 - len(head) - len(b'"pad":"') - 2) + b'",'
    assert len(head) + len(prefix_pad) == 950
    raw = head + prefix_pad + b'"next_request":"'
    assert raw.index(nr_key) == 950, raw.index(nr_key)
    raw = raw + target_fn.encode("utf-8") + b'"}'
    assert len(raw) < 1023, len(raw)
    sim.disk[sim.lyrics_json_path()] = raw

    sim.setup_b_scene(files, order, cur_pos=1, order_pos=2, loop_flag=0)  # cur_pos+1 == 2 == order_pos
    stop, op = sim.invoke_b()
    assert stop == VA_RESUME_B_ZERO and op == 3, (stop, op)
    assert sim.create_paths[-1] == sim.lyrics_json_path(), "Cave B read wrong json path"
    # MultiByteToWideChar 严格无重叠断言已在 mock 内对每次调用检查

    # order_pos != cur_pos+1 时不读 next_request（即使 lyrics JSON 有值）
    sim.setup_b_scene(files, order, cur_pos=1, order_pos=4, loop_flag=0)
    c_gmfn = sim.counts["GetModuleFileNameW"]
    stop, op = sim.invoke_b()
    assert stop == VA_RESUME_B_ZERO and op == 4 and sim.counts["GetModuleFileNameW"] == c_gmfn

    # 普通小 JSON（模拟真实 235B 环境，next_request 在 ~195B 处）也能正确命中
    sim.disk[sim.lyrics_json_path()] = json.dumps(
        {"lyrics_label_id": 9900008, "lyrics_on": True, "next_request": files[5]},
        ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    # files[5] = "孤勇者 - 陈奕迅.mp3"（10 字符，走非 SSO 或 SSO 边界；order.index(5)=0）
    sim.setup_b_scene(files, order, cur_pos=0, order_pos=1, loop_flag=0)  # order_pos(1) != cur_pos+1(1)? 1==1 触发！
    stop, op = sim.invoke_b()
    assert stop == VA_RESUME_B_ZERO and op == 0, (stop, op)

    # next_request 目标不在歌库 files_ 中：安全 cb_done、order_pos 不变
    sim.disk[sim.lyrics_json_path()] = b'{"next_request":"missing_file_not_in_pool.mp3"}'
    sim.setup_b_scene(files, order, cur_pos=0, order_pos=1, loop_flag=0)
    stop, op = sim.invoke_b()
    assert stop == VA_RESUME_B_ZERO and op == 1
    print("  [ok] Cave B next_request 读取（偏移 950B 不重叠 / 常规位置 / 未命中安全早退）")


def test_static_radio_ini_and_bridge_invariants():
    raw_ini = open(RADIO_INI, "rb").read()
    assert b"\r" not in raw_ini and raw_ini.count(b"\n") > 200, "radio.ini line endings broken (repo convention is LF)"
    kv = {}
    for line in raw_ini.decode("utf-8", "replace").splitlines():
        s = line.strip()
        if not s or s.startswith("#") or s.startswith(";") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        kv[k.strip()] = v.strip()
    assert kv.get("world_genre") == "none", kv.get("world_genre")
    assert kv.get("game_sound") == "1", kv.get("game_sound")
    assert kv.get("key_pause") == "INSERT" and kv.get("pad_pause") == "Y"
    raw_lf = raw_ini.replace(b"\r\n", b"\n")
    assert b"\nkey_pause=INSERT\n" in raw_lf
    assert b"\npad_pause=Y\n" in raw_lf

    br = open(os.path.join(LIB_DIR, "netease_radio_bridge.luau"), "rb").read()
    assert b"\r" not in br, "bridge must stay pure LF"
    for ln in br.decode("utf-8").splitlines():
        if not ln.lstrip().startswith("--"):
            assert "vise.storage" not in ln, "bridge code must not touch vise.storage: " + ln

    for fn in ("netease_playlist.luau", "netease_lyrics.luau"):
        b = open(os.path.join(SCRIPTS_DIR, fn), "rb").read()
        assert b"\r" not in b, fn + " must be pure LF"
        assert b"pcall(vise.log, clip_bytes(" in b
    print("  [ok] radio.ini（world_genre=none / game_sound=1 / LF）与 bridge 零 storage 不变量")


_tbl_payload = zlib.decompress(base64.b64decode("eNoV0MmiY0AAQNF9/4pFkRAseoEYioohxrKTZyg8CVJi+PpOb+/u3Mod5bjpw3VX4N2IQh4AMGP2DWlbdIq9I7gYU46YPNwHJtYLoc91Qz7P1W1rCJ3AIB9tc+RW0rmitQ6jeoO7Hfe+h1Ui7DloW8BNocZJ9zJWHceeSRs2JzpkxnJBDgGtrKYbARjzOLpGSbRUGfeM4mAr1C4dp231PtWtjOTFWnroQOlNnlWkZ3laz85migdhElqkrERoAfgEBrJi6EKAxj+VO3L/YZumwJUnp+4LKw/2yjkibe0XRr/upDAOQA5sf949Zh/7cMmP6QA+H9z3cyX4koFFE9HzlGlvwVy7PTXo7UCPB/9RsXfNvh9yEb02C7Df8LRz8RTrk4XneF1HnyFyrWcN7eZ97zwBt7VTmwZ/jdnXuS+FdgD1zSoBFPH09jskBShZGnI6NldLYaEpaDUlDgte0vcfmjHVr8tZ9+fFX7kfheK//wBPxJK9")).decode().split("\n")
INSTR_A_B64 = zlib.decompress(base64.b64decode(_tbl_payload[0]))
INSTR_B_B64 = zlib.decompress(base64.b64decode(_tbl_payload[1]))
SimCaves.INSTR_A_B64 = INSTR_A_B64
SimCaves.INSTR_B_B64 = INSTR_B_B64

LUA_HARNESS_LUA = r"""
-- 测试夹具（纯 Lua 5.1）：模拟 VISE 与 ui_kit，按脚本隔离 storage 文件归属、定时器与输入。
if bit32 == nil then
    local xort = {}
    for i = 0, 15 do
        xort[i] = {}
        for j = 0, 15 do
            local r = 0
            for b = 0, 3 do
                local bitv = 1 * (2 ^ b)
                local bi = math.floor(i / (2 ^ b)) % 2
                local bj = math.floor(j / (2 ^ b)) % 2
                if bi ~= bj then r = r + bitv end
            end
            xort[i][j] = r
        end
    end
    local function bxor(a, b)
        a = a % 4294967296
        b = b % 4294967296
        local out, mul = 0, 1
        for _ = 1, 8 do
            local da, db = a % 16, b % 16
            out = out + xort[da][db] * mul
            mul = mul * 16
            a = math.floor(a / 16)
            b = math.floor(b / 16)
        end
        return out
    end
    local function lshift(a, c)
        return (a % 4294967296 * (2 ^ (c % 32))) % 4294967296
    end
    local function rshift(a, c)
        return math.floor((a % 4294967296) / (2 ^ (c % 32))) % 4294967296
    end
    bit32 = { bxor = bxor, lshift = lshift, rshift = rshift }
end

buffer = {
    create = function(sz) return { sz = sz, data = "" } end,
    readstring = function(buf, off, len)
        off = off or 0
        return string.sub(buf.data or "", off + 1, off + len)
    end,
}

H = {
    now = 1000.0,
    game_ms = 1000000,
    station = 0xF60CF1EA,
    freeze_game_timer = false,
    labels = {},
    storages = { netease_lyrics = {}, netease_playlist = {} },
    storage_writes = { netease_lyrics = {}, netease_playlist = {} },
    timers = {},
    timer_seq = 0,
    ticks = { netease_lyrics = {}, netease_playlist = {} },
    huds = { netease_lyrics = {}, netease_playlist = {} },
    logs = {},
    notifications = {},
    pages = {},
    pad_down = {}, key_down = {}, pad_just = {}, key_just = {}, pad_axes = {},
    images_drawn = {},
    cur_script = "__harness",
    pr_history = {},
}

local function sget(k) local t = H.storages[H.cur_script]; return t and t[k] or nil end
local function sset(k, v)
    assert(type(v) ~= "table" and type(v) ~= "function",
        "vise.storage value must be scalar (key=" .. tostring(k) .. ")")
    if H.storages[H.cur_script] == nil then H.storages[H.cur_script] = {} end
    if H.storage_writes[H.cur_script] == nil then H.storage_writes[H.cur_script] = {} end
    H.storages[H.cur_script][k] = v
    if k == "play_request" and H.pr_history then H.pr_history[#H.pr_history + 1] = { v = v, t = H.now } end
    local w = H.storage_writes[H.cur_script]
    w[k] = (w[k] or 0) + 1
    return true
end

local ui_mt = {
    __index = function(_t, _k)
        return function() return true end
    end,
}
local vise_ui = {
    on_hud = function(fn)
        assert(H.huds[H.cur_script], "on_hud from unknown script")
        table.insert(H.huds[H.cur_script], fn)
    end,
    viewport_size = function() return 1920, 1080 end,
    draw_image = function(path, ...) H.images_drawn[#H.images_drawn + 1] = path; return true end,
    draw_rect = function(...) return true end,
    push_clip_rect = function(...) return true end,
    pop_clip_rect = function(...) return true end,
}
setmetatable(vise_ui, ui_mt)

vise = {
    time = {
        clock = function() return H.now end,
        date = function(_fmt) return "12:34:56" end,
    },
    log = function(s) H.logs[#H.logs + 1] = tostring(s) end,
    storage = { get = sget, set = sset },
    timer = {
        after = function(ms, fn)
            H.timer_seq = H.timer_seq + 1
            H.timers[#H.timers + 1] = { at = H.now + ms / 1000.0, seq = H.timer_seq, fn = fn, owner = H.cur_script }
        end,
    },
    on_tick = function(fn)
        assert(H.ticks[H.cur_script], "on_tick from unknown script")
        table.insert(H.ticks[H.cur_script], fn)
    end,
    ui = vise_ui,
    gameui = setmetatable({}, ui_mt),
    input = {
        pad_is_down = function(b) return H.pad_down[b] == true end,
        is_down = function(k) return H.key_down[k] == true end,
        pad_just_pressed = function(b) return H.pad_just[b] == true end,
        just_pressed = function(k) return H.key_just[k] == true end,
        pad_axis = function(a) return H.pad_axes[a] or 0.0 end,
    },
    native = {
        call = function(target, _sig, ...)
            local args = { ... }
            if target == "AUDIO::_GET_PLAYER_RADIO_STATION_HASH" then
                return H.station
            elseif target == "MISC::GET_GAME_TIMER" then
                return H.game_ms
            elseif target == "VISE::_GET_TEXT_LABEL" then
                local label, buf = args[1], args[2]
                local t = H.labels[label]
                if type(t) == "string" and #t > 0 then
                    buf.data = t
                    return #t
                end
                buf.data = ""
                return 0
            elseif target == "PAD::DISABLE_CONTROL_ACTION" then
                return true
            elseif target == "PAD::IS_CONTROL_PRESSED" then
                return false
            end
            return 0
        end,
    },
}

local UI = {}
H.UI = UI
function UI.page(opts)
    local p = { title = opts.title, tabs = opts.tabs or {}, hints = opts.hints, tab = 1, _open = false }
    for i, t in ipairs(p.tabs) do
        t.list = { rows = t.rows or {}, selected = 1, first = 1 }
    end
    function p:list()
        return self.tabs[self.tab] and self.tabs[self.tab].list
    end
    table.insert(H.pages, p)
    return p
end
function UI.is_open(p) return p and p._open == true end
function UI.toggle_open(p) p._open = not p._open end
function UI.close_all() for _, p in ipairs(H.pages) do p._open = false end end
function UI.action(label, cb) return { kind = "action", label = label, cb = cb } end
function UI.choice(label, options, index, on_change)
    return { kind = "choice", label = label, options = options, index = index, on_change = on_change }
end
function UI.info(label, body) return { kind = "info", label = label, body = body } end
function UI.notify(msg, _opts) H.notifications[#H.notifications + 1] = tostring(msg) end
function UI.tick(_dt) end
package.preload["ui_kit"] = function() return UI end

function H.load_script(name, path)
    local prev = H.cur_script
    H.cur_script = name
    local f, err = loadfile(path)
    assert(f, "loadfile failed: " .. tostring(err))
    f()
    H.cur_script = prev
end

local unpack_fn = table.unpack or unpack
function H.call_as(script_name, fn, ...)
    assert(type(fn) == "function", "H.call_as expects a function")
    local prev = H.cur_script
    H.cur_script = script_name
    local res = { pcall(fn, ...) }
    H.cur_script = prev
    if not res[1] then error(res[2], 2) end
    return unpack_fn(res, 2, #res)
end

function H.set_labels(th, tt, ah, at)
    H.labels = {}
    if th and tt and tt ~= "" then H.labels[th] = tt end
    if ah and at and at ~= "" then H.labels[ah] = at end
end

function H.play_index(i)
    local s = H.POOL[i]
    assert(s, "no pool song at index " .. tostring(i))
    H.label_seq = (H.label_seq or 0) + 1
    local slot = (H.label_seq % 1000) + 1
    H.set_labels(H.HASH_S[slot], s.t, H.HASH_A[slot], s.a)
end

function H.step_one(dt, which)
    H.now = H.now + dt
    if not H.freeze_game_timer then
        H.game_ms = H.game_ms + math.floor(dt * 1000 + 0.5)
    end
    -- 先触发到期定时器（按 (at, seq) 顺序，回调归属 owner 脚本）
    for _ = 1, 200 do
        local best_i, best = nil, nil
        for i, t in ipairs(H.timers) do
            if t.at <= H.now then
                if best == nil or t.at < best.at or (t.at == best.at and t.seq < best.seq) then
                    best_i, best = i, t
                end
            end
        end
        if best == nil then break end
        table.remove(H.timers, best_i)
        local prev = H.cur_script
        H.cur_script = best.owner
        best.fn()
        H.cur_script = prev
    end
    local order
    if which == "lyrics" then
        order = { "netease_lyrics" }
    elseif which == "playlist" then
        order = { "netease_playlist" }
    else
        order = { "netease_lyrics", "netease_playlist" }
    end
    for _, sname in ipairs(order) do
        local list = H.ticks[sname]
        for i = 1, #list do
            local prev = H.cur_script
            H.cur_script = sname
            list[i](dt)
            H.cur_script = prev
        end
    end
    H.pad_just = {}
    H.key_just = {}
end

function H.advance(seconds, dt, which)
    local n = math.max(1, math.floor(seconds / dt + 0.5))
    for _ = 1, n do
        H.step_one(dt, which)
    end
end

function H.json_encode_flat(t)
    local keys = {}
    for k, v in pairs(t) do
        assert(type(v) ~= "table", "storage value must be scalar for key " .. tostring(k))
        keys[#keys + 1] = tostring(k)
    end
    table.sort(keys)
    local parts = {}
    for _, k in ipairs(keys) do
        local v = t[k]
        local vs
        if type(v) == "string" then
            vs = '"' .. v:gsub('\\', '\\\\'):gsub('"', '\\"'):gsub('\n', '\\n'):gsub('\r', '\\r') .. '"'
        elseif type(v) == "boolean" or type(v) == "number" then
            vs = tostring(v)
        else
            vs = "null"
        end
        parts[#parts + 1] = '"' .. k .. '":' .. vs
    end
    return "{" .. table.concat(parts, ",") .. "}"
end

function H.hint_image_count()
    H.images_drawn = {}
    local prev = H.cur_script
    for _, fn in ipairs(H.huds.netease_lyrics) do
        H.cur_script = "netease_lyrics"
        fn()
    end
    H.cur_script = prev
    local n = 0
    for _, p in ipairs(H.images_drawn) do
        if type(p) == "string" and (p:match("^next_test_") or p:match("^now_test_")) then
            n = n + 1
        end
    end
    return n
end

function H.logs_contain(sub)
    for _, s in ipairs(H.logs) do
        if s:find(sub, 1, true) then return true end
    end
    return false
end

function H.logs_count(sub)
    local n = 0
    for _, s in ipairs(H.logs) do
        if s:find(sub, 1, true) then n = n + 1 end
    end
    return n
end

function H.count_keys(t)
    local n = 0
    for _ in pairs(t) do n = n + 1 end
    return n
end

function H.index_of_fn(fn)
    for i, s in ipairs(H.POOL) do
        if s.f == fn then return i end
    end
    return nil
end
"""


def py_joaat(s):
    h = 0
    for ch in s:
        c = ord(ch)
        if 65 <= c <= 90:
            c += 32
        h = (h + c) & 0xFFFFFFFF
        h = (h + ((h << 10) & 0xFFFFFFFF)) & 0xFFFFFFFF
        h ^= (h >> 6)
    h = (h + ((h << 3) & 0xFFFFFFFF)) & 0xFFFFFFFF
    h ^= (h >> 11)
    h = (h + ((h << 15) & 0xFFFFFFFF)) & 0xFFFFFFFF
    return h & 0xFFFFFFFF


def lua_val(v):
    import json as _json
    if v is None:
        return "nil"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, str):
        assert all(ord(c) >= 32 for c in v), "test strings must not contain control chars"
        return _json.dumps(v, ensure_ascii=False)
    if isinstance(v, dict):
        return "{" + ",".join(("[%d]=%s" % (k, lua_val(val))) if isinstance(k, int) else ("[%s]=%s" % (lua_val(str(k)), lua_val(val))) for k, val in v.items()) + "}"
    if isinstance(v, (list, tuple)):
        return "{" + ",".join(lua_val(x) for x in v) + "}"
    raise TypeError("unsupported lua_val type: %r" % type(v))


def make_pool(n, with_missing_fn=False):
    pool = [
        {"t": "(I Like) The Way You Love Me", "a": "Michael Jackson",
         "f": "(I Like) The Way You Love Me - Michael Jackson.mp3", "s": "local", "d": "ILike"},
    ]
    for i in range(2, n + 1):
        src = ("netease", "qq", "kugou", "local")[i % 4]
        pool.append({
            "t": "歌曲标题%d号" % i,
            "a": "歌手%d" % (i % 17),
            "f": "歌名_%d_%s.mp3" % (i, "甲乙丙丁戊己庚辛"[(i - 2) % 8]),
            "s": src,
            "d": "Song %d" % i,
        })
    if with_missing_fn and len(pool) >= 4:
        pool[2] = {"t": "没有文件名特殊歌", "a": "测试歌手", "f": "", "s": "netease", "d": "NoFile"}
    return pool
LUA_SCENARIOS = {}

LUA_SCENARIOS["bridge_pure_functions"] = (r"""
package.path = LP_BRIDGE .. "/?.luau;" .. package.path
local bridge = require("netease_radio_bridge")

-- 三档开关纯函数
assert(bridge.normalize_hint_mode(1) == 1 and bridge.normalize_hint_mode(2) == 2 and bridge.normalize_hint_mode(3) == 3)
assert(bridge.normalize_hint_mode(0) == 1 and bridge.normalize_hint_mode(4) == 1)
assert(bridge.normalize_hint_mode("2") == 2 and bridge.normalize_hint_mode("3") == 3)
assert(bridge.normalize_hint_mode(nil) == 1 and bridge.normalize_hint_mode(true) == 1)
assert(bridge.hint_visible(1, false) == true and bridge.hint_visible(1, true) == true)
assert(bridge.hint_visible(2, false) == false and bridge.hint_visible(2, true) == true)
assert(bridge.hint_visible(3, false) == false and bridge.hint_visible(3, true) == false)

-- pick_random 三档退避：避开当前曲(cur_key / cur_fn) + avoid_set；库极小退避也不死锁
local songs = {}
for i = 1, 5 do songs[i] = { t = "T" .. i, a = "A" .. i, f = "f" .. i .. ".mp3" } end
local cur_key = bridge.song_key(songs[2])
local cur_fn = "f2.mp3"
local avoid = { ["f3.mp3"] = true, ["f4.mp3"] = true }

-- 候选池 = {1, 5}（避开 cur 2 和 avoid 3,4）
local idx_last, s_last = bridge.pick_random(songs, cur_key, cur_fn, avoid, function(_a, b) return b end)
assert(idx_last == 5 and s_last.f == "f5.mp3")
local idx_first, s_first = bridge.pick_random(songs, cur_key, cur_fn, avoid, function(a, _b) return a end)
assert(idx_first == 1 and s_first.f == "f1.mp3")

-- 随机 200 次也绝不返回当前曲或 avoid
math.randomseed(7)
for _ = 1, 200 do
    local _, s = bridge.pick_random(songs, cur_key, cur_fn, avoid, nil)
    assert(s and s.f ~= cur_fn and not avoid[s.f])
end

-- 第 2 档：候选池太窄（除了当前曲全在 avoid）时退避只排除 cur，仍能选到别的歌且绝不选当前曲
local only_cur_avoid = {}
for i = 3, 5 do only_cur_avoid["f" .. i .. ".mp3"] = true end
only_cur_avoid["f2.mp3"] = true -- 把 avoid 拉满甚至包含 cur，仍不会返回 cur
for _ = 1, 100 do
    local _, s = bridge.pick_random(songs, cur_key, cur_fn, only_cur_avoid, nil)
    assert(s and s.f ~= cur_fn, "must never re-pick current song when alternatives exist")
end

-- cur_key 未知（插件歌名被截断 / 不在库中）但 cur_fn 已知 → 依然靠 cur_fn 排除当前曲文件
local idx_unk = bridge.pick_random(songs, "未知标签 - 未知歌手", "f1.mp3", {}, nil)
assert(type(idx_unk) == "number" and idx_unk ~= 1, "cur_fn fallback must not pick f1.mp3")
local _, s_unk = bridge.pick_random(songs, "未知标签 - 未知歌手", "f1.mp3", {}, function(a, _b) return a end)
assert(s_unk and s_unk.f ~= "f1.mp3")

-- 第 3 档：只有 1 首歌时返回这一首（小曲库不卡死）
local one = { { t = "Only", a = "One", f = "only.mp3" } }
local i1, s1 = bridge.pick_random(one, bridge.song_key(one[1]), "only.mp3", {}, nil)
assert(i1 == 1 and s1.f == "only.mp3")

-- 无文件名记录被跳过；全是无 f 记录返回 nil
local _, s_bad = bridge.pick_random({ { t = "x", a = "y", f = "" } }, "x", "", {}, nil)
assert(s_bad == nil)

-- remember_recent：去重提前、上限淘汰同步清 set、忽略空值
local list, set = {}, {}
bridge.remember_recent(list, set, "a.mp3", 5)
bridge.remember_recent(list, set, "b.mp3", 5)
bridge.remember_recent(list, set, "c.mp3", 5)
bridge.remember_recent(list, set, "b.mp3", 5)
assert(list[1] == "b.mp3" and list[2] == "c.mp3" and list[3] == "a.mp3" and #list == 3)
bridge.remember_recent(list, set, "d.mp3", 5)
bridge.remember_recent(list, set, "e.mp3", 5)
bridge.remember_recent(list, set, "f.mp3", 5) -- 淘汰 a.mp3
assert(#list == 5 and set["a.mp3"] == nil and set["b.mp3"] == true and list[5] == "c.mp3" and list[1] == "f.mp3")
bridge.remember_recent(list, set, "", 5)
bridge.remember_recent(list, set, nil, 5)
assert(#list == 5)

-- 点播兜底队列：上限 4 丢最旧、先进先出、清空
bridge.clear_play_requests()
assert(bridge.pop_play_request() == nil)
bridge.push_play_request("q1.mp3")
bridge.push_play_request("q2.mp3")
bridge.push_play_request("q3.mp3")
bridge.push_play_request("q4.mp3")
bridge.push_play_request("q5.mp3") -- 队列上限 4：q1 被丢最旧
bridge.push_play_request("") -- 忽略空串
local qorder = {}
while true do
    local f = bridge.pop_play_request()
    if not f then break end
    qorder[#qorder + 1] = f
end
assert(#qorder == 4 and qorder[1] == "q2.mp3" and qorder[4] == "q5.mp3")
return "ok"
""", 0)

LUA_SCENARIOS["hint_modes_draw_gate"] = (r"""
math.randomseed(12345)
H.load_script("netease_playlist", LP_PLAYLIST)
H.load_script("netease_lyrics", LP_LYRICS)
local bridge = require("netease_radio_bridge")

-- 初始模拟插件播放第 1 首固定曲
H.station = 0xF60CF1EA
H.play_index(1)
H.advance(0.5, 0.05, "lyrics")
assert(H.huds.netease_lyrics and #H.huds.netease_lyrics >= 1, "lyrics on_hud not registered")

-- mode 1（默认）：轮盘关/开都画提示卡
bridge.hint_mode = 1
H.pad_down["DPAD_LEFT"] = false
H.key_down["LEFT"] = false
assert(H.hint_image_count() >= 1, "mode 1 wheel-closed must draw hints")

H.pad_down["DPAD_LEFT"] = true
assert(H.hint_image_count() >= 1, "mode 1 wheel-open must draw hints")
H.pad_down["DPAD_LEFT"] = false

-- 键盘左方向键也算轮盘打开（bridge.wheel_open 判 DPAD_LEFT / LEFT）
H.key_down["LEFT"] = true
bridge.hint_mode = 2
assert(H.hint_image_count() >= 1, "mode 2 keyboard LEFT (wheel open) must draw hints")
H.key_down["LEFT"] = false

-- mode 2（仅轮盘内显示）：刚换歌提示窗口内，轮盘关闭也绝不画
bridge.hint_mode = 2
H.pad_down["DPAD_LEFT"] = false
H.key_down["LEFT"] = false
H.play_index(5)
H.advance(0.3, 0.05, "lyrics") -- 刚切新歌，提示窗口极新鲜
assert(H.hint_image_count() == 0, "mode 2 wheel-closed must NOT draw hints even right after song change")
H.pad_down["DPAD_LEFT"] = true
assert(H.hint_image_count() >= 1, "mode 2 wheel-open must draw hints")
H.pad_down["DPAD_LEFT"] = false

-- mode 3（全部关闭）：轮盘关、轮盘开都不画提示卡，但 next_request 与切歌逻辑照常工作
bridge.hint_mode = 3
local prev_nr = H.storages.netease_lyrics.next_request
H.play_index(9)
H.advance(0.35, 0.05, "lyrics")
local nr3 = H.storages.netease_lyrics.next_request
assert(type(nr3) == "string" and nr3 ~= "" and nr3 ~= prev_nr, "next_request must still be refreshed in mode 3")
assert(H.hint_image_count() == 0, "mode 3 wheel-closed must NOT draw hints")
H.pad_down["DPAD_LEFT"] = true
assert(H.hint_image_count() == 0, "mode 3 wheel-open must NOT draw hints")
H.pad_down["DPAD_LEFT"] = false

-- mode 3 下切回云电台逻辑也照常：切走 3.5s 切回仍立即 arm 随机换歌
H.station = 0x11223344
H.advance(3.5, 0.05, "lyrics")
H.logs = {}
H.station = 0xF60CF1EA
H.advance(0.1, 0.05, "lyrics")
assert(H.logs_contain("arm random switch (resume"), "mode 3 must not break resume random switch")

-- 切回 mode 1 立即恢复常显
bridge.hint_mode = 1
H.pad_down["DPAD_LEFT"] = true
assert(H.hint_image_count() >= 1, "switching back to mode 1 restores hints")

assert(not H.logs_contain("hint error:"), "draw_hints raised a Lua error")
assert(not H.logs_contain("hud error:"), "draw_lyrics raised a Lua error")
assert(not H.logs_contain("random switch error"), "step_random_switch raised a Lua error")
return "ok"
""", 24)

LUA_SCENARIOS["lyrics_storage_and_recent_avoidance"] = (r"""
math.randomseed(999)
-- 预置一些歌词设置 storage（模拟老玩家已有配置），测试白名单与 JSON 大小
H.storages.netease_lyrics.lyrics_on = true
H.storages.netease_lyrics.lyrics_font_scale = 1.0
H.storages.netease_lyrics.lyrics_right_frac = 0.035
H.storages.netease_lyrics.lyrics_bottom_frac = 0.78
H.storages.netease_lyrics.lyrics_layout_ver = 3
H.storages.netease_lyrics.lyrics_label_id = 9900000

H.load_script("netease_playlist", LP_PLAYLIST)
H.load_script("netease_lyrics", LP_LYRICS)
local bridge = require("netease_radio_bridge")

local allowed = {
    lyrics_on = true, lyrics_font_scale = true, lyrics_right_frac = true, lyrics_bottom_frac = true,
    lyrics_layout_ver = true, lyrics_ui_rows = true, lyrics_ui_section = true, lyrics_label_id = true,
    next_request = true,
}

H.station = 0xF60CF1EA
local played_fns = {}
for k = 1, 70 do
    H.play_index(k)
    played_fns[k] = H.POOL[k].f
    H.advance(0.35, 0.05, "lyrics")
    local st = H.storages.netease_lyrics
    for key, _ in pairs(st) do
        assert(allowed[key], "unexpected key in netease_lyrics.json: " .. tostring(key))
    end
    assert(st.hint_mode == nil, "hint_mode must NEVER be written into netease_lyrics.json")
    assert(st.play_request == nil, "play_request must NEVER be written into netease_lyrics.json by lyrics script")

    local json = H.json_encode_flat(st)
    local pos = json:find('"next_request":"', 1, true)
    assert(pos ~= nil and pos < 300, '"next_request" key not near start of JSON (pos=' .. tostring(pos) .. ')')
    assert(#json < 1023, "lyrics JSON exceeded Cave B 1023-byte read limit: " .. #json)

    -- 模拟 Cave B 在 1023B 内解析 next_request 值（找下一个 '"' 或最多 120B）
    local val_start = pos + #'"next_request":"'
    local tail = json:sub(val_start, math.min(1023, val_start + 120 - 1))
    local quote_pos = tail:find('"', 1, true)
    local cave_b_val = quote_pos and tail:sub(1, quote_pos - 1) or tail
    assert(cave_b_val == st.next_request, "Cave B would read truncated next_request")

    -- 避开最近播放：刚播的最近 min(k,60) 首绝不作为 next_request（60 上限外的池子 >20 首可选，第 1 档必非空）
    local nr = st.next_request
    assert(H.index_of_fn(nr) ~= nil, "next_request not from pool")
    local lo = math.max(1, k - 59)
    for j = lo, k do
        assert(nr ~= played_fns[j], "next_request re-picked a recently played song within window (k=" .. k .. ", j=" .. j .. ")")
    end
end

-- 长歌名被插件 24 字截断（cur_key 为 cut24 形式）也能识别当前曲避免重复点自己；2 首小曲库也只播另一首
local long_a = "这是一个非常非常长超过三十个汉字的歌手名字测试专用前缀甲乙丙丁"
local long_t = "这是一首标题也非常非常非常长超过三十六个汉字的歌曲名字测试专用曲目序号一二"
local s1 = { t = long_t, a = long_a, f = "超长歌名A.mp3", s = "netease", d = "LongA" }
local s2 = { t = "短歌B", a = "歌手B", f = "短歌B.mp3", s = "netease", d = "ShortB" }
local full_key = bridge.song_key(s1)
local cut_key = bridge.song_cut_key(s1)
assert(#cut_key < #full_key, "cut24 must shorten 24+ char UTF-8 string")
assert(bridge.match_current_index({ s1, s2 }, full_key) == 1)
assert(bridge.match_current_index({ s1, s2 }, cut_key) == 1)
for _ = 1, 50 do
    local _, s = bridge.pick_random({ s1, s2 }, cut_key, s1.f, { [s1.f] = true }, nil)
    assert(s and s.f == s2.f, "truncated current key failed to exclude current song")
end
return "ok"
""", 80)
LUA_SCENARIOS["resume_random_switch_lifecycle"] = (r"""
math.randomseed(2026)
H.load_script("netease_playlist", LP_PLAYLIST)
H.load_script("netease_lyrics", LP_LYRICS)
local bridge = require("netease_radio_bridge")
H.station = 0xF60CF1EA

-- 开局首次认歌后 1 秒 boot 随机自动换掉固定第 0 首（顺便先把 boot 状态闭环）
H.play_index(1)
H.advance(3.0, 0.05, "both")
assert(H.logs_contain("arm random switch (boot"), "boot random switch did not fire ~1s after first recognition")
local boot_fn = H.storages.netease_lyrics.next_request
assert(boot_fn ~= H.POOL[1].f, "boot random switch picked the fixed first song")

-- 切走 4 秒
H.logs = {}
H.station = 0x55667788
H.advance(4.0, 0.05, "both")
assert(H.storages.netease_lyrics.next_request ~= nil, "next_request missing while away")

-- 人为塞入一个陈旧 next_request（模拟几小时前残留在歌词 json 里的旧值）
H.storages.netease_lyrics.next_request = "陈旧残留_几小时前.mp3"
H.logs = {}
H.station = 0xF60CF1EA
H.step_one(0.05, "both")
local target1 = H.storages.netease_lyrics.next_request
assert(type(target1) == "string" and target1 ~= "" and target1 ~= "陈旧残留_几小时前.mp3",
    "stale next_request not replaced immediately on switch-back")
assert(target1 ~= H.POOL[1].f, "resume random switch target equals currently playing song")
assert(H.logs_contain("arm random switch (resume"), "resume random switch not armed immediately after away >= 3s")

-- 插件一直没换上（模拟 Cave B 未命中循环标志等情况）：1.2s 内不该往点播队列塞，1.2s 后才走队列兜底
H.logs = {}
H.advance(1.0, 0.05, "both")
assert(not H.logs_contain("random switch fallback push"), "fallback pushed too early (< 1.2s)")
assert(H.storages.netease_lyrics.play_request == nil, "lyrics must never write play_request directly")

H.advance(0.4, 0.05, "both") -- 累计 ~1.45s：> 1.2s 触发 push，歌单脚本在 ≥0.9s 间隔下立即消费写 play_request
assert(H.logs_contain("random switch fallback push"), "fallback queue push did not happen after 1.2s")
assert(H.storages.netease_playlist.play_request == target1,
    "playlist did not write target fn to its own play_request: " .. tostring(H.storages.netease_playlist.play_request) .. " vs " .. tostring(target1))
assert(H.storages.netease_lyrics.play_request == nil)

-- 插件响应点播切到目标歌 → 歌词脚本确认成功并停止重试
H.play_index(H.index_of_fn(target1))
H.logs = {}
H.advance(0.5, 0.05, "both")
assert(H.logs_contain("random switch ok after"), "random switch completion not confirmed after target song played")
H.logs = {}
H.advance(1.6, 0.05, "both") -- 等 1.5s timer 清空 play_request，也验证不会重复 push
assert(H.storages.netease_playlist.play_request == "", "play_request not cleared after 1.5s")
assert(not H.logs_contain("random switch fallback push"), "repeated fallback pushes after switch succeeded")

-- 短切走 < 1 秒（0.6s）：不触发随机换歌，走原地续播 t += away
H.advance(1.0, 0.05, "lyrics")
H.logs = {}
H.station = 0x55667788
H.advance(0.6, 0.05, "lyrics")
H.station = 0xF60CF1EA
H.advance(0.5, 0.05, "lyrics")
assert(not H.logs_contain("arm random switch (resume"), "short leave (<1s) must not arm random switch")
assert(H.logs_contain("same song after"), "short leave (<1s) should keep same song and compensate t += away")

-- 切走 1~3 秒（1.2s）：新阈值超过 1 秒就应随机换歌，不再续播原曲
H.logs = {}
H.station = 0x55667788
H.advance(1.2, 0.05, "lyrics")
H.station = 0xF60CF1EA
H.step_one(0.05, "lyrics")
assert(H.logs_contain("arm random switch (resume"), "leave >1s must arm random switch (new 1s threshold)")

-- 切回后一直不换歌 → 兜底 push 一次，再过 4s 超时放弃且绝不无限重试
H.logs = {}
H.station = 0x55667788
H.advance(3.5, 0.05, "lyrics")
H.station = 0xF60CF1EA
H.step_one(0.05, "lyrics")
assert(H.logs_contain("arm random switch (resume"), "second resume random switch not armed")
H.logs = {}
H.advance(6.5, 0.05, "both") -- 1.2s push + 4.0s timeout + 余量
assert(H.logs_count("random switch fallback push") == 1, "fallback push count != 1: " .. H.logs_count("random switch fallback push"))
assert(H.logs_contain("random switch timeout, stop retrying"), "random switch timeout stop-retrying not reached")
H.logs = {}
H.advance(4.0, 0.05, "both")
assert(H.logs_count("random switch fallback push") == 0, "kept retrying after timeout stop")

-- 手动点播让行：正在随机跟踪时玩家手动点歌（last_manual_play_at 更新）→ age > 0.5 后放弃随机不抢播
H.station = 0x55667788
H.advance(3.5, 0.05, "lyrics")
H.station = 0xF60CF1EA
H.logs = {}
H.step_one(0.05, "lyrics")
assert(H.logs_contain("arm random switch (resume"), "third resume arm missing")
bridge.last_manual_play_at = H.now
H.logs = {}
H.advance(0.7, 0.05, "lyrics") -- age > 0.5 且冷却 5s 内
assert(H.logs_contain("random switch yielded to manual play"), "manual play did not yield/cancel pending random switch")

-- 切走前/切回前处于手动点播冷却内（<5s）→ 切回本身不 arm 随机（避免抢玩家刚点的歌）
bridge.last_manual_play_at = H.now
H.station = 0x55667788
H.advance(3.4, 0.05, "lyrics")
bridge.last_manual_play_at = H.now - 0.5 -- 切回前 0.5s 刚手动点播
H.logs = {}
H.station = 0xF60CF1EA
H.advance(0.3, 0.05, "lyrics")
assert(not H.logs_contain("arm random switch (resume"), "resume random switch should yield to recent manual play")

assert(H.storages.netease_lyrics.play_request == nil, "lyrics storage polluted with play_request")
assert(not H.logs_contain("random switch error"), "step_random_switch error")
return "ok"
""", 50)

LUA_SCENARIOS["boot_random_yield_manual"] = (r"""
math.randomseed(77)
-- 场景 A：开局播固定第 0 首，玩家没动 → 1 秒后自动随机换掉，且目标是新歌不是第 0 首
H.load_script("netease_playlist", LP_PLAYLIST)
H.load_script("netease_lyrics", LP_LYRICS)
local bridge = require("netease_radio_bridge")
H.station = 0xF60CF1EA
H.play_index(1)
H.advance(0.3, 0.05, "both")
assert(H.storages.netease_lyrics.next_request ~= nil)
H.advance(1.2, 0.05, "both")
assert(H.logs_contain("arm random switch (boot"), "boot random did not fire after 1s idle")
H.advance(1.0, 0.05, "both") -- 到切回后 > 1.2s 触发兜底队列消费
local got_non_first = false
for _, rec in ipairs(H.pr_history) do
    if rec.v ~= "" and rec.v ~= H.POOL[1].f then got_non_first = true end
end
assert(got_non_first, "boot fallback never issued a non-first song play_request")
assert(H.storages.netease_lyrics.next_request ~= H.POOL[1].f, "next_request still equals fixed first song during boot random")

-- 场景 B：在干净 storage 下重启一次，玩家开局 0.4s（boot 1s 到期前）手动点第 3 首 → boot 随机必须让位不触发
package.loaded["netease_lyrics"] = nil
H.logs = {}
H.storages.netease_lyrics = {}
H.storages.netease_playlist = {}
H.timers = {}
H.ticks = { netease_lyrics = {}, netease_playlist = {} }
H.huds = { netease_lyrics = {}, netease_playlist = {} }
H.pages = {}
-- 重新 require 歌单前清 package.loaded 中歌单数据模块缓存保留 lib，但新加载歌单脚本拿新 local 状态
package.loaded["netease_radio_bridge"] = nil
bridge = require("netease_radio_bridge")
H.load_script("netease_playlist", LP_PLAYLIST)
H.load_script("netease_lyrics", LP_LYRICS)
bridge = require("netease_radio_bridge")
math.randomseed(77)
H.station = 0xF60CF1EA
H.play_index(1)
H.advance(0.4, 0.05, "lyrics") -- 已认出歌并挂上 boot_random_at，尚未到 1s
local page = H.pages[#H.pages]
local rows = page.tabs[1].list.rows
H.call_as("netease_playlist", rows[3].cb) -- 模拟玩家手动点歌第 3 首（触发 play_song → 记 last_manual_play_at、写 playlist play_request、关菜单）
local manual_fn = H.storages.netease_playlist.play_request
assert(manual_fn == H.POOL[3].f, "manual click did not write chosen song to playlist play_request")
assert(bridge.last_manual_play_at > 0, "manual click did not record last_manual_play_at")
H.advance(1.8, 0.05, "both")
assert(not H.logs_contain("arm random switch (boot"), "boot random fired despite recent manual play")
-- 手动点播 1.5s 后 play_request 正常清空（没被乱改成别的歌）
assert(H.storages.netease_playlist.play_request == "" or H.storages.netease_playlist.play_request == H.POOL[3].f)
assert(H.storages.netease_lyrics.play_request == nil)
return "ok"
""", 20)
LUA_SCENARIOS["playlist_menu_settings_three_modes"] = (r"""
math.randomseed(4242)
-- 预置存储值 "3"（字符串形式也要兼容 normalize）→ 启动即恢复 mode 3
H.storages.netease_playlist.hint_mode = "3"
H.load_script("netease_playlist", LP_PLAYLIST)
local bridge = require("netease_radio_bridge")
assert(bridge.hint_mode == 3, "playlist startup did not restore hint_mode from its storage")

local page = H.pages[1]
assert(page ~= nil, "playlist UI.page not created")

-- 没开轮盘 + 非云电台时按 START / F7 都不开菜单（避免误触）
H.station = 0x11223344
H.key_just["F7"] = true
H.step_one(0.05, "playlist")
assert(not H.UI.is_open(page), "menu opened on non-Custom radio")

H.station = 0xF60CF1EA
H.advance(0.3, 0.05, "playlist") -- 刷过 0.2s radio_ready 缓存
H.pad_down["DPAD_LEFT"] = false
H.key_down["LEFT"] = false
H.pad_just["START"] = true
H.step_one(0.05, "playlist")
assert(not H.UI.is_open(page), "menu opened while radio wheel closed")

-- 轮盘打开（手柄十字左）+ START 开菜单
H.pad_down["DPAD_LEFT"] = true
H.advance(0.25, 0.05, "playlist")
H.pad_just["START"] = true
H.step_one(0.05, "playlist")
assert(H.UI.is_open(page), "START did not open playlist menu when wheel open on Custom")

-- 切到最后一个「设置」标签页
local last_idx = #page.tabs
assert(last_idx >= 2)
page.tab = last_idx
H.step_one(0.05, "playlist")
assert(page.title == "设置", "unexpected settings tab title: " .. tostring(page.title))
assert(type(page.extra_hints) == "table" and #page.extra_hints == 3)
assert(page.extra_hints[1][1] == "left" and page.extra_hints[2][1] == "accept" and page.extra_hints[3][1] == "tab_left",
    "settings_hints must only use ui_kit-known icon keys 'left'/'accept'/'tab_left'")

local list = page.tabs[last_idx].list
assert(#list.rows == 1, "settings tab must have exactly 1 row")
local row = list.rows[1]
assert(row.kind == "choice", "settings row must be UI.choice")
assert(#row.options == 3 and row.options[1] == "全部显示" and row.options[2] == "仅轮盘内显示" and row.options[3] == "全部关闭")
assert(row.index == 3, "settings choice index should equal restored hint_mode=3")

-- 1) 右摇杆 RX 左推一下：3 → 2，回中再左推一下：2 → 1
H.pad_axes["RX"] = -1.0
H.step_one(0.05, "playlist")
H.pad_axes["RX"] = 0.0
H.step_one(0.05, "playlist")
H.step_one(0.05, "playlist")
assert(bridge.hint_mode == 2 and row.index == 2, "RX left did not cycle 3 -> 2")
H.pad_axes["RX"] = -1.0
H.step_one(0.05, "playlist")
H.pad_axes["RX"] = 0.0
H.step_one(0.05, "playlist")
H.step_one(0.05, "playlist")
assert(bridge.hint_mode == 1 and row.index == 1, "RX left did not cycle 2 -> 1")
assert(H.storages.netease_playlist.hint_mode == 1, "hint_mode not persisted in playlist storage")

-- 2) 右摇杆 RX 右推一下：1 → 2；再右推一下：2 → 3（需先回中再推才触发第二次）
H.pad_axes["RX"] = 1.0
H.step_one(0.05, "playlist")
H.pad_axes["RX"] = 0.0
H.step_one(0.05, "playlist")
H.step_one(0.05, "playlist")
assert(bridge.hint_mode == 2 and row.index == 2, "RX right did not cycle 1 -> 2")
H.pad_axes["RX"] = 1.0
H.step_one(0.05, "playlist")
H.pad_axes["RX"] = 0.0
H.step_one(0.05, "playlist")
H.step_one(0.05, "playlist")
assert(bridge.hint_mode == 3 and row.index == 3, "RX right did not cycle 2 -> 3")
-- 先设回 2 档，然后推右 RX 并保持不回中连续 5 帧：只应从 2 到 3 一次，绝不回绕连跳
H.call_as("netease_playlist", row.on_change, row.options[2], 2)
assert(bridge.hint_mode == 2)
H.pad_axes["RX"] = 1.0
for _ = 1, 5 do H.step_one(0.05, "playlist") end
assert(bridge.hint_mode == 3 and row.index == 3, "holding RX caused multi-step repeat without returning to neutral")
H.pad_axes["RX"] = 0.0
H.step_one(0.05, "playlist")

-- 3) 直接触发 UI.choice 的 on_change（对应菜单里选择项）：选 2
H.call_as("netease_playlist", row.on_change, row.options[2], 2)
assert(bridge.hint_mode == 2 and row.index == 2 and H.storages.netease_playlist.hint_mode == 2)
assert(type(row.detail) == "table" and type(row.detail.body) == "string" and #row.detail.body > 0)

-- 持久化值只能写到歌单自己的 storage，绝不污染歌词 JSON
assert(H.storages.netease_lyrics.hint_mode == nil, "hint_mode leaked into netease_lyrics storage")
assert(H.count_keys(H.storages.netease_playlist) <= 2, "unexpected extra keys in playlist storage (expected hint_mode/play_request only)")

-- 关菜单（再按一次 START）→ 外部改 storage（模拟同步脚本 / 重启预设为 3）→ 重开菜单强制刷新 rows 与选中档
H.pad_just["START"] = true
H.step_one(0.05, "playlist")
assert(not H.UI.is_open(page), "second START did not close menu")
H.storages.netease_playlist.hint_mode = 2
bridge.hint_mode = 2
-- 重新加载模拟重启脚本时 hint_row 局部变量重建（在同一实例中关闭重开会复用/重建行）
H.pad_just["START"] = true
H.step_one(0.05, "playlist")
assert(H.UI.is_open(page), "reopen via START failed")
assert(page.title == "设置", "reopened settings tab title wrong: " .. tostring(page.title))
list = page.tabs[last_idx].list
assert(#list.rows == 1 and list.rows[1].kind == "choice")

-- 键盘 F7 关、F7 开（轮盘用键盘左方向键打开也能识别）
H.key_just["F7"] = true
H.step_one(0.05, "playlist")
assert(not H.UI.is_open(page), "F7 close failed")
H.pad_down["DPAD_LEFT"] = false
H.key_down["LEFT"] = true
H.advance(0.25, 0.05, "playlist")
H.key_just["F7"] = true
H.step_one(0.05, "playlist")
assert(H.UI.is_open(page), "F7 open with keyboard LEFT wheel failed")
return "ok"
""", 30, True)

LUA_SCENARIOS["playlist_settings_english"] = (r"""
H.load_script("netease_playlist", LP_PLAYLIST)
local bridge = require("netease_radio_bridge")
assert(bridge.hint_mode == 1)
local page = H.pages[1]
H.station = 0xF60CF1EA
H.pad_down["DPAD_LEFT"] = true
H.advance(0.3, 0.05, "playlist")
H.key_just["F7"] = true
H.step_one(0.05, "playlist")
assert(H.UI.is_open(page))
page.tab = #page.tabs
H.step_one(0.05, "playlist")
assert(page.title == "Settings")
local row = page.tabs[page.tab].list.rows[1]
assert(row.kind == "choice" and #row.options == 3)
assert(type(row.options[1]) == "string" and type(row.options[2]) == "string" and type(row.options[3]) == "string")
H.call_as("netease_playlist", row.on_change, row.options[2], 2)
assert(bridge.hint_mode == 2 and row.index == 2 and H.storages.netease_playlist.hint_mode == 2)
assert(page.extra_hints[1][1] == "left")
return "ok"
""", 20, False)

LUA_SCENARIOS["playlist_queue_rate_limit_and_manual_seq"] = (r"""
H.load_script("netease_playlist", LP_PLAYLIST)
local bridge = require("netease_radio_bridge")
local page = H.pages[1]
H.station = 0xF60CF1EA
H.pad_down["DPAD_LEFT"] = true

-- 1) 菜单关闭时也消费 bridge 队列，且相邻两次间隔 ≥0.9s
bridge.push_play_request("auto_A.mp3")
bridge.push_play_request("auto_B.mp3")
H.step_one(0.05, "playlist")
local t0 = H.now
assert(H.storages.netease_playlist.play_request == "auto_A.mp3", "first queue item not written immediately on first tick")
assert(#bridge.play_queue == 1, "second item should still be waiting in queue")

H.advance(0.7, 0.05, "playlist") -- now = t0 + 0.7 (< 0.9s)：不能提前弹第 2 条
assert(H.storages.netease_playlist.play_request == "auto_A.mp3", "queue popped faster than 0.9s rate limit")
assert(#bridge.play_queue == 1)

H.advance(0.3, 0.05, "playlist") -- now ≈ t0 + 1.0 (>= 0.9s，且 < t0 + 1.5s 第 1 条定时清空前)：弹出第 2 条
local t_pop2 = H.now
assert(H.storages.netease_playlist.play_request == "auto_B.mp3",
    "second queue item not written by ~1.0s: " .. tostring(H.storages.netease_playlist.play_request))
assert(#bridge.play_queue == 0)

-- 推进到距 t0 已过去 1.6s（第 1 条的 1.5s 旧定时器已经触发），但距第 2 次写入才 0.6s：
-- 若 play_req_seq 没做，旧 timer 会把 auto_B 误清成 ""！
while H.now < t0 + 1.6 do
    H.step_one(0.05, "playlist")
end
assert(H.storages.netease_playlist.play_request == "auto_B.mp3",
    "old 1.5s timer wrongly cleared newer play_request (play_req_seq broken)")

-- 推进到第 2 次写入后满 1.5s：定时器正确把 play_request 清空为 ""
while H.now < t_pop2 + 1.6 do
    H.step_one(0.05, "playlist")
end
assert(H.storages.netease_playlist.play_request == "", "play_request not cleared 1.5s after latest write")

-- 2) 手动点歌：清掉排队中的自动点播、记 last_manual_play_at、写目标文件、关菜单；旧 timer 也不误清
bridge.push_play_request("queued_old_should_drop.mp3")
bridge.last_manual_play_at = -100
H.pad_just["START"] = true
H.step_one(0.05, "playlist")
assert(H.UI.is_open(page), "menu failed to open for manual click test")
page.tab = 1
H.step_one(0.05, "playlist")
local rows = page.tabs[1].list.rows
assert(#rows >= 4)
H.call_as("netease_playlist", rows[4].cb) -- 点第 4 首歌（f 非空）
local manual_target = H.POOL[4].f
assert(H.storages.netease_playlist.play_request == manual_target, "manual click play_request mismatch")
assert(#bridge.play_queue == 0, "manual play did not clear pending bridge play_queue")
assert(math.abs(bridge.last_manual_play_at - H.now) < 1e-6, "last_manual_play_at not set to now")
assert(not H.UI.is_open(page), "menu should close after clicking a song")

-- 点第 5 首紧跟在第 4 首之后（间隔 0.3s < 1.5s）→ 验证手动连续点播第 1 个 timer 也不误清第 2 首
H.pad_just["START"] = true
H.step_one(0.05, "playlist")
H.advance(0.3, 0.05, "playlist")
page.tab = 1
H.step_one(0.05, "playlist")
H.call_as("netease_playlist", page.tabs[1].list.rows[5].cb)
local t_click5 = H.now
assert(H.storages.netease_playlist.play_request == H.POOL[5].f)
while H.now < t_click5 + 1.3 do H.step_one(0.05, "playlist") end -- 已越过第 4 首次点击后 1.5s，但距第 5 首点击仅 1.3s
assert(H.storages.netease_playlist.play_request == H.POOL[5].f, "rapid consecutive manual clicks wrongly cleared by first timer")

-- 3) f == "" 的记录：play_song 拒绝（play refused: no filename），不覆盖当前 play_request、不刷新冷却
H.pad_just["START"] = true
H.step_one(0.05, "playlist")
page.tab = 1
H.step_one(0.05, "playlist")
local before_fn = H.storages.netease_playlist.play_request
local before_cd = bridge.last_manual_play_at
H.logs = {}
H.call_as("netease_playlist", page.tabs[1].list.rows[3].cb) -- POOL[3] 是 with_missing_fn=True 的 f="" 歌曲
assert(H.storages.netease_lyrics.play_request == nil)
assert(H.storages.netease_playlist.play_request == before_fn, "f=='' row overwrote play_request")
assert(bridge.last_manual_play_at == before_cd, "f=='' row should not set manual cooldown")
assert(H.logs_contain("play refused: no filename"), "expected 'play refused: no filename' log for empty filename")

assert(not H.logs_contain("play_request error"), "unexpected play_request error in logs")
return "ok"
""", 30, True)

def _build_lua_preload(pool, cjk):
    next_map = {}
    now_map = {}
    for i, s in enumerate(pool, 1):
        if s.get("f"):
            next_map[s["f"]] = ["next_test_%d.png" % i, 600]
            now_map[s["f"]] = ["now_test_%d.png" % i, 600]
    hash_s = {i: py_joaat("%dS" % (9900000 + i)) for i in range(1, 1001)}
    hash_a = {i: py_joaat("%dA" % (9900000 + i)) for i in range(1, 1001)}
    scripts_dir = os.path.join(REPO_ROOT, "mod", "scripts").replace("\\", "/")
    lib_dir = (scripts_dir + "/lib").replace("\\", "/")
    cjk_lua = (
        'package.preload["netease_cjk_font"] = function() return { glyphs = { "一" } } end'
        if cjk else
        'package.preload["netease_cjk_font"] = function() return nil end'
    )
    setup = (
        "LP_BRIDGE = " + lua_val(lib_dir) + "\n"
        "LP_PLAYLIST = " + lua_val(scripts_dir + "/netease_playlist.luau") + "\n"
        "LP_LYRICS = " + lua_val(scripts_dir + "/netease_lyrics.luau") + "\n"
        "package.path = LP_BRIDGE .. '/?.luau;' .. package.path\n"
        "H.POOL = " + lua_val(pool) + "\n"
        "H.HASH_S = " + lua_val(hash_s) + "\n"
        "H.HASH_A = " + lua_val(hash_a) + "\n"
        "package.preload['netease_playlist'] = function() return { songs = H.POOL, count = #H.POOL } end\n"
        "local _nxt = " + lua_val(next_map) + "\n"
        "local _now = " + lua_val(now_map) + "\n"
        "package.preload['netease_next_png'] = function() return _nxt end\n"
        "package.preload['netease_now_png'] = function() return _now end\n"
        "package.preload['netease_lyrics_index'] = function() return { index = {} } end\n"
        "package.preload['netease_lyrics_settings'] = function()\n"
        "    return { show = true, font = 1.0, right = 0.035, bottom = 0.78, offset = 0.0,\n"
        "        reset_offset = function() end, load = function() end, register = function() end }\n"
        "end\n"
        + cjk_lua + "\n"
    )
    return setup


def _try_import_lupa():
    extra = os.environ.get("NR_LUPA_PATH")
    if extra:
        for cand in extra.split(os.pathsep):
            if cand and os.path.isdir(cand) and cand not in sys.path:
                sys.path.insert(0, cand)
    try:
        import lupa
        return lupa
    except Exception:
        return None


def run_lua_tests():
    lupa = _try_import_lupa()
    if lupa is None:
        print("  [SKIP] Lua VM behavior tests (lupa unavailable; set NR_LUPA_PATH to enable)")
        return False
    t0 = time.time()
    names = [
        "bridge_pure_functions",
        "hint_modes_draw_gate",
        "lyrics_storage_and_recent_avoidance",
        "resume_random_switch_lifecycle",
        "boot_random_yield_manual",
        "playlist_menu_settings_three_modes",
        "playlist_settings_english",
        "playlist_queue_rate_limit_and_manual_seq",
    ]
    for name in names:
        spec = LUA_SCENARIOS[name]
        body, pool_n = spec[0], spec[1]
        with_missing = spec[2] if len(spec) > 2 else (name == "playlist_queue_rate_limit_and_manual_seq")
        cjk = True if len(spec) < 3 else spec[2]
        if name == "playlist_queue_rate_limit_and_manual_seq":
            with_missing, cjk = True, True
        if name == "playlist_settings_english":
            cjk = False
        pool = make_pool(max(pool_n, 4), with_missing_fn=with_missing)
        lua = lupa.LuaRuntime(unpack_returned_tuples=True)
        try:
            lua.execute(LUA_HARNESS_LUA)
            lua.execute(_build_lua_preload(pool, cjk))
            ret = lua.execute(body)
            assert ret == "ok", "scenario returned %r" % (ret,)
            stray = lua.eval("(H.storages.__harness ~= nil) and next(H.storages.__harness) ~= nil")
            assert not stray, "script wrote vise.storage under wrong script context (__harness)"
        except Exception as exc:
            raise AssertionError("Lua scenario '%s' FAILED:\n%s" % (name, exc)) from exc
        print("  [ok] Lua: %s" % name)
    print("LUA VM TESTS PASSED: %d scenarios (%.2fs)" % (len(names), time.time() - t0))
    return True



def main_mc():
    orig, built = build_patched_image()
    test_asi_build_and_patch15_layout(orig, built)
    test_cave_a_alloc_throttle_and_failures(built)
    test_cave_a_utf8_dedup_clear_and_replay(built)
    test_cave_b_tail_loop_flag_and_empty_files(built)
    test_cave_b_next_request_and_overlap_safety(built)
    test_static_radio_ini_and_bridge_invariants()
    print("MACHINE-CODE + STATIC TESTS PASSED!")


def main():
    t0 = time.time()
    main_mc()
    ran_lua = run_lua_tests()
    suffix = "with Lua VM tests" if ran_lua else "(machine-code part; Lua VM skipped: lupa missing)"
    print("ALL RADIO RANDOM / ASI / HINT MODE TESTS PASSED %s in %.2fs" % (suffix, time.time() - t0))


if __name__ == "__main__":
    main()
