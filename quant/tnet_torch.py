"""GPU trainer for tnet models (same quantization-aware training, PyTorch).

Same semantics as tnet.TernaryMLP.train: BitNet absmean ternary weights with
straight-through gradients, fake int8 hidden activations (clamp 0..127, round) with
scales calibrated from a running high percentile and frozen for the last epochs.
Training ends by copying the weights into a tnet.TernaryMLP, so export and the
bit-exact integer model are shared with the NumPy path.

On Oscar: module load ngc-pytorch-container; apptainer exec --nv $NGC_PYTORCH_CONTAINER ...
"""
import math

import numpy as np
import torch
import torch.nn.functional as F

import tnet


def _ternary_ste(w):
    s = w.abs().mean() + 1e-12
    return w + (torch.clamp(torch.round(w / s), -1, 1) * s - w).detach()


def _act_ste(h, s):
    c = torch.clamp(h, 0, 127 * s)
    return c + (torch.round(c / s) * s - c).detach()


def train(sizes, x, y, epochs=10, lr=2e-3, batch=4096, class_w=None, ternary=True,
          calib_epochs=None, pct=0.999, seed=0, wd=0.0, device=None, log=print,
          x_val=None, y_val=None, teacher=None, kd_alpha=0.5, kd_t=2.0):
    """x: int8-valued inputs (n, sizes[0]) as numpy; y: labels. Returns tnet.TernaryMLP.
    teacher: optional (n, classes) logits from a bigger float model; the loss then mixes
    the label loss with KL to the teacher's softened outputs (knowledge distillation)."""
    dev = device or ("cuda" if torch.cuda.is_available() else "cpu")
    g = torch.Generator().manual_seed(seed)
    W = [torch.nn.Parameter(torch.randn(b, a, generator=g) * math.sqrt(2 / a))
         for a, b in zip(sizes[:-1], sizes[1:])]
    B = [torch.nn.Parameter(torch.zeros(b)) for b in sizes[1:]]
    for p in W + B:
        p.data = p.data.to(dev)
    sa = [None] * (len(sizes) - 2)
    X = torch.as_tensor(np.asarray(x, np.float32), device=dev)
    Y = torch.as_tensor(np.asarray(y, np.int64), device=dev)
    cw = None if class_w is None else torch.as_tensor(class_w, dtype=torch.float32, device=dev)
    T = None if teacher is None else torch.as_tensor(np.asarray(teacher, np.float32), device=dev)
    opt = torch.optim.AdamW(W + B, lr=lr, weight_decay=wd)
    steps = epochs * math.ceil(len(X) / batch)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, max_lr=lr, total_steps=steps, pct_start=0.1)
    calib_epochs = epochs - 2 if calib_epochs is None else calib_epochs
    L = len(W)

    def fwd(xb, calib):
        a = xb / 127.0
        for l in range(L):
            w = _ternary_ste(W[l]) if ternary else W[l]
            z = a @ w.T + B[l]
            if l < L - 1:
                h = F.relu(z)
                if calib:
                    with torch.no_grad():
                        hs = h.flatten()
                        if hs.numel() > 1_000_000:
                            hs = hs[torch.randint(hs.numel(), (1_000_000,), device=dev)]
                        s = max(torch.quantile(hs.float(), pct).item(), 1e-6) / 127
                    sa[l] = s if sa[l] is None else 0.9 * sa[l] + 0.1 * s
                a = _act_ste(h, sa[l]) if sa[l] is not None else h
        return z

    for ep in range(epochs):
        perm = torch.randperm(len(X), device=dev)
        tot = 0.0
        for i in range(0, len(X), batch):
            idx = perm[i:i + batch]
            z = fwd(X[idx], ep < calib_epochs)
            loss = F.cross_entropy(z, Y[idx], weight=cw)
            if T is not None:
                kd = F.kl_div(F.log_softmax(z / kd_t, 1), F.softmax(T[idx] / kd_t, 1),
                              reduction="batchmean") * kd_t * kd_t
                loss = (1 - kd_alpha) * loss + kd_alpha * kd
            opt.zero_grad(set_to_none=True)
            loss.backward()
            opt.step()
            sched.step()
            tot += loss.item() * len(idx)
        msg = f"  epoch {ep + 1}/{epochs} loss {tot / len(X):.4f}"
        if x_val is not None:
            with torch.no_grad():
                pv = fwd(torch.as_tensor(np.asarray(x_val, np.float32), device=dev), False).argmax(1)
                msg += f" val acc {(pv.cpu().numpy() == y_val).mean():.4f}"
        log(msg)

    net = tnet.TernaryMLP(sizes)
    net.W = [w.detach().cpu().numpy().astype(np.float32) for w in W]
    net.b = [b.detach().cpu().numpy().astype(np.float32) for b in B]
    net.sa = [1.0 / 127] + sa
    net.ternary = ternary
    return net


def logits(net, x, device=None):
    """Float logits of a trained tnet.TernaryMLP (teacher outputs for distillation)."""
    out = []
    for i in range(0, len(x), 200_000):
        out.append(net.forward(np.asarray(x[i:i + 200_000], np.float32))[0])
    return np.concatenate(out)
