import json, os, re, subprocess, sys
import numpy as np
import cv2

OCR = "/tmp/svgpilot/ocr"
REPO = "/Volumes/repos/docs/ub_spec2.1"

def load_png(path):
    import pymupdf
    pix = pymupdf.Pixmap(path)
    if pix.n == 4:
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    a = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3]
    return np.ascontiguousarray(a)

def ocr(path):
    out = subprocess.run([OCR, path], capture_output=True, text=True).stdout
    rows = []
    for ln in out.splitlines():
        m = re.match(r"x=(-?\d+)\.\.(-?\d+) y=(-?\d+)\.\.(-?\d+) conf=([\d.]+) \| (.*)", ln)
        if m:
            x0, x1, y0, y1, conf, text = m.groups()
            rows.append(dict(x0=float(x0), x1=float(x1), y0=float(y0), y1=float(y1), conf=float(conf), text=text.strip()))
    return rows

def palette(img, kmax=12, maxdist=40.0, seed=1):
    """k-means on non-white pixels; smallest k whose p95 distance to centre <= maxdist."""
    flat = img.reshape(-1, 3).astype(np.float32)
    ink = flat[(flat.min(axis=1) < 236)]
    if len(ink) == 0:
        return [], None
    rng = np.random.default_rng(seed)
    samp = ink[rng.choice(len(ink), min(len(ink), 150000), replace=False)]
    best = None
    stats = []
    for k in range(1, kmax + 1):
        crit = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 30, 0.5)
        _, lab, cen = cv2.kmeans(samp, k, None, crit, 3, cv2.KMEANS_PP_CENTERS)
        d = np.sqrt(((samp - cen[lab.ravel()]) ** 2).sum(axis=1))
        p95 = float(np.percentile(d, 95)); p80 = float(np.percentile(d, 80))
        stats.append((k, round(p80, 1), round(p95, 1)))
        if p95 <= maxdist:
            best = (k, cen.astype(np.float32)); break
    if best is None:
        best = (stats[-1][0], cen.astype(np.float32))
    k, cen = best
    d = np.sqrt(((ink[:, None, :] - cen[None, :, :]) ** 2).sum(axis=2))
    return cen, (stats, d.min(axis=1))

def assign(img, cen):
    flat = img.reshape(-1, 3).astype(np.float32)
    white = flat.min(axis=1) >= 236
    d = ((flat[:, None, :] - cen[None, :, :]) ** 2).sum(axis=2)
    lab = d.argmin(axis=1).astype(np.int16); lab[white] = -1
    return lab.reshape(img.shape[:2])

def art(gray, x0, x1, y0, y1, cw=1.0, ch=2.0, lo=96, hi=235):
    """ASCII art of a region; gray in 0..255, white=high."""
    g = gray[y0:y1, x0:x1].astype(np.float64)
    H, W = g.shape
    nh, nw = max(1, int(H / ch)), max(1, int(W / cw))
    ys = (np.arange(nh) * ch).astype(int); xs = (np.arange(nw) * cw).astype(int)
    ye = np.minimum(np.ceil((np.arange(nh) + 1) * ch).astype(int), H); xe = np.minimum(np.ceil((np.arange(nw) + 1) * cw).astype(int), W)
    out = []
    chs = np.array(list(" .:-=+*#%@"))
    for i in range(nh):
        row = []
        for j in range(nw):
            v = g[ys[i]:ye[i], xs[j]:xe[j]].min()
            if v >= hi: row.append(" ")
            else:
                t = (hi - v) / (hi - lo)
                row.append(chs[int(min(0.999, max(0.0, t)) * 10)])
        out.append("".join(row))
    return out

def print_art(a, step=1):
    for r in a[::step]:
        print(r)


def git_env():
    """The environment for git in a subprocess.  Some sessions export GIT_CONFIG_VALUE_n without the matching
    GIT_CONFIG_KEY_n, which makes every git call fail with "missing config key"; such a broken set is dropped."""
    env = dict(os.environ)
    n = 0
    while "GIT_CONFIG_VALUE_%d" % n in env:
        n += 1
    if n and any("GIT_CONFIG_KEY_%d" % i not in env for i in range(n)):
        for k in [k for k in env if k.startswith("GIT_CONFIG")]:
            env.pop(k)
    return env
