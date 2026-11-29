# Models

What the chip runs. MNIST (`quant/mnist.py`) was a placeholder to get the pipeline working end to end. The first
real workload is **cloud masking on Sentinel-2 images**.

## Why cloud masking

- **It's a real on-board job.** Satellites throw away or blank cloudy pixels before downlink, because bandwidth
  is the bottleneck. ESA's Φ-sat-1 flew this as CloudScout: a 2.1 MB FP16 CNN on a 1.8 W Myriad 2, 92% accurate
  ([paper](https://mdpi.com/2072-4292/12/14/2205)).
- **It fits this chip.**
  - One pixel's 13 spectral bands, padded to 16, are exactly one input vector of the 16-wide array. The CPU only
    packs bytes (no im2col), and a small MLP fits in the 1 KB weight SRAM.
  - The per-pixel result is a mask, not just a "cloudy image" flag, so clouds can be blanked before compression.
- **The data is open:**
  - Sentinel-2 Cloud Mask Catalogue ([zenodo 4172871](https://zenodo.org/records/4172871), CC BY 4.0).
  - 513 subscenes, 1022 × 1022 pixels at 20 m, all 13 L1C bands.
  - Each pixel hand-labelled clear / cloud / shadow.
- **What's already published:** we found no ternary or binary-weight result for cloud masking. Other per-pixel
  methods score about 91–94%: decision trees on S2 bands about 91% on 6 classes (Hollstein 2016), Fmask about 94%.

## Pipeline

| File | What |
|---|---|
| `quant/s2cloud.py` | samples 4,000 labelled pixels per subscene (with their 3 × 3 neighbourhood) into one npz; splits train/test **by scene** |
| `quant/tnet.py` | ternary MLPs of any depth: QAT for weights (BitNet absmean, straight-through) and int8 hidden activations; bit-exact integer export and inference |
| `quant/tnet_torch.py` | the same training on a GPU (Oscar `-p gpu`, NGC PyTorch container); exports through `tnet` |
| `quant/cloud_experiment.py` | trains every variant, reports the table below, exports `tb/vectors/cloud_mlp.json` |
| `tb/test_wb.py` `cloud_model` | runs the exported model over Wishbone on the RTL; every layer must match Python bit for bit |

Inputs: TOA reflectance → square root (spreads the dark end: water, shadow) → int8 0..127. The CPU does this per
band before writing `A_VEC`.

## Results

Train 1.64 M pixels from 411 scenes, test 408 k pixels from 102 other scenes. Ternary rows are scored with the
chip's integer arithmetic (`tnet.int_forward`), not the float simulation. Mean ± standard deviation over 3
training seeds (GPU, 20 epochs). "Float" means float weights; hidden activations are int8 in every row.

| Model | Weights | Clear / cloud / shadow | Cloud vs. not | Scene cloud-cover error | 16 × 16 tiles |
|---|---|---|---|---|---|
| pixel, 13 → 32 → 32 → 3 | ternary | 89.7 ± 0.1% | 91.8 ± 0.1% | 8.0 pp | 8 |
| pixel, 13 → 48 → 48 → 3 | ternary | 89.4 ± 0.3% | 91.7 ± 0.3% | 8.1 pp | 15 (fits on chip) |
| pixel, 13 → 48 → 48 → 3 | float | 91.0 ± 0.7% | 93.4 ± 0.5% | 6.2 pp | — |
| pixel, 13 → 96 → 96 → 3 | ternary | 90.6 ± 0.2% | 92.8 ± 0.1% | 7.0 pp | 48 |
| pixel, 13 → 128 → 128 → 3 | float | 91.7 ± 0.3% | 94.0 ± 0.2% | 5.4 pp | — |
| 3 × 3, 117 → 64 → 32 → 3 | ternary | 91.1 ± 0.4% | 93.3 ± 0.4% | 6.4 pp | 42 |
| 3 × 3, 117 → 128 → 64 → 3 | ternary | 91.7 ± 0.2% | 93.9 ± 0.1% | 5.8 pp | 100 |
| 3 × 3, 117 → 128 → 64 → 32 → 3 | ternary | **91.9 ± 0.2%** | **94.2 ± 0.2%** | 5.5 pp | 106 |
| 3 × 3, 117 → 256 → 128 → 3 | float | 91.1 ± 0.4% | 94.2 ± 0.1% | 5.1 pp | — |

What this says:
- **Small models pay for ternary.** At 48 × 48 per pixel, ternary loses 1.7 points (91.7% vs. 93.4%). A
  single-seed run had shown "under a point", and the seeds corrected it.
- **Size buys it back.** The best ternary model (3 × 3 input, 128 → 64 → 32) matches the best float one at 94.2%.
  That's Fmask's level, with about 100 tiles (26 KB of ternary weights, so weights stream).
- **Neighbours beat width.** At about 42 tiles, 3 × 3 input (93.3%) beats a wider per-pixel net (92.8% at 48 tiles).
- **Shadow is the hard class.** It's 1.4% of pixels.
- **Square root vs. linear input:** no clear difference (91.7 ± 0.3% vs. 92.2 ± 0.7%). Square root stays for now.

**On the RTL** (`test_wb.cloud_model`, pixel 13 → 48 → 48 → 3):
- 16 pixels bit-exact through the bus, weights from the SRAM buffer.
- 713 cycles per pixel at 40 MHz is 17.8 µs per pixel, about 19 s for a 1022 × 1022 subscene.
- Most of that is the CPU writing inputs and reading results over the bus, not compute.

## Hard cases and bit flips

`quant/cloud_analysis.py` (GPU, one seed). Both models are scored by the dataset's scene tags, cloud vs. not, on
the 102 test scenes.

| Tag (test scenes) | pixel 48 × 48 | 3 × 3 64 × 32 |
|---|---|---|
| all | 91.7% | 93.0% |
| snow/ice (23) | 87.1% | 87.8% |
| open water (26) | 86.4% | 89.8% |
| thin cloud (43) | 87.7% | 88.2% |
| isolated cloud (36) | 89.0% | 88.9% |
| hills/mountains (12) | 90.5% | 92.0% |
| forest/jungle (17) | 93.9% | 93.4% |
| desert/barren (18) | 95.5% | 96.0% |
| urban (8) | 96.7% | 97.3% |

- **The weak spots are snow, water and thin cloud.** Snow and cloud are both bright; thin cloud over water is
  faint.
  - CloudScout's 67% was on its own 24-image hard set, so the numbers aren't directly comparable.
  - Snow vs. cloud is what the SWIR bands (B11, B12) separate. The models already see them, so more capacity, or
    a feature like NDSI, is the next thing to try.
- **Bright desert is fine.** 96%.

**Weight bit flips** (each stored bit flips with probability p, 5 trials, pixel 48 × 48):

| p (per bit) | with `11` read as 0 (the chip) | without |
|---|---|---|
| 1e-4 | 91.7% | 91.7% |
| 1e-3 | 91.8% | 91.8% |
| 1e-2 | 90.6% | 91.5% |
| 3e-2 | 87.7% | 80.9% |

- **No loss below 1e-3.** That's about a million times the expected orbital upset rate
  ([research.md](research.md)), before the SRAM's parity catches anything.
- **Detection only matters at extreme rates.** At 3e-2, reading `11` as 0 is worth 7 points. At 1e-2 the two are
  within trial noise (5 trials).

**Spectral indices don't help** (3 seeds). NDSI, NDVI and NDWI were tried in the three input slots a pixel
leaves free:

| Model | without | with indices |
|---|---|---|
| pixel 48 × 48 | 91.7 ± 0.3% | 91.4 ± 0.1% |
| pixel 96 × 96 | 92.8 ± 0.1% | 92.9 ± 0.3% |
| 3 × 3 64 × 32 | 93.3 ± 0.4% | 93.4 ± 0.2% |
| 3 × 3 128 × 64 × 32 | 94.2 ± 0.2% | 93.9 ± 0.2% |

All within noise. The bands already carry what the ratios do, and the network learns its own band
combinations. The `+idx` feature code stays in `s2cloud.py` for reference.

**Longer training helps; distillation barely does** (`quant/cloud_distill.py`, 3 seeds). The teacher is a float
3 × 3 117 → 256 → 128 → 3 (93.7%). "Teacher weight" is how much of the loss is matching its softened outputs.

| Student (ternary) | 20 epochs | 40 epochs | 40 epochs, teacher weight 0.5 | 40 epochs, teacher weight 0.8 |
|---|---|---|---|---|
| pixel 48 × 48 (15 tiles, on chip) | 91.7 ± 0.3% | 92.4 ± 0.3% | 92.1 ± 0.3% | **92.5 ± 0.2%** |
| 3 × 3 64 × 32 (42 tiles) | 93.3 ± 0.4% | 93.8 ± 0.4% | 93.6 ± 0.4% | **94.0 ± 0.1%** |

- **Twice the epochs is worth 0.5–0.7 points.**
- **The teacher at weight 0.8 adds about 0.1–0.2**, within noise, though the seeds agree more closely.
- **The 42-tile ternary model now matches its float teacher.**

**80 epochs** (3 seeds; this run's float teacher scored 94.1%):

| Student (ternary) | 80 epochs | 80 epochs, teacher weight 0.8 |
|---|---|---|
| pixel 48 × 48 (15 tiles, on chip) | 92.8 ± 0.2% | **93.0 ± 0.1%** |
| 3 × 3 64 × 32 (42 tiles) | 93.9 ± 0.1% | **94.2 ± 0.3%** |

**Flight recipe:** 80 epochs, distilled from the float 3 × 3 teacher at weight 0.8 (`cloud_distill.py --export`).
- **The on-chip model reaches 93.0%.** That's 0.4 points behind its float version, and above CloudScout's 92%.
- **The 42-tile model matches the best float model** at 94.2%.

## Next

1. **Throughput:** the C firmware (`firmware/cloud_mask.c`, `test_firmware.firmware_cloud_mask`) runs the
   pixel model at 646 cycles per pixel with the weights resident in the SRAM. That's 16.1 µs per pixel, about
   17 s per subscene. Re-sending the weights every batch costs 690 cycles per pixel.
   - Almost all of it is bus traffic: activations written to `A_VEC` and read back between layers.
   - The next step is hardware: let one layer's int8 outputs feed the next layer's inputs on chip.
2. **Pick the flight model:** pixel 48 × 48 (on-chip weights, fastest, 93.0%) vs. 3 × 3 64 × 32 (94.2%, 42
   tiles, so weights stream). The cost of streaming is measured on the RTL next.
3. **Snow and water:** more capacity, or distillation from a float teacher, for the 87% cases above.
