# Reference branch: progress log

This branch (`brubru6707/npu-reference`, formerly `brubru6707/timing-r6`) moves the whole chip toward tape-out in one place, so it can serve as a
**reference** while the team builds the same pieces on their own branches. It is not meant to be merged as one
big PR. Take ideas, diffs or tests from it piece by piece.

Every item below has a commit, and every RTL change has a test in `tb/`. `make sim` passes on every commit.

## Done

| Area | What | Issue | Where |
|---|---|---|---|
| Timing | BIAS writes take an extra cycle: decode into one-hot enables in cycle 2, write in cycle 3 | #6 | `rtl/wb_npu.sv` |
| Timing | Register reads take 3 cycles: three small read muxes, then a final pick (was one ~1,400-input mux) | #6 | `rtl/wb_npu.sv` |
| Timing | Postproc split into 4 stages: lane select, multiply + bias, round + shift, saturate | #6 | `rtl/postproc.sv` |
| Timing | P&R: timing repair after global routing turned on | #6 | `pnr/wb_npu/config.json` |
| Radiation | PP_CFG on `tmr_reg` (3 copies, vote, self-repair) | #10 | `rtl/wb_npu.sv` |
| Radiation | BIAS parity per half-word (detect + reload; TMR would add about 1,536 FFs) | #10 | `rtl/wb_npu.sv` |
| Radiation | Weight-SRAM byte parity, checked on tile stream and bus reads | plan rank 1 | `rtl/wb_npu.sv` |
| Radiation | Row-tag/valid delay line on TMR (a flipped tag silently adds into the wrong row) | plan rank 2 | `rtl/core_ternary.sv` |
| Radiation | Control-state analysis: a flipped pending bit re-runs the access instead of hanging. Firmware poll timeouts | plan rank 3 | `docs/radiation.md`, `firmware/npu.c` |
| Radiation | `ERRCNT` saturating upset counters (telemetry) | plan rank 4 | `rtl/wb_npu.sv` |
| Radiation | Fault-injection campaign over all ~32k state bits: masked / corrected / detected / silent / hang | plan item 5 | `tb/test_fault.py` |
| Radiation | Radiation plan: threats, per-block table, area costs, build order | #7 | `docs/radiation.md` |
| Verification | Array edge cases: zero weights, extreme sums, all 256 one-hot positions, gapped stream, reload | #3 | `tb/test_array.py` |
| Verification | CI workflow running `make sim` in the EDA image (file ready; pushing it needs a token with `workflow` scope) | #5 | `.github/workflows/sim.yml` |
| Radiation | Array checksum (`abft_check`): sum of outputs vs. inputs × weight row sums | plan | `rtl/abft_check.sv`, `test_core.arr_checksum` |
| Radiation | Write-data and A_VEC parity from the bus pins | plan | `rtl/wb_npu.sv`, `test_wb.dat_parity`, `test_wb.avec_parity` |
| Radiation | Fault campaign: silent errors 3.0% → **0.10%**, 0 hangs (4,000 trials on Oscar) | plan item 5 | `docs/radiation.md` |
| Integration | `user_project_wrapper`: template ports, address decode with gated stb/cyc, default slave, IRQ, tie-offs | #4 | `rtl/user_project_wrapper.v`, `tb/test_wrapper.py` |

## STATUS / CTRL changes (firmware must know)

| Reg | Bit | Meaning |
|---|---|---|
| STATUS | [1] | any error. It's the OR of the bits below, so old firmware keeps working |
| STATUS | [4] | weight stored as `11` |
| STATUS | [5] | PP_CFG copy flipped (TMR already repaired it) |
| STATUS | [6] | BIAS parity. Stays set until BIAS is rewritten |
| STATUS | [7] | weight-SRAM parity. Re-send the tile |
| STATUS | [8] | row-tag copy flipped (TMR already repaired it) |
| STATUS | [9] | accumulator parity. Re-run the layer |
| STATUS | [10] | captured address or write data failed parity. Redo the last writes |
| STATUS | [11] | array checksum or A_VEC parity. Re-run the layer |
| STATUS | [12] | postproc copies disagree, or a Q/WIDE word failed parity when read. Issue READ for that row again |
| CTRL | [1] | clear ERRCNT |
| ERRCNT (0x034) | [7:0] [15:8] [23:16] [31:24] | weight `11`, PP_CFG TMR, BIAS/WMEM parity, row-tag TMR |

