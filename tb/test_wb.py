"""wb_npu: the NPU driven only over Wishbone, like Caravel's CPU would.

1. registers:        ID, readback of config registers, bias packing.
2. full_model_bus:   the whole 784-128-10 MNIST network through the bus,
                     bit-exact vs Python; reports bus accesses per image.
3. bitflip_irq:      a weight stored as 11 raises STATUS.err and irq; CTRL clears it.
4. wmem_readback:    weight SRAM written and read back over the bus (byte masks too).
5. full_model_wmem:  same network, weights staged in the SRAM buffer; bit-exact,
                     and fewer bus accesses than (2).
6. sram_bitflip:     a flip inside the SRAM is caught when the tile streams in.
7. ppcfg_tmr_flip:   a flip in one PP_CFG copy is outvoted, repaired, and reported.
8. bias_parity:      a flip in a BIAS register is caught by parity until BIAS is rewritten;
                     a flip in the one-hot write enable is caught too.
9. wmem_parity:      a 00 -> 01 flip in the SRAM (which the 11 code can't see) is caught by
                     byte parity on the tile stream and on a bus read; byte-masked writes
                     keep parity right.
10. errcnt:          ERRCNT counts each kind of upset once per event, CTRL[1] clears it.
11. adr_parity:      a flipped captured address bit is reported in STATUS[10].
12. dat_parity:      a flipped captured write-data bit is reported in STATUS[10].
13. avec_parity:     a flip in a stored A_VEC word is caught on PUSH, STATUS[11].
14. result_check:    postproc's two copies disagree, the captured row fails parity, or a
                     stored Q/WIDE word fails parity on read: STATUS[12]; READ again fixes it.
15. cloud_model:     the Sentinel-2 cloud-mask MLP (quant/cloud_experiment.py), every layer
                     bit-exact over the bus with weights from the SRAM buffer.
"""
import json
import random
from pathlib import Path

import cocotb
import cocotb.utils
from cocotb.clock import Clock
from cocotb.triggers import FallingEdge, RisingEdge

from npu_driver import (A_VEC, ARR_ERR, RES_ERR, READ, PUSH, BUS_ERR, ERRCNT, BIAS, BIAS_ERR, CFG_ERR, CTRL, ERR, ID, W_ERR, WMEM, WMEM_ERR, Npu, PP_CFG,
                        STATUS, W_DATA)

VECTORS = Path(__file__).parent / "vectors"


async def reset(dut):
    cocotb.start_soon(Clock(dut.wb_clk_i, 10, unit="ns").start())
    for s in (dut.wbs_stb_i, dut.wbs_cyc_i, dut.wbs_we_i, dut.wbs_sel_i,
              dut.wbs_dat_i, dut.wbs_adr_i):
        s.value = 0
    dut.wb_rst_i.value = 1
    await RisingEdge(dut.wb_clk_i)
    await FallingEdge(dut.wb_clk_i)
    dut.wb_rst_i.value = 0
    return Npu(dut)


@cocotb.test()
async def registers(dut):
    npu = await reset(dut)
    assert await npu.read(ID) == 0x4E505531
    await npu.write(W_DATA, 0xDEADBEEF)
    assert await npu.read(W_DATA) == 0xDEADBEEF
    await npu.write(PP_CFG, 0x0115ABCD)
    assert await npu.read(PP_CFG) == 0x0115ABCD
    b = -(1 << 40) + 12345                       # negative 48-bit bias, lane 7
    await npu.write(BIAS + 8 * 7, b & 0xFFFFFFFF)
    await npu.write(BIAS + 8 * 7 + 4, (b >> 32) & 0xFFFF)
    assert await npu.read(BIAS + 8 * 7) == b & 0xFFFFFFFF
    assert await npu.read(BIAS + 8 * 7 + 4) == (b >> 32) & 0xFFFF
    assert await npu.read(STATUS) == 0


