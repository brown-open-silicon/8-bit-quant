"""Distillation: can a big float teacher close the ternary gap of the on-chip model?

    python quant/cloud_distill.py <pixels.npz>      (GPU: tnet_torch)

Teacher: float 3x3 117 -> 256 -> 128 -> 3 (94.2%). Students: ternary pixel 13 -> 48 -> 48 -> 3
(15 tiles, the on-chip model; 91.7% without a teacher) and 3x3 64 x 32 (42 tiles).
Students are scored with the chip's integer arithmetic. 3 seeds each.
"""
import sys

import numpy as np

import cloud_experiment as ce
import s2cloud
import tnet
import tnet_torch


RUNS = [(0.0, 40), (0.5, 40), (0.8, 40)]     # (distillation weight, epochs); --long: 80 epochs


def main(path):
    d = s2cloud.load(path)
    ytr, yte, ste = d["y_train"], d["y_test"], d["s_test"]
    freq = np.bincount(ytr, minlength=3) / len(ytr)
    cw = (1 / np.sqrt(freq)) / (1 / np.sqrt(freq)).mean()
    feat = lambda x, k: tnet.quantize_input(s2cloud.features(x, k))
    xt_tr, xt_te = feat(d["x_train"], "patch3"), feat(d["x_test"], "patch3")
    teacher = tnet_torch.train([117, 256, 128, 3], xt_tr, ytr, epochs=20, lr=3e-3, class_w=cw,
                               ternary=False, log=lambda s: None)
    tl = tnet_torch.logits(teacher, xt_tr)
    acc = ce.metrics(teacher.predict(xt_te.astype(np.float32)), yte, ste)[1]
    print(f"teacher float 3x3 256x128: cloud {acc:.4f}")
    for name, kind, hidden in [("px-48x48", "centre", [48, 48]), ("3x3-64x32", "patch3", [64, 32])]:
        xtr, xte = feat(d["x_train"], kind), feat(d["x_test"], kind)
        for alpha, epochs in RUNS:
            r = []
            for seed in range(3):
                net = tnet_torch.train([xtr.shape[1]] + hidden + [3], xtr, ytr, epochs=epochs, lr=3e-3,
                                       class_w=cw, seed=seed, teacher=tl if alpha else None,
                                       kd_alpha=alpha, log=lambda s: None)
                pred, _ = tnet.int_forward(net.export(), xte)
                r.append(ce.metrics(pred, yte, ste))
            r = np.array(r)
            print(f"  {name:10s} alpha {alpha:.1f} {epochs} ep: cloud {r[:, 1].mean():.4f} +-{r[:, 1].std():.4f}"
                  f"  acc3 {r[:, 0].mean():.4f}  cover {r[:, 2].mean():.2f} pp", flush=True)


def export_flight(path):
    """The flight recipe: ternary pixel 13 -> 48 -> 48 -> 3, 80 epochs, distilled from the
    float 3x3 teacher (weight 0.8). Exports tb/vectors/cloud_mlp.json and the weights."""
    d = s2cloud.load(path)
    ytr = d["y_train"]
    freq = np.bincount(ytr, minlength=3) / len(ytr)
    cw = (1 / np.sqrt(freq)) / (1 / np.sqrt(freq)).mean()
    feat = lambda x, k: tnet.quantize_input(s2cloud.features(x, k))
    xt_tr = feat(d["x_train"], "patch3")
    teacher = tnet_torch.train([117, 256, 128, 3], xt_tr, ytr, epochs=20, lr=3e-3, class_w=cw,
                               ternary=False, log=lambda s: None)
    tl = tnet_torch.logits(teacher, xt_tr)
    xtr, xte = feat(d["x_train"], "centre"), feat(d["x_test"], "centre")
    net = tnet_torch.train([13, 48, 48, 3], xtr, ytr, epochs=80, lr=3e-3, class_w=cw,
                           teacher=tl, kd_alpha=0.8, log=lambda s: None)
    model = net.export()
    pred, _ = tnet.int_forward(model, xte)
    print("flight model:", ce.metrics(pred, d["y_test"], d["s_test"]))
    ce.export(model, "centre", "sqrt", d)


if __name__ == "__main__":
    if "--export" in sys.argv:
        export_flight(sys.argv[1])
        sys.exit()
    if "--long" in sys.argv:
        RUNS = [(0.0, 80), (0.8, 80)]
    main(sys.argv[1])