Bus timing: register reads and BIAS writes now take 3 cycles (WMEM reads already did). Postproc latency is N+4.
The full model costs about 0.9% more cycles per image.

## P&R history (`pnr/wb_npu`, 40 MHz, worst setup slack)

| Run | What changed | typical | nom_ss | max_ss | min_ss | failing endpoints (nom_ss) |
|---|---|---|---|---|---|---|
| r4 | baseline (main) | +6.86 | −8.73 | −10.73 | — | 1,368 |
| r5 | BIAS write pipelined, postproc stage 3 (PR #12) | +6.51 | −9.56 | −11.23 | −7.74 | 243 |
| r6 | 3-cycle register reads, one-hot BIAS enables, postproc lane-select stage, **post-GRT timing repair** | +9.30 | −0.80 | −1.82 | **+0.27** | 12 |
| r7 | result latch decoupled from bus decode, plus all radiation hardware | +8.67 (post-GRT) | — | — | — | detailed routing ran out of memory |
| r8 | + handshake TMR, address parity. Core utilization 45% → 40%, 2 router threads | +9.16 | −1.80 | −2.30 | −1.28 | 48 |
| r9 | voted PP_CFG registered before postproc, array checksum (`abft_check`) | — | — | — | — | out of memory in routing on a laptop |
| r10 | + pin parity, checksum on the accumulator input (run on Oscar, 8 router threads) | +1.01 | −8.61 | −8.68 | −8.48 | 96 |
| r12 | + checksum row sums from a registered weight row, activation parity, Caravel boundary SDC | +6.58 | −4.58 | −4.85 | −4.29 | 711 (173 flop-to-flop) |

From r13 on, the block is `npu_top` (`pnr/npu_top`): the Caravel macro, with routing up to met4, its power grid
on met4 only, and the SRAM outside the macro.

| Run | What changed | typical | nom_ss | max_ss | min_ss | worst hold | max slew violations (max_ss) |
|---|---|---|---|---|---|---|---|
| r13c | npu_top, SRAM outside; setup margins 0.4/0.3, `SYNTH_STRATEGY DELAY 2` | +8.79 | +0.68 | +0.11 | +1.24 | −1.41 | 11,540 |
| r14 | + reset synchronizer, checksum stage, `res_ready`/`ld_v` TMR; default margins | +8.97 | −0.35 | −0.56 | −0.15 | −0.47 | 8,657 |
| r14b | as r14, die 2400 µm, density 45% | +8.31 | −0.03 | −0.19 | +0.13 | −0.60 | 8,558 |
| **r14c** | as r14, setup margins 0.4/0.3, `DELAY 2` | +8.07 | **+5.05** | **+4.95** | **+5.23** | −0.81 | 9,451 |
| r15 | r14c settings, + hold margins 0.4/0.3, 80% hold-buffer budget; loader TMR, second `pp_use` | +7.80 | +3.43 | +2.94 | +4.03 | −0.22 | 9,226 |
| r15b | as r15, hold margins 0.6/0.5 | +6.29 | +1.17 | +0.71 | +1.67 | +0.01 | 10,118 |
| r15c | as r15, die 2400 µm, density 45% | +8.24 | +4.50 | +4.07 | +5.01 | −0.22 | 9,389 |
| **r16** | r15 + `bias_en` one-hot check + diodes on input ports (2100 µm) | +7.38 | **+3.81** | **+3.80** | **+3.84** | −0.20 | 9,456 |
| r17 | r16 + a second `RepairDesignPostGRT` right after antenna repair, post-GRT slew/cap margins 10% → 30% | | +3.94 | +3.96 | | −0.23 | 9,231 |
| r17b | r17 + one more repair after `ResizerTimingPostGRT` | | +4.08 | +4.10 | | −0.22 | 9,345 |
| r18 | r17, slew/cap margins 60/50% at both repair stages, max wire 400 µm | | +0.33 | −0.20 | | −0.51 | 106 |
| r18b | as r18, no wire-length cap | | +0.38 | −0.13 | | −0.46 | 290 |
| r18c | as r18, max wire 250 µm | +7.25 | +0.19 | −0.32 | +0.59 | −0.20 | 21 |
| **r19** | r18c + per-row TMR reset release in the array | +6.96 | **+0.92** | **+0.40** | **+1.32** | −0.23 | **30** |
| r19b | r18 + per-row reset release | +8.13 | +0.88 | +0.37 | +1.26 | −0.55 | 109 |
| **r20** | r19 + Wishbone capture flops loaded from internal state | +7.28 | **+1.84** | **+1.27** | **+2.36** | −0.27 | **18** |
| r23 | r20 + synchronous reset, `armed`, per-row `alive`, `WRCNT` | +6.24 | +0.81 | +0.14 | +1.38 | −0.27 | 9 |
| **r24** | r23 + a registered TMR reset copy per block (`rst_domain`) | +6.53 | **+2.78** | **+2.19** | **+3.34** | −0.17 | 42 |

r20 is the candidate final block (r19 plus the Wishbone fix below). Slew violations fell from ~9,200 to 30 once repair aimed at a 0.6 ns target
(60% margin) and wires over 250 µm were buffered: the post-GRT estimates were about 3× optimistic against
extracted RC, so repairing to the 1.5 ns limit left most nets over it. Capping wire length turned `rst_n`
(every array flop, one net across the die) into ~36 buffers in series, and recovery failed by 0.32 ns at
max_ss in r18c; r19 gives each array row its own triple-voted reset synchronizer. Reg-to-reg hold is clean
(+0.22 ns); the remaining hold failures are on input ports, as below.

**w6** (r19 in the wrapper): route DRC 0, antenna 0, LVS 0, KLayout DRC 0, hold +0.22 ns, but setup −0.99 ns
at the ss corners (81 paths, all Wishbone input pins → request-capture flops). The request (pins → `npu_sel`
decode → stb/cyc) was the load enable of ~70 capture flops, and the block's hold fix put ~15 delay cells
(~1.3 ns each at ss) on that chain. r20 loads the capture flops every idle cycle from internal state only;
the request sets just `act`. Same Wishbone timing; regression passes.

**w7** (r20 in the wrapper) is clean: setup +1.27 ns and hold +0.26 ns at every corner, route DRC 0,
antenna 0, LVS 0, KLayout DRC 0. The block's input-port hold failures are gone at the wrapper level, as
expected. cf-precheck 1.3.7 on w7: 11/13 pass (top cell, GPIO defines, XOR, offgrid, metal density,
pin labels, zero-area, spike, cell names, LVS, OEB). KLayout FEOL/BEOL fail only inside the OpenRAM SRAM
(3 `MR_licon.SP.6`, 264 `MR_mcon.CON.10`), the same hits as w5: a waiver question for ChipFoundry. The
64 max-cap violations in w7's STA are the SRAM's `dout0/dout1` pins (its liberty allows 0.028 pF); timing
uses the real load and passes.

**Reset-tree transients (r22).** The upset campaigns never touched the reset tree: in r20 it is 1,860 cells (2.9% of
flop area) on the asynchronous clear of 17,004 flops, and a 1 ns glitch on it gave a silent wrong answer 16% of the
time (`tb/test_set.py`, 420 trials). r22 makes every reset synchronous except the synchronizer, adds `STATUS[13]`
armed (CTRL[2] sets it, any reset clears it, ANDed with one flag per array row) and has `npu_layer_run_safe`
re-send and re-run when it reads 0: 0 silent in 900 glitches (`docs/radiation.md`, *Reset-tree transients*).
The clock tree (3,102 cells, 7.1% of flop area) was the next hole: an extra edge on the trunk duplicated a PUSH
1.5% of the time, silently. `WRCNT` (0x038) counts executed writes and firmware compares: 0 silent in 400
(*Clock-tree transients*). Upset campaign on the r22 RTL: 0 silent in 30,000. On the r24 RTL (reset domains):
0 silent in 1,800 reset glitches (557 on the domain copies) and 0 in 30,000 upsets.

**r23** (the reset- and clock-tree fixes below) meets setup at every corner, but only by +0.14 ns at max_ss.
Cell area 2.537 mm² (+4.9% on r20: synchronous reset puts a gate in front of ~17k flops), route DRC 0, antenna 0,
slew 9, cap 5. 993 of the 1,000 worst setup paths start at the reset synchronizer: `rst_n` is now on every
flop's data path, through about 24 ns of buffers. r24 gives each large block its own registered, triple-voted
copy (`rst_domain`), with an `alive` flag per copy in `STATUS[13]` so a glitch on one domain's tree is still
seen.

**r24** is the best block so far: setup +2.19 ns at max_ss (r20 +1.27, r23 +0.14), reg-to-reg hold clean, the
remaining hold failures on input ports as before (worst −0.17 ns). Same area as r23 (2.537 mm²), route DRC 0, power
91.9 mW (STA estimate). Slew 42 and cap 10 at the ss corners, up from r23's 9/5. One antenna violation, ratio 1.29 on
met1 (`g_apar[8].ph[6]`, a hold buffer input), left for an ECO diode.
**w8** (r23 in the wrapper): setup +0.14, hold +0.32, route DRC 0, antenna 0, LVS 0, KLayout DRC 0; Magic DRC
only inside the SRAM, as in every wrapper run. **w9** (r24 in the wrapper) is clean: setup +0.95 ns (max_ss),
hold +0.35 ns (min_ff), route DRC 0, antenna 0, LVS 0, KLayout DRC 0. The macro's one met1 antenna violation
does not show at wrapper level, but stays on the list. w9 is the tapeout candidate. cf-precheck 1.3.7 on w9:
11/13 pass, the same result as w7. KLayout FEOL/BEOL fail with the same 3 `MR_licon.SP.6` and 264 `MR_mcon.CON.10`,
every one inside the OpenRAM bitcell and replica-column cells; nothing in the NPU logic. Magic DRC shows SKIP (not
run by this precheck invocation). The flow's own Magic DRC count is 2,832,828 in w7, w8 and w9 alike: the SRAM
macro's, unchanged by the NPU layout.

r16 was the previous candidate. Its hold failures (worst −0.20 ns at max_tt) are on input ports, from the
source-latency pessimism at the macro boundary; the wrapper-level STA is the hold sign-off. r15c's 2400 µm die
was dropped because the wrapper could not route around it (GRT-0116 congestion in w3/w3b, even with the SRAM moved).

- **The r6 jump** came mostly from timing repair after global routing. Before it, the tool only repaired with pre-route wire estimates, then added about 19k hold buffers that made the slow paths worse.
- **r7 never finished.** Cell area grew 13% (1.23 → 1.39 mm^2) with the radiation hardware, and wire length grew 18%. After 83 minutes the router was still at 123 DRC violations, and it was killed at 7.2 GB (Docker's limit is 7.75 GB). r8 gives it more room and uses fewer threads.
- **r8 routed** (21 DRC violations left after routing, not yet cleaned). All 48 failing endpoints are one path: a PP_CFG TMR copy → voter → postproc multiplier. r9 registers the voted value first. The flow then stopped at a LibreLane antenna-property check step (a Python `StopIteration` in the tool), after sign-off timing.
- **r10:** all 96 failing endpoints are weight SRAM → checksum row-sum adder. In tile-stream mode the weights come straight out of the SRAM, so the read and the adder shared one cycle. r12 registers the row first and forwards a row sum written that same cycle.
- **Slew:** about 16–20k max-slew violations at ss in r6, r8 and r10, against a 0.75 ns limit. The median is 0.93 ns. About half are on buffer trees and input-port nets, and the rest are mostly accumulator and postproc nets. Caravel's wrapper uses 1.5 ns (`docs/research.md`), so r12 uses that.
- **Where P&R runs:** from r10 on, on Brown's Oscar cluster. Detailed routing now needs about 8.4 GB, more than a laptop's 7.75 GB Docker limit (r7 and r9 ran out of memory there).
- **r6's only remaining failing path** was `adr_q` → `wide_res` load enable, which r7 fixes.
- **r12's 173 flop-to-flop failures** all started at one flop in the checksum unit: the row sum, a forward
  select and an 8 × 6 multiply in one cycle, about 13 ns. r14 moves the multiply to its own stage.
- **The reset:**
  - **In r12,** `wb_rst_i` went straight from the pin to the asynchronous reset of about 25k flops. That failed
    recovery by 2.6 ns at ss, and the hold repair added **19,404 buffers** for the removal side.
  - **From r14,** a synchronizer releases reset on the clock (3 copies, voted). r14 reached clock tree synthesis
    in under 30 minutes; r12 had needed more than an hour to get past the same stage.
- **The SRAM moved out of the macro (r13).** The wrapper owns met5, and the SRAM's power pins are on met3/met4
  under its own blockages, so a grid limited to met4 can't reach them. It's now a second macro beside `npu_top`
  in the wrapper (RTL: `NPU_EXT_SRAM`).
- **r14c is the first run to meet setup at every corner.** It failed only on hold: 18 endpoints at max_ss, all
  input pins (`wbs_dat_i` 11, `wb_rst_i` 5, `wbs_sel_i` 2), with no flop-to-flop hold violations. r15 adds hold
  margin so the repair pads those inputs.
- **Max slew** is still about 9k violations at ss against 1.5 ns. Precheck doesn't run STA, but this needs a
  look before sign-off.
- **Earlier hold violations** of −0.1 to −0.35 ns remained on the bus input pins at ss. They come from the tool's default 5 ns input delay, so check them against Caravel's real wrapper timing.

## Wrapper (`user_project_wrapper`, Caravel template on Oscar)

Two macros, no logic: `npu_top` (r14c views) at (60, 15) and the SRAM at (860, 2400), with the template's fixed
DEF and 180 µm met4/met5 power straps.

**w1:**
- **Timing passes at every corner.** Worst setup is +3.25 ns (max_ss) and worst hold +0.058 ns (max_ff),
  with Caravel's boundary timing.
- **Power grid and routing are clean.** 0 power-grid violations and 0 routing DRC errors.
- **Magic DRC: 2,833,002 errors, all but 174 inside the SRAM.**
  - The SRAM errors are expected. Magic can't read some of the OpenRAM layout's layers, and the macro is a
    foundry-provided, known-good block. The 2.8M XOR differences come from the same cause.
  - The 174 outside are n-well rules (nwell.4: no tap; nwell.2a: spacing). KLayout's 34 errors are the same
    nwell.2a cases.
- **LVS doesn't match (433 errors), and the cause is the same.** The detailed router fixed 97 antenna
  violations with 509 diodes, but the wrapper has no cell rows, taps or power rails, so those diodes sit in
  untapped wells with unconnected power pins.
**w2:** antenna repair by layer jumpers only (`DRT_/GRT_ANTENNA_REPAIR_JUMPER_ONLY`), so the wrapper level has
no cells at all.
- **LVS matches (0 errors).** KLayout DRC is 0 and Magic DRC is 2,832,828, all inside the SRAM (the w1 count
  there).
- **Timing still met:** +3.66 ns setup, +0.058 ns hold.
- **97 antenna violations remain**, all on `npu_top` input pins: `sram_dout0/1` 64, Wishbone inputs 33. Jumpers
  can't fix them, because the macro's LEF has no diode area on those pins.
- **Fix (r16):** `DIODE_ON_PORTS: "in"` in `npu_top`, which puts a diode on every input port inside the macro.
**w4/w5 (r16 views):**
- **w4 failed global routing** (GRT-0116, about 4,300 overflowed slots, nearly all met3), the same failure as w3.
  The configs match w2's. The difference is r16's met4 blockage along the macro's top edge (y≈2090), next to the
  SRAM pins. Overall routing use is about 2%, so the congestion is local.
- **w5:** `GRT_ADJUSTMENT` 0.1 and `GRT_ALLOW_CONGESTION`, so the detailed router settles it.
  - Routing DRC 0, **antenna 0** (the input diodes worked), LVS 0 errors, KLayout DRC 0.
  - Timing met at every corner: setup +1.90 ns, hold +0.26 ns.
  - Magic DRC/XOR: the same SRAM-only counts as w2.
  - The ~9.5k slew, 557 cap and 6.5k fanout violations are all inside `npu_top`.
- **Where r16's slew comes from:**
  - The post-GRT repair leaves 0 slew/cap violations. Then antenna repair adds 3,655 diodes and detailed routing
    1,183 more, after the repair has run. Real RC is also heavier than the GRT estimate.
  - 489 driver pins violate (90 are hold delay buffers), with ~10 diode loads per net. The median is −0.20 ns.
  - r17 reran the repair after the diodes and barely moved the count (9,456 → 9,231). The extra repair saw only
    291 violations with estimated parasitics and fixed them, so the real gap is between the GRT estimate and
    the extracted RC. Example: a `nand4_1` drives sinks up to 300 µm away; the estimate is fine, the routed net
    (detoured on met2) reaches 4.3 ns at max_ss.
  - r18 repairs to a 0.6 ns target (60% margin) and caps wire length, to cover the ~3× estimate error.
- **First cf-precheck (w1 GDS by mistake; the copy in `gds/` was not updated to w2):** 9 of 13 checks pass.
  - KLayout BEOL: 264 `mcon.CON.10`, all inside OpenRAM SRAM cells (the known foundry SRAM layout).
  - KLayout FEOL: 3 `licon.SP.6` inside the SRAM bitcell, plus w1's 34 n-well spacing errors (gone in w2).
  - LVS and OEB never ran: the container's default `PDK` is gf180mcuD, so netgen got the wrong setup. The
    precheck script now exports `PDK=sky130A`.
- **cf-precheck on w5: 11 of 13 checks pass**, including LVS and OEB.
  - **The two failures are inside the SRAM:** KLayout BEOL has 264 `MR_mcon.CON.10` and FEOL has 3
    `MR_licon.SP.6`. They are all in OpenRAM cells (replica columns and bitcells), not in anything we placed.
  - **KLayout 0.30.8 crashes on the FEOL deck when multithreaded** (signal 11). cf-precheck passes
    `thr=os.cpu_count()`. Before the crash it reported 34 phantom `MR_nwell.SP.1` hits at a spot with no
    n-well. Single-threaded, there's no crash and no n-well hits. Our copy reads `PRECHECK_THR` (set it to 1).
  - **The earlier OEB "missing CDL" failure was left over from the gf180 run.** Clear `precheck_results/tmp*`
    after changing the PDK.
- **Precheck setup fixes:**
  - GPIO 5–37 set to management modes (`pnr/caravel/user_defines.v`; the NPU uses no pads);
  - golden `user_project_wrapper_empty.gds` unpacked.

## Open

- **Caravel sign-off:**
  - Clean wrapper DRC/LVS (w2).
  - Ask ChipFoundry whether the OpenRAM SRAM's MR-deck hits are waived (the only precheck failures left).
- **Workload (#11):** a team decision; nothing done here.
