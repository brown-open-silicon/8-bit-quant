"""Single-event transients on the clock tree (docs/radiation.md, *Clock-tree transients*).

A strike on a clock buffer adds a short pulse to its clock net: every flop below it
sees an extra rising edge. Each trial runs MNIST layer 2 (as test_set, armed) and
inserts one FI_SET_NS-wide (default 1 ns) pulse in the low half of a random cycle on
wb_npu's clk net: a hit on the trunk, every flop gets the extra edge.

Only the trunk can be modelled in RTL: Icarus collapses a block's clk port into the
same net, so forcing u_core.u_array.clk moves every flop (the test checks for that
and reports it), and forcing wb_clk_i crashes the simulator (the cocotb Clock drives
it). A leaf buffer (about 10 flops) needs the gate-level netlist.
FI_TRIALS (default 40), FI_SEED. Writes build/clk_results.json.
"""
import json
import os
import random
from pathlib import Path

import cocotb
import cocotb.utils
from cocotb.clock import Clock
from cocotb.handle import Force, Release
from cocotb.triggers import FallingEdge, Timer, with_timeout

import npu_driver
from npu_driver import NpuTimeout

LAST = {}                                        # the bus access in progress (for desync reports)
_cycle = npu_driver.Npu._cycle


async def _traced_cycle(self, addr, we, data=0):
    LAST["access"] = (hex(addr), "W" if we else "R")
    try:
        return await _cycle(self, addr, we, data)
    except ValueError:
        LAST["access"] += (str(self.dut.wbs_dat_o.value),)   # which bits were X
        raise
npu_driver.Npu._cycle = _traced_cycle
from test_fault import VECTORS
from test_set import run_layer2

OUT = Path(__file__).parent.parent / "build" / "clk_results.json"
PERIOD = 10
SITES = {"all": "clk"}


def handle(dut, path):
    h = dut
    for p in path.split("."):
        h = getattr(h, p)
    return h


@cocotb.test()
async def clock_glitch(dut):
    cocotb.start_soon(Clock(dut.wb_clk_i, PERIOD, unit="ns").start())
    trials = int(os.environ.get("FI_TRIALS", "40"))
    width = round(float(os.environ.get("FI_SET_NS", "1")) * 1000)        # ps
    rng = random.Random(int(os.environ.get("FI_SEED", "0")))
    d = json.loads((VECTORS / "e2e_ternary.json").read_text())
    n_img = 4
    want = d["logits"][:n_img]

    t0 = cocotb.utils.get_sim_time("ns")
    clean, flagged = await run_layer2(dut, d, n_img)
    cycles = int((cocotb.utils.get_sim_time("ns") - t0) / PERIOD)
    assert clean == want and not flagged, "clean run must be exact and unflagged"

    # wmem_x: STATUS read back X in the WMEM parity flag. The SRAM model sits on the same
    # forced clock and outputs X after the extra edge; on the chip the SRAM is clocked at
    # the wrapper and its parity would mostly flag the bad read. Not a bus desync.
    buckets = {k: 0 for k in ("masked", "detected", "corrected", "SDC", "wmem_x", "desync",
                              "timeout", "hang")}
    by_site, log, leaked = {}, [], set()
    sites = [s for s in SITES if os.environ.get("FI_SITE", s) == s]     # FI_SITE=array: only that one
    for i in range(trials):
        site = rng.choice(sites)
        when = rng.randrange(5, cycles - 1)
        # pulse inside the low half: from the falling edge + 1 ns, width < 4 ns
        off = rng.randrange(1000, PERIOD * 500 - width)

        async def strike():
            for _ in range(when):
                await FallingEdge(dut.wb_clk_i)
            await Timer(off, unit="ps")
            h = handle(dut, SITES[site])
            h.value = Force(1)
            await Timer(width // 2, unit="ps")
            if site != "all" and int(dut.clk.value) == 1:
                leaked.add(site)                 # forcing the branch moved the trunk too
            await Timer(width - width // 2, unit="ps")
            h.value = Release()
        cocotb.start_soon(strike())
        try:
            got, flagged = await with_timeout(run_layer2(dut, d, n_img), 20 * cycles * PERIOD, "ns")
            right = got == want
            b = ("masked" if right and not flagged else "corrected" if right else
                 "detected" if flagged else "SDC")
        except NpuTimeout:
            b = "timeout"
        except ValueError:
            acc = LAST.get("access", ())
            b = "wmem_x" if acc[:2] == ("0x4", "R") and acc[2][-8] == "X" else "desync"
        except Exception:
            b = "hang"
        buckets[b] += 1
        by_site.setdefault(site, {k: 0 for k in buckets})[b] += 1
        log.append({"site": site, "cycle": when, "result": b,
                    **({"access": LAST.get("access")} if b in ("desync", "wmem_x") else {})})
        if b == "SDC":
            diff = [(im, j, got[im][j], want[im][j]) for im in range(n_img)
                    for j in range(len(want[im])) if got[im][j] != want[im][j]]
            dut._log.info(f"trial {i}: SDC phase {off} ps, {len(diff)} wrong (image, out, got, want): {diff[:8]}")
        if b in ("SDC", "desync", "wmem_x"):
            dut._log.info(f"trial {i}: {b} (glitch at cycle {when}"
                          + (f", read {LAST.get('access')})" if b != "SDC" else ")"))

    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps({"trials": trials, "width_ps": width, "buckets": buckets,
                               "by_site": by_site, "leaked": sorted(leaked), "log": log}, indent=1))
    dut._log.info(f"{trials} clock glitches of {width} ps (clock {PERIOD} ns); branch forces that "
                  f"moved the trunk: {sorted(leaked) or 'none'}")
    for k, v in buckets.items():
        dut._log.info(f"  {k:9s} {v:5d}  ({100 * v / trials:5.1f}%)")
    for s, r in sorted(by_site.items()):
        dut._log.info(f"  {s:6s} " + "  ".join(f"{k}={v}" for k, v in r.items() if v))
