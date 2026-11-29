"""Sentinel-2 cloud masking: the first real workload (replaces the MNIST placeholder).

Dataset: Sentinel-2 Cloud Mask Catalogue (Francis et al., zenodo record 4172871,
CC BY 4.0). 513 subscenes, 1022 x 1022 pixels at 20 m, all 13 L1C bands as top-of-
atmosphere reflectance, each pixel labelled CLEAR / CLOUD / CLOUD_SHADOW.

Why this task fits the chip (docs/models.md): one pixel's 13 bands, padded to 16,
are exactly one input vector of the 16-wide array, so the CPU only packs bytes (no
im2col), and a small per-pixel MLP fits in the 1 KB weight SRAM.

    python quant/s2cloud.py sample <dataset dir> [out.npz]   # on Oscar: pixels -> npz
"""
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
PIXELS = ROOT / "data" / "s2cmc_pixels.npz"
BANDS = ["B01", "B02", "B03", "B04", "B05", "B06", "B07", "B08", "B8A",
         "B09", "B10", "B11", "B12"]
CLASSES = ["clear", "cloud", "shadow"]
PER_SCENE = 4000          # labelled pixels drawn per subscene
R = 1                     # also keep the (2R+1) x (2R+1) neighbourhood


def sample(src, out=PIXELS, per_scene=PER_SCENE, seed=0):
    """Draw labelled pixels (with their 3x3 neighbourhood) from every subscene."""
    src = Path(src)
    rng = np.random.default_rng(seed)
    masks = sorted((src / "masks").rglob("*.npy"))
    xs, ys, scene = [], [], []
    names = []
    for i, mpath in enumerate(masks):
        spath = next((src / "subscenes").rglob(mpath.name), None)
        if spath is None:
            print(f"  no subscene for {mpath.name}")
            continue
        m = np.load(mpath)                               # (H, W, 3) bool
        img = np.load(spath, mmap_mode="r")             # (H, W, 13) float32
        H, W, _ = m.shape
        lab = np.where(m.any(-1), m.argmax(-1), -1)
        rr, cc = np.nonzero(lab[R:H - R, R:W - R] >= 0)
        if len(rr) == 0:
            continue
        pick = rng.choice(len(rr), size=min(per_scene, len(rr)), replace=False)
        rr, cc = rr[pick] + R, cc[pick] + R
        patch = np.stack([img[rr + dr, cc + dc] for dr in range(-R, R + 1)
                          for dc in range(-R, R + 1)], axis=1)   # (n, 9, 13), centre = 4
        xs.append(patch.astype(np.float16))
        ys.append(lab[rr, cc].astype(np.int8))
        scene.append(np.full(len(rr), len(names), np.int16))
        names.append(mpath.stem)
        if i % 50 == 0:
            print(f"  {i}/{len(masks)} {mpath.stem}")
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(out, x=np.concatenate(xs), y=np.concatenate(ys),
                        scene=np.concatenate(scene), names=np.array(names))
    print(f"wrote {out}: {sum(len(y) for y in ys)} pixels from {len(names)} subscenes")


def load(path=PIXELS, test_frac=0.2, seed=0):
    """Split by subscene (pixels of one scene are strongly correlated, so a random
    pixel split would overstate accuracy)."""
    d = np.load(path)
    x, y, sc = d["x"].astype(np.float32), d["y"].astype(np.int64), d["scene"]
    n_sc = int(sc.max()) + 1
    test_sc = np.random.default_rng(seed).permutation(n_sc)[: int(n_sc * test_frac)]
    te = np.isin(sc, test_sc)
    return {"x_train": x[~te], "y_train": y[~te], "s_train": sc[~te],
            "x_test": x[te], "y_test": y[te], "s_test": sc[te], "names": d["names"]}


def indices(c):
    """Normalized differences of the centre pixel, mapped to [0, 1]. They fill the 3
    input slots a pixel leaves free (13 bands padded to 16), so they cost no tiles.
      NDSI (B03, B11) snow vs. cloud; NDVI (B08, B04) vegetation; NDWI (B03, B08) water."""
    b = {n: np.clip(c[:, i], 1e-4, None) for i, n in enumerate(BANDS)}
    nd = lambda a, z: (a - z) / (a + z)
    return np.stack([nd(b["B03"], b["B11"]), nd(b["B08"], b["B04"]), nd(b["B03"], b["B08"])], 1) * 0.5 + 0.5


def features(x, kind="centre", transform="sqrt"):
    """Reflectance patches (n, 9, 13) -> features in [0, 1], before int8 quantization.
    centre: the pixel's 13 bands. patch3: all 9 x 13 values. A "+idx" suffix appends
    the centre pixel's NDSI / NDVI / NDWI (see indices()).
    sqrt spreads the dark end (water, shadow) over more int8 levels than linear."""
    idx = kind.endswith("+idx")
    kind = kind.removesuffix("+idx")
    v = x[:, 4] if kind == "centre" else x.reshape(len(x), -1)
    v = np.clip(v, 0, None)
    if transform == "sqrt":
        v = np.sqrt(np.minimum(v, 1.6) / 1.6)
    else:
        v = np.minimum(v, 1.27) / 1.27
    if idx:
        v = np.concatenate([v, indices(x[:, 4])], 1)
    return v.astype(np.float32)


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "sample":
        sample(sys.argv[2], *(sys.argv[3:4] or [PIXELS]))
    else:
        print(__doc__)
