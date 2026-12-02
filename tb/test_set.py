"""Single-event transients on the reset tree (docs/radiation.md, SET).

A particle strike on a reset buffer or voter makes a short glitch on the reset net.
With asynchronous reset every flop on that net clears the moment the glitch arrives;
with synchronous reset it only matters if the glitch overlaps a rising clock edge.
Each trial runs MNIST layer 2 (as test_fault) and pulls one reset net low for
FI_SET_NS (default 1 ns) at a random time:

  rst_n                       wb_npu's voted reset (bus logic, flags, armed)
  u_core.u_array.rst_row_n    one array row's reset copy
  dom                         one reset domain's copy (rst_domain in tmr_reg.sv): WMEM
                              parity, data registers, results, tag line, accumulator,
                              checksum or postproc (skipped on RTL without domains)

Firmware arms STATUS.armed (CTRL[2]) before the layer; a reset clears it, so a run
that ends with armed=0 counts as flagged. On RTL without the bit (it never reads
back as 1) only STATUS.err counts. Buckets as in test_fault. FI_TRIALS (default 40), FI_SEED.
Writes build/set_results.json.
"""
import json
import os
import random
from pathlib import Path

import cocotb
import cocotb.utils
from cocotb.clock import Clock
from cocotb.handle import Force, Release
from cocotb.triggers import Timer, with_timeout

from npu_driver import ARMED, CTRL, ERR, STATUS, WRCNT, NpuTimeout
from test_fault import VECTORS, reset

OUT = Path(__file__).parent.parent / "build" / "set_results.json"
N = 16
PERIOD = 10


async def run_layer2(dut, d, n_img):
    npu = await reset(dut)
    npu.poll_max = 2000
    cnt0, w0 = await npu.read(WRCNT), npu.n_writes
    await npu.write(CTRL, 4)                     # arm
    has_armed = bool(await npu.read(STATUS) & ARMED)
    has_wrcnt = await npu.read(WRCNT) != cnt0    # RTL without WRCNT reads a constant
    out = await npu.dense(d["hq"][:n_img], d["w2"], d["m2"], d["sh2"], d["b2"],
                          relu=False, wide=True, wmem=True)
    st = await npu.read(STATUS)
    dup = has_wrcnt and (await npu.read(WRCNT) - cnt0 - (npu.n_writes - w0)) & 0xFFFF
    return out, bool(st & ERR) or (has_armed and not st & ARMED) or bool(dup)


@cocotb.test()
async def reset_glitch(dut):
    cocotb.start_soon(Clock(dut.wb_clk_i, PERIOD, unit="ns").start())
    trials = int(os.environ.get("FI_TRIALS", "40"))
    width = float(os.environ.get("FI_SET_NS", "1"))
    rng = random.Random(int(os.environ.get("FI_SEED", "0")))
    d = json.loads((VECTORS / "e2e_ternary.json").read_text())
    n_img = 4
    want = d["logits"][:n_img]

    t0 = cocotb.utils.get_sim_time("ns")
    clean, flagged = await run_layer2(dut, d, n_img)
    t_run = cocotb.utils.get_sim_time("ns") - t0
    assert clean == want and not flagged, "clean run must be exact and unflagged"

    rows = dut.u_core.u_array.rst_row_n
    doms = {}
    for name, parent in (("wp", dut), ("dat", dut), ("res", dut), ("tag", dut.u_core),
                         ("acc", dut.u_core), ("abft", dut.u_core), ("pp", dut.u_core)):
        try:
            doms[name] = getattr(parent, f"rst_{name}_n")
        except AttributeError:
            pass
    sites = ["rst_n", "row"] + (["dom"] if doms else [])
    buckets = {k: 0 for k in ("masked", "detected", "corrected", "SDC", "desync", "timeout", "hang")}
    by_site, log = {}, []
    for i in range(trials):
        site = rng.choice(sites)
        row = rng.randrange(N)
        dom = rng.choice(sorted(doms)) if doms else None
        net = dut.rst_n if site == "rst_n" else rows if site == "row" else doms[dom]
        # skip the reset at the start of run_layer2: strike somewhere in the computation
        when = rng.randrange(5 * PERIOD * 1000, int(t_run - PERIOD) * 1000)   # ps

        async def strike():
            await Timer(when, unit="ps")
            net.value = Force(((1 << N) - 1) & ~(1 << row) if site == "row" else 0)
            await Timer(round(width * 1000), unit="ps")
            net.value = Release()
        cocotb.start_soon(strike())
        try:
            got, flagged = await with_timeout(run_layer2(dut, d, n_img), 20 * t_run, "ns")
            right = got == want
            b = ("masked" if right and not flagged else "corrected" if right else
                 "detected" if flagged else "SDC")
        except NpuTimeout:
            b = "timeout"
        except ValueError:
            b = "desync"
        except Exception:
            b = "hang"
        buckets[b] += 1
        key = f"dom:{dom}" if site == "dom" else site
        by_site.setdefault(key, {k: 0 for k in buckets})[b] += 1
        log.append({"site": key, "row": row, "t_ns": when / 1000,
                    "phase": (when % (PERIOD * 1000)) / 1000, "result": b})

    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps({"trials": trials, "width_ns": width, "period_ns": PERIOD,
                               "buckets": buckets, "by_site": by_site, "log": log}, indent=1))
    dut._log.info(f"{trials} reset glitches of {width} ns (clock {PERIOD} ns):")
    for k, v in buckets.items():
        dut._log.info(f"  {k:9s} {v:5d}  ({100 * v / trials:5.1f}%)")
    for s, r in sorted(by_site.items()):
        dut._log.info(f"  {s:8s} " + "  ".join(f"{k}={v}" for k, v in r.items() if v))
    assert buckets["hang"] == 0, "a reset glitch hung the bus"
