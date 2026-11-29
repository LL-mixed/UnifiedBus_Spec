"""rejudge.py <repo> <out-list> <pbatch.out>... [--dry]

Re-evaluate the figures of finished batch runs with the relaxed acceptance rules, without running the
pipeline again: the records written by the run (/tmp/svgpilot/fkwork/<name>/<name>_rep.json) hold, per
label, the glyph overlap, the box ratios, the position offset and the text evidence, and for the figure the
ink overlap and the colour error.

Accepted figures are written to <out-list>, one "章/name" per line (for install_from_work.py --list).
With --dry nothing is written, only the counts and the reasons.
"""
import collections
import json
import math
import os
import re
import sys

WORK = "/tmp/svgpilot/fkwork"

INK_OK = 0.95        # ink overlap of the drawing (1 px tolerance); below this the drawing itself is wrong
COLOUR_OK = 0.10     # share of ink whose colour differs after blurring (dashes, gradients)
FILL_OK = 0.85
NEAR_X, NEAR_Y = 0.25, 0.35
MIN_IOU = 0.10       # even with evidence: the label must be there in the render


def unit_of(repo, rel):
    """pt per source pixel, read from the header of the figure source in the work dir."""
    name = os.path.basename(rel)[:-4]
    fn = os.path.join(WORK, name, name + ".tex")
    try:
        for line in open(fn, encoding="utf-8"):
            m = re.search(r"1 px = ([0-9.]+) pt", line)
            if m:
                return float(m.group(1))
    except OSError:
        pass
    return None


def judge_label(r, u):
    """(accepted, why). The evidence letters are reread / vocab / glyph / render."""
    how = r.get("how") or ""
    ev = set(r.get("ev") or [])
    if r.get("neg"):
        return False, "re-reading differs"
    size = float(r.get("size") or 0.0)
    if not u or size <= 0:
        return False, "no size"
    n = max(1, sum(ch.isalnum() for ch in r["text"]))
    w = 0.62 * size / u * n          # the box of the label in the source, about
    h = 1.25 * size / u
    dx, dy = r.get("dx", 99.0), r.get("dy", 99.0)
    if abs(dx) > max(8.0, NEAR_X * w) or abs(dy) > max(8.0, NEAR_Y * h):
        return False, "not there (d %.0f,%.0f)" % (dx, dy)
    iou = float(r.get("iou") or 0.0)
    hr = float(r.get("h_ratio") or 0.0)
    if iou < MIN_IOU:
        return False, "no ink (iou %.2f)" % iou
    wr = float(r.get("w_ratio") or 0.0)
    if hr and not (0.55 <= hr <= 2.0):
        return False, "height ratio %.2f" % hr
    if wr and not (0.55 <= wr <= 2.0):
        return False, "width ratio %.2f" % wr
    if how:
        return True, how
    if "reread" in ev and (len(ev) >= 2 or iou >= 0.35):
        return True, "read alike in the source" + (" + " + "/".join(sorted(ev - {"reread"})) if len(ev) >= 2 else "")
    if iou >= 0.35 and len(ev) >= 2:
        return True, "+".join(sorted(ev))
    if {"glyph", "vocab", "render"} <= ev:
        return True, "glyphs + vocabulary + legible"
    return False, "evidence " + "/".join(sorted(ev)) or "no evidence"


def judge_figure(rel):
    name = os.path.basename(rel)[:-4]
    d = os.path.join(WORK, name)
    try:
        rep = json.load(open(os.path.join(d, name + "_rep.json")))
        u = unit_of(None, rel)
    except Exception as e:
        return False, ["no record (%s)" % e], []
    ink = rep["ink"]["iou"]
    frac = rep["colour"].get("frac", 0.0)
    fills = [c.get("thick_iou", 1.0) for c in rep["colours"] if c.get("thick_px", 0) > 200]
    why = []
    if ink < INK_OK:
        why.append("drawing overlap %.3f" % ink)
    if frac > COLOUR_OK:
        why.append("colour %.3f" % frac)
    if any(f < FILL_OK for f in fills):
        why.append("fill %.3f" % min(fills))
    bad = []
    for i, r in enumerate(rep["labels"]):
        ok, how = judge_label(r, u)
        if not ok:
            bad.append("%d %r: %s" % (i, r.get("text"), how))
    if bad:
        why.append("text: " + "; ".join(bad[:4]) + (" …" if len(bad) > 4 else ""))
    try:                                                   # one text read twice by overlapping OCR boxes
        nodes = json.load(open(os.path.join(d, name + "_nodes.json")))
    except Exception:
        nodes = []
    import re as _re
    al = lambda t: _re.sub(r"[^A-Za-z0-9\u4e00-\u9fff]", "", t or "")   # noqa: E731
    dup = []
    for a in range(len(nodes)):
        for b in range(a + 1, len(nodes)):
            ta, tb = al(nodes[a].get("text")), al(nodes[b].get("text"))
            if len(ta) < 4 or len(tb) < 4 or not (ta in tb or tb in ta):
                continue
            sa, sb = nodes[a].get("size", 0.0) / u, nodes[b].get("size", 0.0) / u
            wa, wb = 0.62 * sa * len(ta), 0.62 * sb * len(tb)
            ha, hb = 0.9 * sa, 0.9 * sb
            ox = max(0.0, min(wa, wb) / 2 - abs(nodes[a]["x"] - nodes[b]["x"]) + min(wa, wb) / 2)
            oy = max(0.0, min(ha, hb) / 2 - abs(nodes[a]["y"] - nodes[b]["y"]) + min(ha, hb) / 2)
            if ox * oy >= 0.4 * min(wa * ha, wb * hb):
                dup.append("%r / %r" % (nodes[a].get("text"), nodes[b].get("text")))
    if dup:
        why.append("duplicate label: " + "; ".join(dup[:3]))
    return not why, why, rep["labels"]


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    dry = "--dry" in sys.argv
    repo, out = args[0], args[1]
    seen, acc, rej = set(), [], collections.OrderedDict()
    for fn in args[2:]:
        for line in open(fn, encoding="utf-8"):
            m = re.match(r"(\S+/(p\d+_f\d+))\.png\s", line)
            if not m or m.group(1) in seen:
                continue
            seen.add(m.group(1))
            if "RESULT=OK" in line:
                acc.append(m.group(1))
                continue
            ok, why, labels = judge_figure(m.group(1) + ".png")
            if ok:
                acc.append(m.group(1))
            else:
                rej[m.group(1)] = why
    kinds = collections.Counter()
    for why in rej.values():
        for w in why:
            kinds[w.split(" ")[0] if not w.startswith("text") else "text"] += 1
    print("figures %d: accepted %d (OK at run time + by the relaxed rules), rejected %d" % (len(seen), len(acc), len(rej)))
    print("rejection reasons:", dict(kinds))
    for k, why in list(rej.items())[:400]:
        print("  %-22s %s" % (k, " | ".join(why)[:230]))
    if not dry:
        with open(out, "w", encoding="utf-8") as f:
            f.write("".join(a + "\n" for a in acc))
        print("wrote", out)


if __name__ == "__main__":
    main()