async def run_model(dut, wmem):
    npu = await reset(dut)
    d = json.loads((VECTORS / "e2e_ternary.json").read_text())
    n_img = 16
    x = d["xq"][:n_img]
    t0 = cocotb.utils.get_sim_time("ns")
    h = await npu.dense(x, d["w1"], d["m1"], d["sh1"], d["b1"], relu=True, wmem=wmem)
    assert h == d["hq"][:n_img], "hidden layer mismatch over the bus"
    logits = await npu.dense(h, d["w2"], d["m2"], d["sh2"], d["b2"], relu=False, wide=True,
                             wmem=wmem)
    assert logits == d["logits"][:n_img], "logits mismatch over the bus"
    cycles = int((cocotb.utils.get_sim_time("ns") - t0) / 10)
    preds = [max(range(10), key=lambda c: r[c]) for r in logits]
    correct = sum(p == y for p, y in zip(preds, d["label"][:n_img]))
    assert await npu.read(STATUS) & ERR == 0
    dut._log.info(f"full model over Wishbone ({'SRAM weight buffer' if wmem else 'direct weights'}): "
                  f"{n_img} images bit-exact, {correct}/{n_img} correct, "
                  f"{npu.n_access:,} bus accesses ({npu.n_access // n_img:,}/image), "
                  f"{cycles:,} cycles ({cycles // n_img:,}/image)")


@cocotb.test()
async def full_model_bus(dut):
    await run_model(dut, wmem=False)


@cocotb.test()
async def full_model_wmem(dut):
    await run_model(dut, wmem=True)


@cocotb.test()
async def wmem_readback(dut):
    npu = await reset(dut)
    rng = random.Random(9)
    vals = {a: rng.getrandbits(32) for a in rng.sample(range(256), 40)}
    for a, v in vals.items():
        await npu.write(WMEM + 4 * a, v)
    for a, v in vals.items():
        assert await npu.read(WMEM + 4 * a) == v, f"WMEM[{a}]"
    a = next(iter(vals))                         # byte-masked write: only byte 2 changes
    dut.wbs_sel_i.value = 0
    await npu._cycle_sel(WMEM + 4 * a, 0xAA55AA55, sel=0b0100)
    exp = (vals[a] & ~0x00FF0000) | 0x00550000
    assert await npu.read(WMEM + 4 * a) == exp
    assert await npu.read(ID) == 0x4E505531      # registers unaffected


@cocotb.test()
async def sram_bitflip(dut):
    npu = await reset(dut)
    rng = random.Random(6)
    w = [[rng.choice([0, 1, 2]) for _ in range(16)] for _ in range(16)]
    await npu.store_tile(5, w)
    await npu.load_tile(5)
    await npu.wait_idle()
    assert await npu.read(STATUS) & ERR == 0, "clean tile flagged"
    addr = WMEM + 4 * (16 * 5 + 9)               # radiation flips one stored bit: 01 -> 11
    word = await npu.read(addr)
    lane = next(n for n in range(16) if (word >> (2 * n)) & 3 == 1)
    await npu.write(addr, word | (0b10 << (2 * lane)))
    await npu.load_tile(5)
    await npu.wait_idle()
    assert await npu.read(STATUS) & ERR, "flip in SRAM not caught on load"
    assert dut.irq.value == 1


@cocotb.test()
async def bitflip_irq(dut):
    npu = await reset(dut)
    rng = random.Random(5)
    w = [[rng.choice([0, 1, 2]) for _ in range(16)] for _ in range(16)]
    w[3][11] = 0b11                              # radiation-flipped weight
    await npu.load_weights(w)
    await FallingEdge(dut.wb_clk_i)
    assert await npu.read(STATUS) & ERR, "bit flip not reported in STATUS"
    assert dut.irq.value == 1, "irq not raised"
    w[3][11] = 0
    await npu.load_weights(w)                    # repair from a good copy
    await npu.write(CTRL, 1)
    assert await npu.read(STATUS) & ERR == 0 and dut.irq.value == 0


