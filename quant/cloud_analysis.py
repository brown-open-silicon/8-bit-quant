"""Where do the cloud models fail, and how do they hold up to weight bit flips?

    python quant/cloud_analysis.py <pixels.npz> <classification_tags.csv> [--gpu]

1. Per-tag accuracy on the test scenes (surface and cloud tags from the dataset's
   classification_tags.csv): snow/ice, desert, thin cloud... CloudScout fell to 67%
   on its hard set (snow, ice, fog).
2. Weight bit flips: every stored 2-bit code flips each bit with probability p, as in
   quant/experiment.py. With detection, code 11 (impossible) is read as 0, as the
   chip does; without, it's read as -1.
"""
import csv
import sys

import numpy as np

import qlib
import s2cloud
import tnet

MODELS = [("px-48x48", "centre", [48, 48]), ("3x3-64x32", "patch3", [64, 32])]
TAGS = ["snow/ice", "desert/barren", "urban/developed", "open_water", "hills/mountains",
        "forest/jungle", "thin", "thick", "low", "high", "isolated", "extended"]
P_FLIP = [1e-4, 1e-3, 1e-2, 3e-2]


def tag_table(csv_path, names):
    rows = {r["scene"]: r for r in csv.DictReader(open(csv_path))}
    return {t: np.array([int(float(rows.get(n, {}).get(t, 0) or 0)) for n in names], bool) for t in TAGS}


def flipped_model(model, p, rng, detect):
    out = {**model, "layers": []}
    for ly in model["layers"]:
        codes = qlib.flip_bits(qlib.encode(ly["q"], "ternary"), "ternary", p, rng)
        q, _ = qlib.decode(codes, "ternary", detect=detect)
        out["layers"].append({**ly, "q": q})
    return out


def main(pix, tags_csv, gpu=False):
    d = s2cloud.load(pix)
    tags = tag_table(tags_csv, d["names"])
    yte, ste = d["y_test"], d["s_test"]
    freq = np.bincount(d["y_train"], minlength=3) / len(d["y_train"])
    cw = (1 / np.sqrt(freq)) / (1 / np.sqrt(freq)).mean()
    rng = np.random.default_rng(1)
    for name, feat, hidden in MODELS:
        xtr = tnet.quantize_input(s2cloud.features(d["x_train"], feat))
        xte = tnet.quantize_input(s2cloud.features(d["x_test"], feat))
        sizes = [xtr.shape[1]] + hidden + [3]
        if gpu:
            import tnet_torch
            net = tnet_torch.train(sizes, xtr, d["y_train"], epochs=20, lr=3e-3, batch=4096,
                                   class_w=cw, log=lambda s: None)
        else:
            net = tnet.TernaryMLP(sizes).train(xtr.astype(np.float32), d["y_train"], epochs=8,
                                               class_w=cw, log=lambda s: None)
        model = net.export()
        pred, _ = tnet.int_forward(model, xte)
        ok = (pred == 1) == (yte == 1)
        print(f"\n{name}: cloud-vs-not {ok.mean():.4f} on {len(np.unique(ste))} test scenes")
        print("  by tag (test scenes with the tag): cloud-vs-not accuracy")
        for t in TAGS:
            k = tags[t][ste]
            if k.sum():
                print(f"    {t:16s} {ok[k].mean():.4f}  ({len(np.unique(ste[k]))} scenes)")
        print("  weight bit flips: cloud-vs-not accuracy (mean of 5 trials)")
        for p in P_FLIP:
            r = []
            for det in (True, False):
                accs = [((tnet.int_forward(flipped_model(model, p, rng, det), xte)[0] == 1) ==
                         (yte == 1)).mean() for _ in range(5)]
                r.append(np.mean(accs))
            print(f"    p = {p:.0e}: with 11-detection {r[0]:.4f}, without {r[1]:.4f}")


if __name__ == "__main__":
    a = [x for x in sys.argv[1:] if not x.startswith("--")]
    main(a[0], a[1], gpu="--gpu" in sys.argv)
