"""Ternary MLPs of any depth for the chip: training (QAT) and bit-exact integer export.

Generalizes the 2-layer MNIST code in mnist.py / experiment.py. Every layer is
    acc = x_int8 @ W_ternary^T            (the 16x16 array, tiled; int32)
    y   = requant(acc, m, b, sh, relu)    (postproc: multiply, bias, round, shift)
Hidden layers end in ReLU + int8, the last layer keeps the int32 "wide" result
(logits). Layer widths are padded to multiples of 16 for the array.

Quantization-aware training, both kinds the chip needs:
  - weights: BitNet b1.58 absmean ternarization, straight-through gradients
  - hidden activations: fake int8 (round, clamp 0..127) with a scale calibrated
    from a running high percentile, frozen for the last epochs
"""
import numpy as np

import qlib

N = 16


def ternarize(w):
    s = np.abs(w).mean() + 1e-12
    return np.clip(np.round(w / s), -1, 1) * s


def pad16(n):
    return -(-n // N) * N


class TernaryMLP:
    def __init__(self, sizes, seed=0):
        """sizes = [inputs, hidden..., outputs] (real sizes; padding happens on export)."""
        self.sizes = sizes
        rng = np.random.default_rng(seed)
        self.W = [rng.normal(0, np.sqrt(2 / a), (b, a)).astype(np.float32)
                  for a, b in zip(sizes[:-1], sizes[1:])]
        self.b = [np.zeros(b, np.float32) for b in sizes[1:]]
        self.sa = [1.0 / 127] + [None] * (len(sizes) - 2)   # activation scales; [0] = input
        self.ternary = True

    # ---- float forward with fake quantization (training and quick eval)
    def forward(self, xq, train=False, pct=99.9, mom=0.9):
        """xq: int8-valued inputs (0..127) as float. Returns logits and a cache."""
        a = xq * self.sa[0]
        cache = []
        L = len(self.W)
        for l in range(L):
            Wq = ternarize(self.W[l]) if self.ternary else self.W[l]
            z = a @ Wq.T + self.b[l]
            cache.append((a, Wq, z))
            if l < L - 1:
                h = np.maximum(z, 0)
                if train and self.calibrating:
                    s = max(np.percentile(h, pct), 1e-6) / 127
                    self.sa[l + 1] = s if self.sa[l + 1] is None else mom * self.sa[l + 1] + (1 - mom) * s
                s = self.sa[l + 1]
                if s is not None:
                    a = np.clip(np.round(h / s), 0, 127) * s
                    cache[-1] = cache[-1] + (h < 127 * s,)
                else:
                    a = h
                    cache[-1] = cache[-1] + (np.ones_like(h, bool),)
        return z, cache

    def train(self, x, y, epochs=6, lr=3e-3, batch=1024, seed=0, class_w=None,
              calib_epochs=None, x_val=None, y_val=None, log=print):
        rng = np.random.default_rng(seed)
        params = self.W + self.b
        m1 = [np.zeros_like(p) for p in params]
        m2 = [np.zeros_like(p) for p in params]
        t = 0
        calib_epochs = epochs - 2 if calib_epochs is None else calib_epochs
        L = len(self.W)
        for ep in range(epochs):
            self.calibrating = ep < calib_epochs
            lr_ep = lr * (0.5 * (1 + np.cos(np.pi * ep / epochs)))
            order = rng.permutation(len(x))
            for i in range(0, len(x), batch):
                idx = order[i:i + batch]
                z, cache = self.forward(x[idx], train=True)
                p = np.exp(z - z.max(1, keepdims=True))
                p /= p.sum(1, keepdims=True)
                g = p
                g[np.arange(len(idx)), y[idx]] -= 1
                if class_w is not None:
                    g *= class_w[y[idx]][:, None]
                g /= len(idx)
                gW, gb = [None] * L, [None] * L
                for l in range(L - 1, -1, -1):
                    a, Wq, zl = cache[l][:3]
                    gW[l] = g.T @ a
                    gb[l] = g.sum(0)
                    if l > 0:
                        _, _, zp, keep = cache[l - 1]
                        g = (g @ Wq) * (zp > 0) * keep
                t += 1
                for j, (pp, gg) in enumerate(zip(params, gW + gb)):
                    m1[j] = 0.9 * m1[j] + 0.1 * gg
                    m2[j] = 0.999 * m2[j] + 0.001 * gg * gg
                    pp -= lr_ep * (m1[j] / (1 - 0.9 ** t)) / (np.sqrt(m2[j] / (1 - 0.999 ** t)) + 1e-8)
            msg = f"  epoch {ep + 1}/{epochs}"
            if x_val is not None:
                msg += f": val acc {(self.predict(x_val) == y_val).mean():.4f}"
            log(msg)
        self.calibrating = False
        return self

    def predict(self, xq):
        return self.forward(xq)[0].argmax(1)

    # ---- integer model for the chip
    def export(self):
        """-> dict with padded ternary integer weights and per-layer (m, sh, bias, relu).
        The last layer's scale is normalized to 1 (only the argmax matters)."""
        L = len(self.W)
        layers = []
        for l in range(L):
            W = self.W[l]
            s = np.abs(W).mean() + 1e-12
            q = np.clip(np.round(W / s), -1, 1).astype(np.int32)
            rows, cols = pad16(q.shape[0]), pad16(q.shape[1])
            qp = np.zeros((rows, cols), np.int32)
            qp[: q.shape[0], : q.shape[1]] = q
            sa_in = self.sa[l]
            if l < L - 1:
                sa_out = self.sa[l + 1]
                m, sh = qlib.fixed_multiplier(sa_in * s / sa_out)
                b = np.round(self.b[l] / sa_out * 2 ** sh)
                relu = True
            else:
                m, sh = qlib.fixed_multiplier(1.0)
                b = np.round(self.b[l] / (sa_in * s) * 2 ** sh)
                relu = False
            bp = np.zeros(rows, np.int64)
            bp[: len(b)] = b.astype(np.int64)
            assert np.abs(bp).max() < 2 ** (qlib.B_BITS - 1), "bias overflows 48 bits"
            layers.append({"q": qp, "m": int(m), "sh": int(sh), "b": bp, "relu": relu})
        return {"sizes": self.sizes, "layers": layers, "n_out": self.sizes[-1]}


def int_forward(model, xq):
    """Bit-exact integer inference (what the chip computes). xq: (n, inputs) ints.
    Returns (prediction, list of per-layer outputs: int8 hidden..., int32 logits)."""
    layers = model["layers"]
    a = np.zeros((len(xq), layers[0]["q"].shape[1]), np.int64)
    a[:, : xq.shape[1]] = xq
    outs = []
    for ly in layers:
        acc = a @ ly["q"].T.astype(np.int64)
        assert np.abs(acc).max() < 2 ** 31, "accumulator overflow"
        wide, q8 = qlib.requant(acc, ly["m"], ly["b"], ly["sh"], ly["relu"])
        a = q8.astype(np.int64) if ly["relu"] else wide
        outs.append(a)
    return a[:, : model["n_out"]].argmax(1), outs


def tiles(model):
    """16x16 weight tiles the model needs (the on-chip SRAM holds 16)."""
    return sum((ly["q"].shape[0] // N) * (ly["q"].shape[1] // N) for ly in model["layers"])


def quantize_input(f):
    """features in [0, 1] -> int8 inputs 0..127 (what the CPU writes to A_VEC)."""
    return np.clip(np.round(f * 127), 0, 127).astype(np.int64)