@cocotb.test()
async def ppcfg_tmr_flip(dut):
    npu = await reset(dut)
    cfg = 0x0115ABCD
    await npu.write(PP_CFG, cfg)
    await FallingEdge(dut.wb_clk_i)
    dut.u_ppcfg.ub.r.value = cfg ^ (1 << 17)       # radiation flips one bit of one copy
    await FallingEdge(dut.wb_clk_i)
    assert await npu.read(PP_CFG) == cfg, "majority vote should hide a single flip"
    assert int(dut.u_ppcfg.ub.r.value) == cfg, "flipped copy should be repaired from the vote"
    st = await npu.read(STATUS)
    assert st & ERR and st & CFG_ERR and not st & (W_ERR | BIAS_ERR), f"STATUS = {st:#x}"
    assert dut.irq.value == 1
    await npu.write(CTRL, 1)
    assert await npu.read(STATUS) & (ERR | CFG_ERR) == 0, "CTRL should clear a repaired flip"


@cocotb.test()
async def bias_parity(dut):
    npu = await reset(dut)
    b = -(1 << 40) + 12345
    for lane in range(16):
        await npu.write(BIAS + 8 * lane, (b + lane) & 0xFFFFFFFF)
        await npu.write(BIAS + 8 * lane + 4, ((b + lane) >> 32) & 0xFFFF)
    assert await npu.read(STATUS) & ERR == 0, "clean BIAS flagged"
    await FallingEdge(dut.wb_clk_i)
    bit = 48 * 9 + 37                            # lane 9, high half
    dut.bias.value = int(dut.bias.value) ^ (1 << bit)
    st = await npu.read(STATUS)
    assert st & ERR and st & BIAS_ERR and not st & (W_ERR | CFG_ERR), f"STATUS = {st:#x}"
    await npu.write(CTRL, 1)
    assert await npu.read(STATUS) & BIAS_ERR, "parity error must stay until BIAS is rewritten"
    await npu.write(BIAS + 8 * 9 + 4, ((b + 9) >> 32) & 0xFFFF)   # firmware reloads the word
    await npu.write(CTRL, 1)
    assert await npu.read(STATUS) & (ERR | BIAS_ERR) == 0
    # a flip in the one-hot write enable during its one live cycle: an extra enable
    # (would write a second half-word) or the lost one (would drop the write)
    for bit in (5, 18):                          # 18 = lane 9 low, the slot being written
        async def strike(bit=bit):
            while dut.bias_pend.value != 1:
                await FallingEdge(dut.wb_clk_i)
            dut.bias_en.value = int(dut.bias_en.value) ^ (1 << bit)
        cocotb.start_soon(strike())
        await npu.write(BIAS + 8 * 9, (b + 9) & 0xFFFFFFFF)
        st = await npu.read(STATUS)
        assert st & ERR and st & BIAS_ERR, f"bias_en bit {bit}: STATUS = {st:#x}"
        for lane in range(16):                   # firmware reloads BIAS
            await npu.write(BIAS + 8 * lane, (b + lane) & 0xFFFFFFFF)
            await npu.write(BIAS + 8 * lane + 4, ((b + lane) >> 32) & 0xFFFF)
        await npu.write(CTRL, 1)
        assert await npu.read(STATUS) & (ERR | BIAS_ERR) == 0


@cocotb.test()
async def wmem_parity(dut):
    npu = await reset(dut)
    rng = random.Random(9)
    w = [[rng.choice([0, 1, 2]) for _ in range(16)] for _ in range(16)]
    w[4][6] = 0                                  # this weight gets hit below
    await npu.store_tile(2, w)
    await npu._cycle_sel(WMEM + 4 * (16 * 2 + 7), 0xA5A5A5A5, 0b0100)   # byte-masked write
    w[7] = [(((await npu.read(WMEM + 4 * (16 * 2 + 7))) >> (2 * n)) & 3) for n in range(16)]
    await npu.load_tile(2)
    await npu.wait_idle()
    assert await npu.read(STATUS) & ERR == 0, "clean tile (with a masked write) flagged"
    row = 16 * 2 + 4
    mem = dut.u_wmem.mem[row]
    mem.value = int(mem.value) | (0b01 << (2 * 6))   # radiation: weight 0 -> +1, a valid code
    await npu.load_tile(2)
    await npu.wait_idle()
    st = await npu.read(STATUS)
    assert st & WMEM_ERR and st & ERR and not st & W_ERR, f"tile-stream parity: STATUS = {st:#x}"
    await npu.write(CTRL, 1)
    assert await npu.read(STATUS) & ERR == 0
    await npu.read(WMEM + 4 * row)               # the bus read path checks too
    assert await npu.read(STATUS) & WMEM_ERR, "bus-read parity miss"
    await npu.store_tile(2, w)                   # firmware re-sends the tile
    await npu.write(CTRL, 1)
    await npu.load_tile(2)
    await npu.wait_idle()
    assert await npu.read(STATUS) & ERR == 0, "re-sent tile still flagged"


