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
chip's integer arithmetic (`tnet.int_forward`), not the float simulation. One training run each (seed 0); a
3-seed sweep is next, so treat differences under about a point as noise.

| Model | Weights | Clear / cloud / shadow | Cloud vs. not | Scene cloud-cover error | 16 × 16 tiles |
|---|---|---|---|---|---|
| pixel, 13 → 48 → 48 → 3 | ternary | 89.4% | 91.7% | 8.0 pp | 15 (fits on chip) |
| pixel, 13 → 48 → 48 → 3 | float | 90.2% | 92.1% | 7.5 pp | — |
| pixel, 13 → 32 → 32 → 3 | ternary | 89.9% | 92.0% | 7.8 pp | 8 |
| pixel, 13 → 64 → 64 → 64 → 3 | ternary | 90.7% | 92.7% | 7.1 pp | 40 |
| pixel, 13 → 128 → 128 → 3 | float | 91.7% | 93.8% | 5.7 pp | 80 |
| 3 × 3, 117 → 64 → 32 → 3 | ternary | 91.4% | 93.7% | 6.0 pp | 42 |
| 3 × 3, 117 → 128 → 64 → 3 | ternary | **91.8%** | **94.0%** | 5.8 pp | 100 |
| 3 × 3, 117 → 256 → 128 → 3 | float | 91.6% | 94.3% | 5.0 pp | 264 |

What this says:
- **Ternary costs well under a point** at the same size.
- **The pixel's neighbours help more than width.** 3 × 3 input adds about 2 points; widening a per-pixel net
  adds less.
- **Shadow is the hard class.** It's 1.4% of pixels.

**On the RTL** (`test_wb.cloud_model`, pixel 13 → 48 → 48 → 3):
- 16 pixels bit-exact through the bus, weights from the SRAM buffer.
- 713 cycles per pixel at 40 MHz is 17.8 µs per pixel, about 19 s for a 1022 × 1022 subscene.
- Most of that is the CPU writing inputs and reading results over the bus, not compute.

## Next

1. **Seeds:** a 3-seed sweep (running) for error bars.
2. **Throughput:**
   - Keep the weights resident across batches; today the driver re-stores tiles for every 16 pixels.
   - Measure the firmware (C) path, not just the Python driver.
3. **Pick the flight model:** pixel 48 × 48 (on-chip weights, fastest) vs. 3 × 3 64 × 32 (two points better,
   weights stream).
4. **Hard cases:** accuracy on the dataset's snow/ice, thin-cloud and bright-desert tags. These are where
   CloudScout fell to 67%.
5. **Bit-flip robustness:** flip stored weights as in `experiment.py` and measure accuracy, with and without the
   `11` detection.
