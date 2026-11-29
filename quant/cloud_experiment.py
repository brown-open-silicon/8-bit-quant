"""Cloud-mask models for the chip: which ternary MLP is worth running on orbit?

    python quant/cloud_experiment.py [pixels.npz] [--quick] [--gpu] [--seeds=3]

--gpu trains with PyTorch (tnet_torch, same QAT and export) on all pixels for more
epochs, and adds the larger variants (GPU_VARIANTS).

Trains each variant (float and ternary QAT) on 80% of the subscenes, tests on the
other 20% (split by scene), and reports:
  acc3     per-pixel accuracy, clear / cloud / shadow
  cloud    per-pixel accuracy, cloud vs. not cloud (the decision that matters most)
  cover    mean absolute error of each test scene's cloud cover, in percentage points
           (what a "skip this image, it's cloudy" decision on orbit uses)
  tiles    16x16 weight tiles (the on-chip SRAM holds 16; more must stream)
The chosen model is exported for the RTL test (tb/vectors/cloud_mlp.json) and saved.
"""
import json
import sys
import time
from pathlib import Path

import numpy as np

import s2cloud
import tnet

ROOT = Path(__file__).resolve().parents[1]
VECTORS = ROOT / "tb" / "vectors"

# name, features, transform, hidden sizes, ternary
VARIANTS = [
    ("px-48x48",        "centre", "sqrt", [48, 48], True),
    ("px-48x48 float",  "centre", "sqrt", [48, 48], False),
    ("px-48x48 linear", "centre", "lin",  [48, 48], True),
    ("px-32x32",        "centre", "sqrt", [32, 32], True),
    ("px-64x64",        "centre", "sqrt", [64, 64], True),
    ("3x3-64x32",       "patch3", "sqrt", [64, 32], True),
    ("3x3-64x32 float", "patch3", "sqrt", [64, 32], False),
]
GPU_VARIANTS = [
    ("px-96x96",        "centre", "sqrt", [96, 96], True),
    ("px-64x64x64",     "centre", "sqrt", [64, 64, 64], True),
    ("px-128x128 float","centre", "sqrt", [128, 128], False),
    ("3x3-128x64",      "patch3", "sqrt", [128, 64], True),
    ("3x3-128x64x32",   "patch3", "sqrt", [128, 64, 32], True),
    ("3x3-256x128 float","patch3", "sqrt", [256, 128], False),
]
IDX_VARIANTS = [
    ("px-48x48 +idx",     "centre+idx", "sqrt", [48, 48], True),
    ("px-32x32 +idx",     "centre+idx", "sqrt", [32, 32], True),
    ("px-96x96 +idx",     "centre+idx", "sqrt", [96, 96], True),
    ("3x3-64x32 +idx",    "patch3+idx", "sqrt", [64, 32], True),
    ("3x3-128x64x32 +idx","patch3+idx", "sqrt", [128, 64, 32], True),
]
CHOSEN = "px-48x48"


def metrics(pred, y, scene):
    acc3 = (pred == y).mean()
    cloud = ((pred == 1) == (y == 1)).mean()
    cover = []
    for s in np.unique(scene):
        k = scene == s
        cover.append(abs((pred[k] == 1).mean() - (y[k] == 1).mean()) * 100)
    return acc3, cloud, float(np.mean(cover))