@cocotb.test()
async def errcnt(dut):
    npu = await reset(dut)
    assert await npu.read(ERRCNT) == 0
    cfg = 0x0115ABCD
    await npu.write(PP_CFG, cfg)
    for i in range(3):                           # three separate PP_CFG upsets
        await FallingEdge(dut.wb_clk_i)
        dut.u_ppcfg.ua.r.value = cfg ^ (1 << i)
        await FallingEdge(dut.wb_clk_i)
        await FallingEdge(dut.wb_clk_i)
    rng = random.Random(8)
    w = [[rng.choice([0, 1, 2]) for _ in range(16)] for _ in range(16)]
    w[1][1] = 0b11
    await npu.load_weights(w)                    # one weight upset
    await FallingEdge(dut.wb_clk_i)
    c = await npu.read(ERRCNT)
    assert c & 0xFF == 1 and (c >> 8) & 0xFF == 3 and c >> 16 == 0, f"ERRCNT = {c:#010x}"
    await npu.write(CTRL, 0b10)                  # clear counters only
    assert await npu.read(ERRCNT) == 0
    assert await npu.read(STATUS) & ERR, "CTRL[1] must not clear the error flags"


@cocotb.test()
async def adr_parity(dut):
    npu = await reset(dut)
    await npu.write(PP_CFG, 0x1234)
    assert await npu.read(STATUS) & ERR == 0

    async def strike():                          # flip adr_q right after capture
        while dut.act.value != 1:                # mid-cycle 2: captured, not yet run
            await FallingEdge(dut.wb_clk_i)
        dut.adr_q.value = int(dut.adr_q.value) ^ (1 << 3)
    cocotb.start_soon(strike())
    await npu.write(PP_CFG, 0x5678)              # lands on the wrong register
    st = await npu.read(STATUS)
    assert st & BUS_ERR and st & ERR, f"STATUS = {st:#x}"
    await npu.write(CTRL, 1)
    assert await npu.read(STATUS) & ERR == 0


@cocotb.test()
async def dat_parity(dut):
    npu = await reset(dut)
    async def strike():                          # flip dat_q right after capture
        while dut.act.value != 1:
            await FallingEdge(dut.wb_clk_i)
        dut.dat_q.value = int(dut.dat_q.value) ^ (1 << 20)
    cocotb.start_soon(strike())
    await npu.write(PP_CFG, 0x5678)
    st = await npu.read(STATUS)
    assert st & BUS_ERR and st & ERR, f"STATUS = {st:#x}"
    await npu.write(CTRL, 1)
    await npu.write(PP_CFG, 0x5678)              # clean write: no flag
    assert await npu.read(STATUS) & ERR == 0


@cocotb.test()
async def avec_parity(dut):
    npu = await reset(dut)
    for i in range(4):
        await npu.write(A_VEC + 4 * i, 0x01020304 * (i + 1))
    await npu.write(PUSH, 0x10)
    await npu.wait_idle()
    assert await npu.read(STATUS) & ERR == 0, "clean PUSH raised an error"
    dut.a_vec.value = int(dut.a_vec.value) ^ (1 << 77)   # word 2 flips while it waits
    await npu.write(PUSH, 0x10)
    await npu.wait_idle()
    st = await npu.read(STATUS)
    assert st & ARR_ERR and st & ERR, f"STATUS = {st:#x}"


