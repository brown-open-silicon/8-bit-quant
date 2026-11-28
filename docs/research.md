# Research notes

Background research behind design decisions on the reference branch. Gathered November 2026 from public
sources (links inline). Anything marked *unverified* could not be confirmed from a primary source.

## 1. How often will this chip get hit?

**There is no published radiation data for SKY130.** No heavy-ion, proton, neutron, latch-up or total-dose
results were found for its flip-flops, the OpenRAM SRAM macro, or any Caravel test chip. Treat the process as
uncharacterized. The only related items:

- A 2024 conference paper (GLSVLSI) analyzes single-event transients in common SKY130 logic cells, probably in
  simulation. Only the title was visible.
- [sky130RHBDlib](https://github.com/stineje/sky130RHBDlib), an open "radiation hardened by design" cell
  library for SKY130. It's a work in progress with no beam data.
- The OpenRAM macros work in silicon ([paper](https://escholarship.org/content/qt9dc0v8g3/qt9dc0v8g3.pdf)),
  but are reported reliable only up to about 40 MHz, which is our clock.

**Estimate from other 130 nm processes:**
- **Rates used:** in-flight SRAM measurements in low Earth orbit range from about 1e-7 to 2e-6 upsets/bit/day.
  For example, a 16 Mbit SRAM at 1,025 km saw 2.3e-6/bit/day, 97% of it in the South Atlantic Anomaly
  ([source](https://agupubs.onlinelibrary.wiley.com/doi/10.1029/2025SW004608)).
- **For our 33.6k state bits:** that's about **0.003 to 0.03 upsets per day**, roughly one a month to one a
  year.
- **Worst cases:** a solar particle event is 10 to 100 times higher for a few days. An unshielded simulated
  worst case is about 0.6 per day.

What that means for the design:

- **The protection level is about right.** Upsets will be rare, so detect-and-retry, which is what most of our
  checks do, is enough. We don't need correction everywhere.
- **Errors can pile up.** At these rates two upsets landing in the same protected word before it's rewritten is
  very unlikely, but not impossible over a long mission.
  - TMR registers already self-repair every clock.
  - Parity-protected storage (weight SRAM, BIAS, accumulator) is fixed by rewriting it, which firmware does
    every layer.
  - A periodic weight reload is the cheap form of scrubbing.
- **Multi-bit upsets in the SRAM** could defeat byte parity if two bits of one byte sit next to each other in
  the array. Checked in the macro's own netlist (`sky130_sram_1kbyte_1rw1r_32x256_8.spice` in the PDK):
  - It stores 2 words per physical row (`words_per_row: 2`, 64 columns). Column 2i holds bit i of one word and
    column 2i+1 bit i of the other (`column_mux_array`: `XXMUX0 bl_0 → bl_out_0 sel_0`,
    `XXMUX1 bl_1 → bl_out_0 sel_1`).
  - So side-by-side cells always belong to different words. A two-cell upset along a row, or any upset across
    rows (different rows are different addresses), leaves one flipped bit per word, and byte parity catches it.
  - **Gap:** an upset three or more cells wide along a row flips bits i and i+1 of the same word. Inside one
    byte that's two flips, which parity misses. This assumes the layout keeps netlist column order, which is
    how OpenRAM places the columns.
  - Our parity bits are in flip-flops, not in the SRAM, so they're never hit by the same particle as the data.
- **Latch-up is an open question,** not a known problem: there's no SKY130 latch-up data at all. A flight unit
  needs a current-limited, power-cycling supply on the board and its own heavy-ion latch-up test.

## 2. Checking the systolic array

Our checksum (`rtl/abft_check.sv`) is the classic row/column checksum idea for matrix operations (Huang and
Abraham, IEEE Trans. Computers, 1984), applied in hardware at the array edges. The closest published hardware
designs:

- **Error checking for sparse systolic tensor arrays**, [arXiv:2402.10850](https://arxiv.org/abs/2402.10850),
  2024.
  - It's weight-stationary, with a checksum at the edges: 74–81% single-fault detection for 1.1–5% area.
  - It shares our gap: a flipped activation in the horizontal pass-through registers can cancel out.
- **A Google patent on systolic-array error checking**, [US11853156](https://patents.google.com/patent/US11853156).
  - Checksums are computed on both input sides as data streams in, and the output row and column checksums are
    compared.
  - The part we read doesn't cover the pass-through registers.
- **Software versions** for convolutions:
  - [FT-CNN](https://arxiv.org/abs/2003.12203): 4–8% overhead.
  - [NVIDIA's convolution error detection](https://arxiv.org/abs/2006.04984): 6–23% runtime.

**The activation gap, and the fix we used:**
- **Why the checksum misses it:** a flip at PE(k,n) changes the output sum by δ·Σ_{n'>n} W[k][n']. With
  ternary weights that sum is often zero.
- **Fixes that don't fully work:**
  - A checksum column doesn't help, because what's left over can still be zero.
  - A position-weighted second checksum only makes a miss rarer.
- **What we did:** carry a parity bit beside each activation through the skew and pass-through registers, and
  check it where the activation leaves the east edge.
  - It catches any single flip, whatever the weights are.
  - Cost: about 380 flip-flops (`array_ternary.sv`, `g_apar`).
  - Test: `test_core.arr_checksum`, which includes an all-zero-weights case the checksum can't see.

**Postproc (the last silent errors in the fault campaign):**
- **Mod-3 residue check:** every single-bit error changes a value by ±2^k, and 2^k mod 3 is never 0, so it
  catches all of them.
  - It can check the multiply, bias add and shift ([NASA report on low-cost residue codes](https://ntrs.nasa.gov/api/citations/19790022776/downloads/19790022776.pdf)).
  - Saturation needs a duplicated comparator.
- **Duplicate-and-compare:** simpler, but doubles postproc area.
- **Next step for us:** postproc is one lane wide, so duplicating that lane is small. Measure the area first.

## 3. Getting to tape-out

**Shuttles (ChipFoundry chipIgnite, which runs Caravel since Efabless shut down):**
- **Price:** $14,950 per tapeout, still on SKY130 ([chipfoundry.io](https://chipfoundry.io)).

| Shuttle | Commitment | Tapeout | Parts |
|---|---|---|---|
| CI2612 | 2026-11-04 (passed) | 2026-12-07 | 2027-05-25 |
| **CI2705** | **2027-03-20** | 2027-05-19 | 2027-11-03 |
| CI2709 | 2027-07-24 | 2027-09-22 | 2028-03-08 |

- **A shuttle only runs if at least half of it fills.** The go decision comes about two months before the
  deadline.

**Precheck and wrapper** ([caravel_user_project](https://github.com/chipfoundry/caravel_user_project),
[cf-precheck](https://github.com/chipfoundry/cf-precheck)):
- **Flow:** ChipFoundry's LibreLane fork and the `cf` CLI (`cf harden`, `cf verify`, `cf precheck`).
- **Wrapper:**
  - The die is fixed at 2.92 × 3.52 mm from a template DEF.
  - Our macro comes in as a black box with its LEF and GDS.
  - Power hooks up through `PDN_MACRO_CONNECTIONS` (vccd1/vssd1).
- **What precheck checks:** cell names, GPIO defines, power grid, metal, XOR, KLayout DRC, density, pin labels,
  output-enables and LVS.
  - **It does not run STA.** Caravel has a separate 3-corner STA script.
  - *Unverified:* whether ChipFoundry treats that STA as a gate for tapeout.

**Timing at the wrapper boundary** (from the template's `signoff.sdc`, 40 MHz):

| Signal | Delay max / min (ns) |
|---|---|
| `wbs_cyc_i` (input) | 4.74 / 1.69 |
| `wbs_stb_i` (input) | 4.13 / 1.86 |
| `wbs_we_i` (input) | 3.74 / 1.65 |
| `wbs_adr_i` (input) | 3.89 / 0.79 |
| `wbs_dat_i` (input) | 4.61 / 1.04 |
| `wbs_sel_i` (input) | 3.17 / 1.19 |
| `wbs_ack_o` (output) | 8.41 / 1.37 |
| `wbs_dat_o` (output) | 3.62 / 1.13 |

- **Other settings:**
  - Output load: 0.19 pF.
  - Clock source latency: 5.57 / 4.65 ns.
  - Max transition (`MAX_TRANSITION_CONSTRAINT`): **1.5 ns**.

What that means for us:
- **Slew:** our block flow uses a 0.75 ns slew limit. Against Caravel's 1.5 ns, most of our ~20k slow-corner slew
  violations (median 0.93 ns) go away.
- **Boundary delays:** using these delays in our own SDC replaces the tool's 5 ns default, which caused the hold
  violations on the input pins.
- **Deadline:** CI2705 (commitment 2027-03-20) is the realistic target.

**Fallbacks:**
- **Tiny Tapeout:** tiles are about 160 × 100 µm, far too small for this design.
- **wafer.space GF180 slots:** about $2–8k. They'd mean porting to GF180, SRAM included.
- **IHP SG13G2 open runs:** free runs for designs under about 2 mm², and paid runs from about €3,500.