def run(path, quick=False, gpu=False, seeds=1, log=print):
    d = s2cloud.load(path)
    n_tr = 300_000 if quick or not gpu and len(d["y_train"]) > 1_000_000 else len(d["y_train"])
    n_tr = min(n_tr, len(d["y_train"]))
    rng = np.random.default_rng(0)
    tr = rng.permutation(len(d["y_train"]))[:n_tr]
    ytr, yte, ste = d["y_train"][tr], d["y_test"], d["s_test"]
    freq = np.bincount(ytr, minlength=3) / len(ytr)
    class_w = (1 / np.sqrt(freq)) / (1 / np.sqrt(freq)).mean()
    log(f"train {len(ytr):,} px, test {len(yte):,} px from {len(np.unique(ste))} scenes; "
        f"class mix clear/cloud/shadow = {np.round(freq, 3)}")
    rows, nets = [], {}
    if gpu:
        import tnet_torch
    only = next((a.split("=", 1)[1] for a in sys.argv if a.startswith("--only=")), None)
    todo = VARIANTS + (GPU_VARIANTS + IDX_VARIANTS if gpu else [])
    if only:
        todo = [v for v in todo if only in v[0]]
    for name, feat, tf, hidden, tern in todo:
        xtr = tnet.quantize_input(s2cloud.features(d["x_train"][tr], feat, tf)).astype(np.float32)
        xte = tnet.quantize_input(s2cloud.features(d["x_test"], feat, tf))
        sizes = [xtr.shape[1]] + hidden + [3]
        res = []
        t0 = time.time()
        for seed in range(seeds):
            if gpu:
                net = tnet_torch.train(sizes, xtr, ytr, epochs=3 if quick else 20, lr=3e-3,
                                       batch=4096, class_w=class_w, ternary=tern, seed=seed,
                                       log=lambda s: None)
            else:
                net = tnet.TernaryMLP(sizes, seed=seed)
                net.ternary = tern
                net.train(xtr, ytr, epochs=3 if quick else 8, lr=2e-3, batch=1024,
                          class_w=class_w, seed=seed, log=lambda s: None)
            model = net.export()
            if tern:
                pred, _ = tnet.int_forward(model, xte)        # the chip's integer arithmetic
            else:
                pred = net.predict(xte.astype(np.float32))
            res.append(metrics(pred, yte, ste))
            if seed == 0:
                nets[name] = (net, model, feat, tf)
        r = np.array(res)
        mu, sd = r.mean(0), r.std(0)
        rows.append((name, *mu, tnet.tiles(model), time.time() - t0))
        pm = (lambda i, f: f"{mu[i]:{f}} +-{sd[i]:{f}}") if seeds > 1 else (lambda i, f: f"{mu[i]:{f}}")
        log(f"  {name:18s} acc3 {pm(0, '.4f')}  cloud {pm(1, '.4f')}  cover {pm(2, '5.2f')} pp  "
            f"tiles {tnet.tiles(model):3d}  ({time.time() - t0:.0f} s)")
    return rows, nets, d


def export(model, feat, tf, d, n_px=32, path=VECTORS / "cloud_mlp.json"):
    """Pixels, weights and per-layer outputs for the RTL test (inputs padded to 16)."""
    xq = tnet.quantize_input(s2cloud.features(d["x_test"][:n_px], feat, tf))
    pred, outs = tnet.int_forward(model, xq)
    n_in = model["layers"][0]["q"].shape[1]
    xpad = np.zeros((n_px, n_in), np.int64)
    xpad[:, : xq.shape[1]] = xq
    layers = []
    for ly, real_out in zip(model["layers"], model["sizes"][1:]):
        codes = np.zeros(ly["q"].shape, np.int64)
        codes[ly["q"] == 1] = 1
        codes[ly["q"] == -1] = 2
        layers.append({"w": codes[:real_out].tolist(), "m": ly["m"], "sh": ly["sh"],
                       "b": ly["b"][:real_out].tolist(), "relu": ly["relu"]})
    out = {"x": xpad.tolist(), "layers": layers,
           "outs": [o[:, : len(l["w"])].tolist() for o, l in zip(outs, layers)],
           "pred": pred.tolist(), "label": d["y_test"][:n_px].tolist(),
           "features": feat, "transform": tf, "classes": s2cloud.CLASSES}
    path.write_text(json.dumps(out))
    print(f"wrote {path} ({n_px} pixels, {len(layers)} layers)")


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    rows, nets, d = run(args[0] if args else s2cloud.PIXELS, quick="--quick" in sys.argv,
                        gpu="--gpu" in sys.argv,
                        seeds=int(next((a.split("=")[1] for a in sys.argv if a.startswith("--seeds=")), 1)))
    if CHOSEN in nets:
        net, model, feat, tf = nets[CHOSEN]
        export(model, feat, tf, d)
        np.savez(ROOT / "data" / "cloud_mlp.npz",
                 **{f"q{i}": ly["q"] for i, ly in enumerate(model["layers"])},
                 **{f"b{i}": ly["b"] for i, ly in enumerate(model["layers"])},
                 ms=np.array([[ly["m"], ly["sh"]] for ly in model["layers"]]))