@cocotb.test()
async def result_check(dut):
    npu = await reset(dut)
    rng = random.Random(14)
    N = 16
    w = [[rng.choice([0, 1, 2]) for _ in range(N)] for _ in range(N)]
    a = [rng.randint(-100, 100) for _ in range(N)]
    await npu.configure(3, 2, False, [1000 * n - 7000 for n in range(N)])
    await npu.load_weights(w)
    await npu.push(a, 0, True)
    await npu.wait_idle()
    want = await npu.read_row(0, wide=True)
    want_q = await npu.read_row(0)
    assert await npu.read(STATUS) & ERR == 0, "clean READ raised an error"
    pp = dut.u_core.u_pp

    async def strike_when(sig, path, bit):
        while True:
            await FallingEdge(dut.wb_clk_i)
            if int(sig.value):
                break
        h = pp
        for part in path:
            h = getattr(h, part) if isinstance(part, str) else h[part]
        h.value = int(h.value) ^ (1 << bit)

    async def check(name, strike, wide=True):
        if strike:
            cocotb.start_soon(strike)
        got = await npu.read_row(0, wide=wide)
        st = await npu.read(STATUS)
        assert st & RES_ERR and st & ERR, f"{name}: STATUS = {st:#x}"
        await npu.write(CTRL, 1)
        assert await npu.read_row(0, wide=wide) == (want if wide else want_q), f"{name}: READ again is wrong"
        assert await npu.read(STATUS) & ERR == 0, f"{name}: error stuck after READ again"
        return got

    # copy b only: the outputs stay right, the compare catches it
    await check("copy b y2", strike_when(pp.v2, ["g_lane", 0, "u_b", "y2"], 5))
    # a valid bit in one control copy: that lane would be skipped (stale result)
    await check("control v1", strike_when(pp.u_ctl_a.v1, ["u_ctl_a", "v1"], 0))
    # the captured row feeds both copies: only its parity can see this
    got = await check("acc_q", strike_when(pp.run, ["acc_q"], 32 * 15 + 3))
    assert got != want, "the acc_q flip should have changed lane 15"
    # stored results: caught on the way out
    for name, path, bit, wide in [("wide_res", "wide_res", 32 * 6 + 9, True),
                                  ("q_res", "q_res", 8 * 9 + 1, False)]:
        await npu.write(READ, 0)
        while not await npu.read(STATUS) & 8:
            pass
        h = getattr(dut, path)
        h.value = int(h.value) ^ (1 << bit)
        st = 0
        if wide:
            got = [await npu.read(0x080 + 4 * n) for n in range(N)]
        else:
            got = [await npu.read(0x040 + 4 * i) for i in range(4)]
        st = await npu.read(STATUS)
        assert st & RES_ERR, f"{name}: STATUS = {st:#x}"
        await npu.write(CTRL, 1)
        assert await npu.read_row(0, wide=wide) == (want if wide else want_q), f"{name}: READ again is wrong"


@cocotb.test()
async def cloud_model(dut):
    path = VECTORS / "cloud_mlp.json"
    if not path.exists():
        dut._log.info("no tb/vectors/cloud_mlp.json (run quant/cloud_experiment.py): skipped")
        return
    npu = await reset(dut)
    d = json.loads(path.read_text())
    n_px = 16
    a = d["x"][:n_px]
    t0 = cocotb.utils.get_sim_time("ns")
    for i, ly in enumerate(d["layers"]):
        last = i == len(d["layers"]) - 1
        a = await npu.dense(a, ly["w"], ly["m"], ly["sh"], ly["b"], relu=ly["relu"],
                            wide=last, wmem=True)
        assert a == d["outs"][i][:n_px], f"layer {i} mismatch over the bus"
    cycles = int((cocotb.utils.get_sim_time("ns") - t0) / 10)
    preds = [max(range(len(r)), key=lambda c: r[c]) for r in a]
    assert preds == d["pred"][:n_px]
    assert await npu.read(STATUS) & ERR == 0
    correct = sum(p == y for p, y in zip(preds, d["label"][:n_px]))
    dut._log.info(f"cloud MLP over Wishbone: {n_px} pixels bit-exact, {correct}/{n_px} match the "
                  f"label, {cycles:,} cycles ({cycles // n_px:,}/pixel at 40 MHz = "
                  f"{cycles / n_px / 40:.1f} us/pixel)")
