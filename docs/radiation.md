# Radiation plan

What radiation can do to this chip, which blocks it hits, and what we add to catch or fix it.
Every protection feature (ECC, TMR, counters, fault-injection tests) should trace back to a row here.

## What can go wrong

| Effect | What it is | What it does to us |
|---|---|---|
| **SEU** (single-event upset) | A particle hits a flip-flop or SRAM cell and flips one stored bit. | Wrong weight, wrong bias, wrong partial sum, or a stuck state machine. The main threat. |
| **SET** (single-event transient) | A particle makes a short glitch on a logic wire. On a data wire it only matters if a flip-flop captures it on a clock edge. On an **asynchronous** reset or set wire it acts at once, on every flop downstream. | On data wires, same as an SEU but rarer (it has to land in the capture window). On the reset tree it was the worst single effect in the design: see *Reset-tree transients* below. |
| **SEFI** (single-event functional interrupt) | An upset in control logic puts the whole block in a bad mode. | The bus never acks, the tile loader runs forever, `busy` never drops. The CPU hangs. |
| **TID** (total ionizing dose) | Damage that builds up over months. Transistors get slower and leak more. | Paths that barely met timing start failing. Same effect as the slow corner (issue #6). |
| **SEL** (single-event latch-up) | A particle turns on a parasitic thyristor between power and ground. | Large current, possibly permanent damage. Only fix: cut power fast. |

## Block by block

FF = flip-flop. Area numbers are rough, for Sky130 `sky130_fd_sc_hd`. Each FF is about 25 um^2 of cell area,
or about 55 um^2 after placement at our ~45% utilization. "Lifetime" is how long a value sits before it's overwritten,
which is how long a flip can do damage.

| Block | Bits | Lifetime | If one bit flips | Severity | Protection | Status | Extra area |
|---|---|---|---|---|---|---|---|
| Weight SRAM (WMEM) | 8,192 | whole layer, or longer | one weight wrong for every image until reload. A flip into code `11` is caught (2 of the 6 possible single flips) | **high** (silent, long-lived) | parity per SRAM byte (per byte so masked writes work), checked on bus read and tile stream, sticky `STATUS[7]`. Firmware re-sends the tile | **done** | 1,024 FFs + XOR trees, about 0.06 mm^2 |
| PE weight registers | 512 | one K-tile (reloaded every tile) | one weight wrong until the next tile. `11` is caught | medium | already scrubbed by the per-tile reload. `11` detection | done | 0 |
| Row-tag delay line (`tag_sr`) | 155 | 31 cycles | a result is added into the **wrong accumulator row**, or starts a fresh sum | **high** (silent) | TMR per stage (31 `tmr_reg`s, valid bits included), sticky `STATUS[8]` | **done** | +372 FFs + voters, about 0.025 mm^2 |
| Control state (`act`, `*_pend`, `ld_run`/`ld_k`, postproc `run`/`g`) | about 40 | always live | an access is re-run or repeated (a hang was the worry; it re-captures instead) | medium | handshake bits on TMR (a single flip used to ack early with garbage). Ack only while stb/cyc. Firmware poll timeouts | **done** | +8 FFs + voters, under 0.001 mm^2 |
| Accumulator (`accum_buf`) | 8,192 | one layer | one output neuron wrong for one image | **high** (the fault campaign's top source of silent errors) | parity per word, checked on accumulate and readout, sticky `STATUS[9]`. Firmware re-runs the layer | **done** | 256 FFs + XOR trees, about 0.02 mm^2 |
| BIAS | 768 | one 16-output group | every image in that group off by a constant | medium | parity per half-word, sticky `STATUS[6]`. Firmware rewrites BIAS (it does every group anyway) | **done** (#10) | 32 FFs + XOR, about 0.01 mm^2 |
| PP_CFG (m, shift, relu) | 32 | whole layer | every output of the layer wrong | **high** (one bit ruins everything) | TMR with self-repair, sticky `STATUS[5]` | **done** (#10) | +64 FFs + voters, about 0.004 mm^2 |
| PE array data in flight (partial sums, activations, skew/deskew) | about 7,000 | 31 cycles | one output vector wrong | **high** (10 of 15 silent errors before) | checksum: sum of outputs vs. inputs × weight row sums (`abft_check`), compared on the accumulator input, `STATUS[11]` | **done** | about 830 FFs + 16 small multipliers |
| Postproc pipeline, results (`q_res`, `wide_res`) | about 1,300 | a few cycles until the CPU reads | one output wrong once | low (all 3 of the last silent errors) | lane stages 0–2 in two copies (`pp_lane`, kept apart in synthesis), `y2` compared; parity per lane on the captured row `acc_q`; a parity bit per result word carried to the bus and checked as the CPU reads it. Sticky `STATUS[12]`. Firmware issues READ for the row again | **done** | postproc 0.078 → 0.114 mm^2 (+0.036, mostly the second multiplier) |
| Bus capture regs (`adr_q`, `dat_q`), `A_VEC` | about 200 | one access | one access goes to the wrong place or carries a wrong value | medium | parity of {address, we} and of the write data taken at the pins, checked at execute, `STATUS[10]`. `A_VEC` words keep the pin parity, checked on PUSH, `STATUS[11]` | **done** | 6 FFs + XOR trees |
| Reset tree (voted `rst_n`, 16 row copies, 7 block copies, ~1,860 buffers) | — | always live | a glitch clears every flop downstream: one row, one block, or the whole NPU | **high** (was 17% silent per glitch) | synchronous reset everywhere except the synchronizer itself, so a glitch only matters over a clock edge; `STATUS[13]` armed bit (CTRL[2] sets it, any reset clears it) ANDed with an `alive` flag on every reset copy; firmware re-sends and re-runs when it reads 0 | **done** | +0.12 mm² (4.9%: a gate before each synchronous-reset flop) |
| Clock tree (3,102 buffers, 2,751 leaves of ~10 flops) | — | always live | an extra edge on part or all of the NPU | **high** for the trunk (was 1.5% silent per glitch) | `WRCNT` executed-write counter, firmware compares: 0 silent in 400 trunk glitches. Leaf hits not measured | **partly done** | 16 FFs |

What we already have:
- **Weight code `11` = error.** The chip treats it as 0 and sets `STATUS[4]`.
- **Overflow flag.**
- **`irq` output.** It fires on any error or overflow.
- **`STATUS[1]`.** It's the OR of every error source, so old firmware still works. Bits 4–6 say which source it was.

### TID and SEL

- **TID:** we can't fix the transistors, only leave margin. Meeting timing at the slow corner (#6) is the TID margin. The ring-oscillator PVT sensor (`analog/ring_osc`) can measure slowdown in flight, and firmware can then drop the clock.
- **SEL:** Sky130 standard cells already have tap cells (well contacts) at the required spacing. That's the main on-die defense. A real mission adds a current monitor and power switch on the board. That's outside this chip.

## Measured so far

From `make quant`: 784-128-10 MNIST, random flips in stored weights only, 5 trials.

| Weights | Clean | 1% of weight bits flipped |
|---|---|---|
| int8 | 96.6% | 92.6% |
| ternary, quantization-aware | 96.7% | 96.4% |

Ternary weights already degrade gracefully: a flip moves a weight by at most 1 step, or into the detected `11` code.
**This only models weight flips.** The PP_CFG and tag rows in the table above are worse: one bit there breaks every output.
That's why they go first, even though they hold far fewer bits.

## Fault-injection results

`tb/test_fault.py`: one random state bit flipped at a random cycle during MNIST layer 2 (4 images, SRAM path),
uniform over every state bit in `wb_npu`. 1,000 trials per row, seed 1.

| Design | State bits | masked | corrected | detected | **silent (SDC)** | hang |
|---|---|---|---|---|---|---|
| PP_CFG TMR, BIAS + WMEM parity, tag TMR | 32,423 | 86.2% | 7.8% | 3.0% | **3.0%** | 0 |
| + accumulator parity | 32,713 | 85.8% | 8.9% | 4.7% | **0.6%** | 0 |
| + handshake TMR, ack gating, first-tile accumulator check (2,000 trials, seed 3) | 32,721 | 85.4% | 9.0% | 4.9% | **0.75%** | 0 (and 0 desync) |
| + address parity, array checksum (4,000 trials, seeds 100–115) | 33,583 | 86.5% | 8.6% | 4.6% | **0.35%** | 0 |
| + write-data and A_VEC parity, checksum moved onto the accumulator input (4,000 trials, seeds 100–115) | 33,604 | 86.6% | 8.4% | 4.9% | **0.10%** | 0 |
| + activation parity chain, registered checksum row sums (4,000 trials, seeds 100–115) | 34,018 | 77.0% | 17.8% | 5.1% | **0.07%** | 0 |
| + activation parity checked only for valid inputs (4,000 trials, seeds 100–115) | 34,018 | 86.3% | 8.6% | 5.1% | **0.07%** | 0 |
| + postproc in two copies, result-word parity (4,000 trials, seeds 100–115) | 34,284 | 86.2% | 8.7% | 5.2% | **0 of 4,000** | 0 |
| same design, 30,000 trials (seeds 100–219) | 34,284 | 86.3% | 8.7% | 5.0% | **0.01%** (3) | 0 |
| + BIAS write-data re-check, postproc sequencing in two copies (30,000 trials, seeds 100–219) | 34,305 | 86.2% | 8.9% | 4.9% | **0.003%** (1) | 0 |
| + accumulator write-row parity (30,000 trials, seeds 100–219; see note) | 34,306 / 34,521 | 86.4% | 8.7% | 4.9% | **0.003%** (1, + 1 desync) | 0 |
| + reset synchronizer, `res_ready`/`ld_v` TMR, checksum pipeline stage (30,000 trials, seeds 100–219) | 34,525 | 86.4% | 8.7% | 4.8% | **0.003%** (1) | 0 (and 0 desync) |
| + command pulses on TMR (30,000 trials, seeds 100–219) | 34,562 | 86.3% | 8.9% | 4.8% | **0.007%** (2) | 0 |
| + tile loader on TMR, second `pp_use` for postproc copy b (30,000 trials, seeds 100–219) | 34,613 | 86.2% | 9.1% | 4.8% | **0 of 30,000** | 0 (and 0 desync, 0 timeout) |
| same design, 100,000 trials (seeds 1000–1399) | 34,613 | 86.2% | 8.9% | 4.8% | **0.001%** (1) | 0 (and 0 desync, 0 timeout) |
| + synchronous reset, `armed`, per-row `alive` (r22 RTL; 30,000 trials, seeds 100–219) | 34,613 | 86.2% | 9.1% | 4.8% | **0 of 30,000** | 0 (and 0 desync, 0 timeout) |
| + WRCNT, 7 block reset domains (r24 RTL; 30,000 trials, seeds 100–219) | — | 86.2% | 9.1% | 4.8% | **0 of 30,000** | 0 (and 0 desync, 0 timeout) |

- **First row:** 23 of the 30 silent errors were accumulator words.
- **Second row:** accumulator parity turned them into detections (18 detected, 14 corrected, 0 silent).
- **The 6 that remain:**
  - 2 in the array's valid shift register. Since fixed: the accumulator now takes its valid from the TMR'd tag line.
  - 2 in PE partial sums and 1 in a PE weight (transient, in flight).
  - 1 in `wide_res` (a result waiting for the CPU).
- **Third row, 15 silent errors left:**
  - 10 in the PE array's moving data: partial sums and activations in flight, skew/deskew registers, 2 PE weights. Covering these needs algorithm-level checking (a checksum column), not a few flip-flops.
  - 3 in the captured bus address (`adr_q`). Since fixed: a parity bit taken from the pins at capture, checked when the access runs, `STATUS[10]`.
  - 1 in `a_vec`, 1 in `wide_res`.
  - The first and third rows use different random draws; the second row used the same seed as the first.
- **Fourth row (array checksum):** PE-array silent errors fell from 10 to 2. Of the 14 left, 4 were in `a_vec`
  (the checksum computes from the same register, so it can't see it), 4 in the accumulator's input register
  (after the array, before the old compare point), 1 in `dat_q`, and the rest in postproc / results.
- **Fifth row, 4 silent errors left:** 2 in postproc lane registers, 1 in `rd_wide` (the read mux), 1 activation in a
  skew register (the case the checksum can miss). All are short-lived values on the way out to the CPU.
  Covering them needs a duplicate postproc lane or a re-read-and-compare in firmware.
- **Sixth row, 3 silent errors left, none in the PE array:** 2 in postproc lane registers (`acc`, `y2`), 1 in
  `rd_wide`. The activation the checksum missed in row five is now caught by the parity chain.
  - "Corrected" doubled (PE pipeline: 2 → 331) because the chain was checked every cycle. The array shifts
    every cycle, so a flip in a stale activation while idle raised an alarm for data no result used. Since
    fixed: the check now runs only when the activation at the edge belongs to a valid input
    (`test_core.arr_checksum` covers both the caught flip and the idle one).
- **Seventh row:** the false alarms are gone (PE pipeline "corrected" 331 → 9) and the same 3 silent errors remain.
- **Eighth row: no silent errors.** Postproc now shows 2 detected and 2 corrected where it had 2 silent.
  - Zero in 4,000 doesn't mean zero: it puts the silent rate below about 0.075% (95% confidence). Telling
    0.01% from 0 would take about 30,000 trials (2 hours on Oscar).
  - The site list changed, so the same seeds draw different bits than in row seven.
- **Ninth row, 3 silent errors in 30,000:**
  - 2 in `dat_q` during a BIAS write. The write-data parity was checked in cycle 2, but BIAS loads from `dat_q`
    in cycle 3, so a flip in between was written with fresh parity. Since fixed: checked again in cycle 3.
  - 1 in postproc's valid pipeline (`v1`): a lane was skipped, leaving a stale result both datapath copies
    agreed on. Since fixed: the sequencing (`run`, `g`, `v0`–`v2`, `g0`–`g2`, `out_valid`) runs in two copies
    (`pp_ctrl`), compared every cycle (`test_wb.result_check` covers it).
- **Tenth row, 1 silent error in 30,000:** the BIAS and postproc fixes held. The one left is the accumulator's
  write row (`a1`): a flip in stage 2 writes a correct sum into the wrong row with good parity. Since fixed: a
  parity bit taken with the row and checked at the write, reported as accumulator parity (`STATUS[9]`, re-run the
  layer). `test_core.acc_parity` covers it.
- **Eleventh row:**
  - **Mixed RTL.** 72 of the 120 tasks ran the RTL above. The 48 that started later picked up the next change
    too: the checksum's extra pipeline stage and the reset synchronizer, hence two state-bit counts.
  - **1 silent error, in `res_ready`:** flipped to 1 early, so the CPU read the previous row as the new one.
  - **1 desync, in `ld_v`:** a stray "SRAM row arrives" loaded an unread SRAM word into the array as weights.
    In simulation that word is X; in silicon it's a random row that byte parity usually catches.
  - Since fixed: both are on TMR (`u_rl`), reported with the other TMR repairs (`STATUS[8]`).
- **Twelfth row, 1 silent error, in `in_valid`** (the PUSH pulse): a stray PUSH added the stale `A_VEC` into an
  accumulator row. The other command pulses have the same weakness:
  - a stray `W_LOAD` reloads a PE row from stale `W_DATA`, which the checksum can't see because its row sums
    follow the same pulse;
  - a stray `READ` re-runs postproc.

  Since fixed: all five pulses and their arguments (18 bits) are on TMR (`u_cmd`).
- **Thirteenth row, 2 silent errors:**
  - `ld_run` (the tile loader) mis-sequenced a load.
  - `pp_use` (the registered postproc config) changed both datapath copies alike.

  Since fixed: the loader state is on TMR (`u_ld`). Copy b gets its own config register (`u_pp_use_b`, kept
  apart in synthesis), and the two copies' `relu` is compared too.
- **Fourteenth row: no silent errors, desyncs, timeouts or hangs in 30,000.** That bounds the silent rate below
  about 0.01% (95% confidence). A 100,000-trial run (seeds 1000–1399) is next, for a tighter bound.
- **Fifteenth row, 1 silent error in 100,000, in `bias_en`:** the BIAS write's one-hot enable, live for one
  cycle between decode and write. A flip there either adds a second enable, writing `dat_q` into another
  half-word with fresh, matching parity, or drops the enable, losing the write. Parity can't see either.
  Since fixed: `bias_en` must be one-hot while `bias_pend` is set, and any single flip breaks that. It's reported
  as a BIAS error (`STATUS[6]`, reload BIAS), and `test_wb.bias_parity` covers both cases.
  - Checked with 1,000 trials on `bias_en` alone (`FI_SITE=bias_en`, seeds 2000–2003): 0 silent, 26 flagged,
    974 masked (the enable is only live during BIAS writes).
- Each campaign from the eighth through the thirteenth found one or two silent errors, each time a different single control
  flop. The remaining rate is in the 0.003–0.007% range, against 3% at the start.
- The last rows ran on Brown's Oscar cluster as Slurm arrays of 250-trial tasks, about 5 minutes each.
- **Corrected:** a flagged run with the right answer. That's a TMR repair, or a flip in a word that was rewritten before it mattered.

## Reset-tree transients

The upset campaign above flips stored bits. It never touched the reset tree, and the table above called it
"Caravel's problem". Since r14 it is ours: `rst_sync_tmr`'s voter drives `rst_n`, and since r19 each array row
has its own copy. In r20 that tree is **1,860 cells** (733 `buf_6`, 522 `buf_4`, 322 `clkbuf_8`, 119 `inv_2`, 70 hold
delay cells, 17 voters), 18,557 um^2, or **2.9% of the flop area**, driving the asynchronous clear of 17,004 of the
26,237 flops (`rsttree.py` on the r20 netlist). A strike on any of those cells is a glitch on a reset wire, and with
asynchronous reset every flop downstream clears at once, with no capture window.

`tb/test_set.py` pulls one reset net low for a short time at a random moment of the layer-2 run: either `rst_n`
(everything but the array rows) or one row's copy. Simulation clock 10 ns. Seeds 0–3; the last two rows rerun the
same glitch times as the two above them. In r20, a glitch on `rst_n` itself gave a wrong answer with no flag 31% of
the time (47 of 150).

| Design | Glitch | Trials | masked | corrected | detected | **silent (SDC)** | timeout |
|---|---|---|---|---|---|---|---|
| r20: async reset | 1 ns | 420 | 32.4% | 12.6% | 35.0% | **16.0%** (67) | 4.0% |
| sync reset (`always_ff @(posedge clk)`; only the synchronizer stays async) | 1 ns | 60 | 86.7% | 5.0% | 5.0% | **3.3%** | 0 |
| sync + `armed` (STATUS[13]) | 1 ns | 600 | 92.8% | 1.7% | 4.8% | **0.33%** (2, both row copies) | 0.3% |
| sync + `armed` | 3 ns | 300 | 82.0% | 5.0% | 11.7% | **0.67%** (2, both row copies) | 0.7% |
| **sync + `armed` + per-row `alive`** | 1 ns | 600 | 88.7% | 5.8% | 5.2% | **0 of 600** | 0.3% |
| **sync + `armed` + per-row `alive`** | 3 ns | 300 | 70.3% | 16.7% | 12.3% | **0 of 300** | 0.7% |
| **+ 7 block reset domains (r24 RTL)** | 1 ns | 1,200 | 90.4% | 6.4% | 2.9% | **0 of 1,200** | 0.25% |
| **+ 7 block reset domains (r24 RTL)** | 3 ns | 600 | 72.0% | 17.7% | 10.3% | **0 of 600** | 0 |

- **Synchronous reset.** A reset glitch then only matters if it overlaps a rising clock edge, like a glitch on any
  data wire: about width / period of the time (10% for 1 ns in simulation, 4% at the real 25 ns clock). It also
  removes the recovery/removal checks that set back r18c. `rst_sync_copy` stays asynchronous, so `wb_rst_i`
  still resets the chip without a clock.
- **`armed`.** A glitch that does land on an edge resets the NPU, error flags included, so nothing in STATUS
  says so. Firmware sets `armed` (CTRL[2]) before each layer run; any reset clears it. `npu_layer_run_safe` turns
  `armed = 0` into `NPU_FW_LOST`: re-send the tiles (the reset cleared the SRAM parity bits) and re-run.
  `test_firmware.firmware_recovery` glitches `rst_n` over an edge in the middle of the cloud-mask run and checks
  the outputs stay bit-exact.
- **Per-row `alive`.** A glitch on one row's reset copy clears that row's activations and weights but not
  `armed`, and the array checksum misses it when the row's ternary weights sum to 0 (the checksum's known blind
  spot). One flop per row on the row's own reset net, set by the same CTRL[2]; STATUS[13] is `armed` AND all rows.
- **Block reset domains (r24).** Synchronous reset puts `rst_n` on every flop's data path, and one net to ~17k
  flops cost r23 its setup margin (+0.14 ns). `rst_domain` gives the tag line, accumulator, checksum, postproc and
  `wb_npu`'s WMEM-parity, data and result banks a registered triple-voted copy each, with an `alive` flag on the
  copy's own net, ANDed into `STATUS[13]`. The campaign glitches those 7 nets too: 557 of the 1,800 trials hit one,
  none silent. r24's setup slack is +2.19 ns.
- **Cost of the flags:** `corrected` rises (6–17%) because a row reset that happened not to change any result
  still clears `alive`, and firmware re-runs the layer. That's a wasted run, not a wrong answer.
- **Not covered:** a glitch on a leaf buffer (up to 15 flops) clears a handful of flops without reaching `armed`
  or `alive`: the same as a multi-bit upset in one place, which the parity / checksum / TMR checks above already
  see most of the time. The test forces whole nets, the worst case.

## Clock-tree transients

The same kind of glitch on a clock buffer gives every flop below it an extra rising edge. Making the reset
synchronous can't help here, and `armed` doesn't see it because nothing resets. In r20 the clock tree is **3,102
cells** (2,845 `clkbuf_8`, 257 `clkbuf_16`), 45,587 um^2, **7.1% of the flop area**: 2.5 times the reset tree.
2,751 of them are leaf buffers driving 10 flops (median, max 14); the other 351 are the trunk and branches.

`tb/test_clk.py` adds one 1 ns pulse in the low half of a random cycle on `wb_npu`'s clock (seeds 1–2, 200 each).
RTL can only model the trunk: Icarus collapses a block's `clk` port into the same net, so the "branch" trials
also moved every flop (the test checks for that), and they count as trunk hits here.

| Design | Trials | masked | detected | **silent (SDC)** | WMEM flag X | desync | timeout |
|---|---|---|---|---|---|---|---|
| r22 RTL (sync reset, `armed`) | 400 | 92.3% | 1.3% | **1.5%** (6) | 5.0% (20) | 0 | 0 |
| **+ WRCNT** (executed-write counter, firmware compares) | 400 | 76.3% | 3.5% (+15.3% corrected) | **0 of 400** | 5.0% (20) | 0 | 0 |

- **WMEM flag X:** the final STATUS read came back with `STATUS[7]` (WMEM parity) and `STATUS[1]` unknown. The
  SRAM model shares the forced clock in this testbench and outputs X after the extra edge, and the parity check
  passes the X on. On the chip the SRAM is clocked at the wrapper, so an NPU trunk hit doesn't clock it; a
  wrapper-level hit gives a random word that byte parity mostly flags. Most of these are probably *detected*.
  None was a bus desync (the first version of the test counted them as one).
- In silicon a mid-cycle edge is worse than in zero-delay RTL: the capturing flops see half-settled data, so
  these numbers are a lower bound.
- **Not measured:** a leaf hit (about 10 neighbouring flops capture early). It needs the gate-level netlist. It
  looks like a local multi-bit upset, which parity / checksum / TMR mostly catch, **unless** the 3 copies of a
  TMR register share a leaf. Placement doesn't keep them apart today.

- **The 6 silent cases were all one duplicated PUSH:** one image's outputs off by exactly one tile's partial
  sums. The extra edge lands between the CPU's sampling edge and the next rising edge; the NPU executes the
  write and raises `ack` early, the real edge drops it before the CPU ever samples it, the CPU keeps `stb`
  high, and the NPU captures the same request again. Every check sees consistent data.
- **Fix: `WRCNT`** (0x038) counts executed writes. `npu_layer_run_safe` counts the writes it issues and
  compares after each run; a difference is `NPU_FW_DUP` and the layer re-runs. Refusing to re-capture until
  `stb` drops would prevent it outright, but it changes Wishbone behaviour for a master that issues
  back-to-back transfers, which hasn't been checked against Caravel's. "Corrected" rises to 15% because a
  harmless duplicate (a weight row written twice) also costs a re-run.

Still open, roughly by cost:
1. **Larger trunk buffers** (CTS root/branch cells `clkbuf_16`): more charge needed to upset them. Cheap in a
   config, but no Sky130 heavy-ion data to say how much it helps.
2. **Keep TMR copies on different clock leaves** (placement regions or `keep` groups), so one leaf hit can't
   corrupt 2 of 3 copies.
3. **Gate-level clock and reset campaign** on the final netlist (leaf hits, real delays). Slow (830k cells in
   Icarus), but the only way to measure items 1–2.

## Build order

Each item can be its own issue.

1. ~~**WMEM parity**~~: done. Byte parity in flip-flops (the stock SRAM has no spare column), checked on
   tile stream and bus reads, sticky `STATUS[7]`. Test: `test_wb.wmem_parity` (a `00`→`01` flip the `11` code misses).
   Note: after power-up the SRAM holds random data, so reading a word that was never written can flag a false error.
2. ~~**TMR the row-tag delay line**~~: done, valid bits included. Test: `test_core.tag_tmr_flip`.
3. ~~**Control state**~~: done, after the fault campaign proved the first analysis incomplete.
   - **What the first analysis got right:** a pending bit flipping 1→0 just re-runs the access, because the CPU still holds `stb`.
   - **What it missed:** a 0→1 flip **acks a request early with garbage data**. The CPU is then one ack out of step with the NPU (found by the 2,000-trial campaign).
   - **Fix:**
     - The 4 handshake bits (`ack`, `mem_pend`, `rd_pend`, `bias_pend`) are on `tmr_reg`. Each is a 1-cycle delay of a decode signal, so TMR drops straight in.
     - `ack` only fires while `stb`/`cyc` are held.
     - Firmware poll loops give up after `NPU_POLL_MAX` polls and return `NPU_FW_TIMEOUT`.
   - **Still unprotected:** `act` (a 0→1 flip repeats the last access). It feeds the timing-critical decode, so it stays single until the campaign says otherwise.
4. ~~**Error counter register**~~: done, `ERRCNT` at 0x034 (`test_wb.errcnt`). a saturating count of each error type, for telemetry. "How many flips per day in orbit" is the number the mission team actually wants.
5. **Fault-injection regression:**
   - A cocotb test that flips a random FF anywhere in `wb_npu` during a full MNIST run.
   - It checks that the result is either still correct or flagged in `STATUS`.
   - The fraction that's neither is our *silent data corruption* rate, the headline radiation number.
6. **Optional firmware re-run-and-compare** for the accumulator: costs time, not area.

Done: PP_CFG TMR, BIAS parity, per-source STATUS bits (#10), WMEM byte parity, row-tag TMR.
