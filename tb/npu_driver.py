"""Reference "firmware" for wb_npu: drives the NPU only through Wishbone
register reads/writes, exactly what the Caravel RISC-V core would do.
Port this to C for the real chip; the register map is in rtl/wb_npu.sv.
"""
from cocotb.triggers import FallingEdge

N = 16
ID, STATUS, CTRL, W_DATA, W_LOAD = 0x000, 0x004, 0x008, 0x00C, 0x010
A_VEC, PUSH, PP_CFG, READ, W_TILE = 0x014, 0x024, 0x028, 0x02C, 0x030
ERRCNT = 0x034
WRCNT = 0x038   # executed writes mod 2^16
Q, WIDE, BIAS, WMEM = 0x040, 0x080, 0x100, 0x400
WMEM_TILES = 16                       # 1 KB SRAM = 256 rows = 16 tiles
BUSY, ERR, OVF, READY = 1, 2, 4, 8
W_ERR, CFG_ERR, BIAS_ERR, WMEM_ERR, TAG_ERR, ACC_ERR, BUS_ERR, ARR_ERR, RES_ERR = 16, 32, 64, 128, 256, 512, 1024, 2048, 4096   # which kind of bit flip (all also set ERR)
ARMED = 8192   # STATUS[13]: set by CTRL[2], cleared by any reset


POLL_MAX = 100_000                     # same limit as firmware/npu.h NPU_POLL_MAX


class NpuTimeout(Exception):
    """The NPU stopped answering a status poll (firmware would reset and retry)."""


def _s(v, bits):
    v &= (1 << bits) - 1
    return v - (1 << bits) if v >> (bits - 1) else v


class Npu:
    def __init__(self, dut, base=0):
        self.dut = dut
        self.base = base                  # 0x3000_0000 when driven through user_project_wrapper
        self.n_access = 0
        self.n_writes = 0                 # compared with WRCNT (firmware does the same)
        self.poll_max = POLL_MAX

    # ---------------------------------------------------------- bus primitives
    async def _cycle(self, addr, we, data=0):
        d = self.dut
        d.wbs_adr_i.value = self.base + addr
        d.wbs_we_i.value = int(we)
        d.wbs_dat_i.value = data & 0xFFFFFFFF
        d.wbs_sel_i.value = 0xF
        self.n_writes += bool(we)
        d.wbs_stb_i.value = 1
        d.wbs_cyc_i.value = 1
        while True:
            await FallingEdge(d.wb_clk_i)
            if d.wbs_ack_o.value == 1:
                break
        out = int(d.wbs_dat_o.value)
        d.wbs_stb_i.value = 0
        d.wbs_cyc_i.value = 0
        d.wbs_we_i.value = 0
        await FallingEdge(d.wb_clk_i)          # bus idle cycle between transfers
        self.n_access += 1
        return out

    async def _cycle_sel(self, addr, data, sel):
        """Write with a byte mask (wbs_sel_i)."""
        d = self.dut
        d.wbs_adr_i.value, d.wbs_we_i.value, d.wbs_dat_i.value = self.base + addr, 1, data
        d.wbs_sel_i.value, d.wbs_stb_i.value, d.wbs_cyc_i.value = sel, 1, 1
        self.n_writes += 1
        while True:
            await FallingEdge(d.wb_clk_i)
            if d.wbs_ack_o.value == 1:
                break
        d.wbs_stb_i.value = d.wbs_cyc_i.value = d.wbs_we_i.value = 0
        await FallingEdge(d.wb_clk_i)
        self.n_access += 1

    async def write(self, addr, data):
        await self._cycle(addr, True, data)

    async def read(self, addr):
        return await self._cycle(addr, False)

    # ---------------------------------------------------------- NPU operations
    @staticmethod
    def pack_row(codes):
        word = 0
        for n, c in enumerate(codes):
            word |= (c & 3) << (2 * n)
        return word

    async def load_weights(self, w_codes):
        """w_codes[k][n] = 2-bit code for W[k][n]."""
        for k in range(N):
            await self.write(W_DATA, self.pack_row(w_codes[k]))
            await self.write(W_LOAD, k)

    async def store_tile(self, slot, w_codes):
        """Write a tile into weight-buffer slot 0..15 (16 bus writes)."""
        for k in range(N):
            await self.write(WMEM + 4 * (N * slot + k), self.pack_row(w_codes[k]))

    async def load_tile(self, slot):
        """Stream slot into the array: 1 bus write, 16 cycles. The bus itself
        waits until in-flight results are out, so no STATUS polling."""
        await self.write(W_TILE, slot)

    async def push(self, a, row, first):
        for i in range(4):
            word = 0
            for j in range(4):
                word |= (a[4 * i + j] & 0xFF) << (8 * j)
            await self.write(A_VEC + 4 * i, word)
        await self.write(PUSH, (row & 0xF) | (int(first) << 4))

    async def wait_idle(self):
        for _ in range(self.poll_max):
            if not await self.read(STATUS) & BUSY:
                return
        raise NpuTimeout("busy never cleared")

    async def configure(self, m, sh, relu, bias):
        await self.write(PP_CFG, (m & 0xFFFF) | (sh << 16) | (int(relu) << 24))
        for n in range(N):
            b = bias[n] & ((1 << 48) - 1)
            await self.write(BIAS + 8 * n, b & 0xFFFFFFFF)
            await self.write(BIAS + 8 * n + 4, b >> 32)

    async def read_row(self, row, wide=False):
        await self.write(READ, row)
        for _ in range(self.poll_max):
            if await self.read(STATUS) & READY:
                break
        else:
            raise NpuTimeout("result never ready")
        if wide:
            return [_s(await self.read(WIDE + 4 * n), 32) for n in range(N)]
        out = []
        for i in range(4):
            w = await self.read(Q + 4 * i)
            out += [_s(w >> (8 * j), 8) for j in range(4)]
        return out

    async def dense(self, x_rows, w_codes, m, sh, bias, relu, wide=False, wmem=False):
        """One full layer for up to 16 input vectors.
        wmem=False: weights row by row through W_DATA/W_LOAD, poll busy per tile.
        wmem=True:  weights staged in the SRAM buffer 16 tiles at a time."""
        n_vec, n_in, n_out = len(x_rows), len(x_rows[0]), len(w_codes)
        out = [[] for _ in range(n_vec)]
        for n0 in range(0, n_out, N):
            tiles = [[[w_codes[n0 + n][k0 + k] if n0 + n < n_out else 0 for n in range(N)]
                      for k in range(N)] for k0 in range(0, n_in, N)]
            for c0 in range(0, len(tiles), WMEM_TILES if wmem else 1):
                chunk = tiles[c0:c0 + (WMEM_TILES if wmem else 1)]
                if wmem:
                    for slot, tile in enumerate(chunk):
                        await self.store_tile(slot, tile)
                for slot, tile in enumerate(chunk):
                    t = c0 + slot
                    k0 = N * t
                    if wmem:
                        await self.load_tile(slot)
                    else:
                        await self.load_weights(tile)
                    for i, x in enumerate(x_rows):
                        await self.push(x[k0:k0 + N], i, first=(t == 0))
                    if not wmem:
                        await self.wait_idle()
            await self.wait_idle()
            b = [bias[n0 + n] if n0 + n < n_out else 0 for n in range(N)]
            await self.configure(m, sh, relu, b)
            keep = min(N, n_out - n0)
            for i in range(n_vec):
                out[i] += (await self.read_row(i, wide))[:keep]
        return out
