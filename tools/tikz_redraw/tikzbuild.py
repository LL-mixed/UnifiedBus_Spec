"""TikZ emission, standalone compilation, text calibration and verification for figvec figures.

Coordinates: source-bitmap pixels (origin top-left, y down); picture unit = fig.unit TeX pt per pixel.
"""
import math
import os
import json
import re
import shutil
import subprocess
import time
import unicodedata
import sys

import cv2
import numpy as np
import pymupdf

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import figvec as F  # noqa: E402

_K3 = np.ones((3, 3), np.uint8)                  # 1-pixel dilation (the tolerance of the final check)

BASE = "\\documentclass[oneside,a4paper]{ctexbook}\n\\usepackage{tikz}\n\\usetikzlibrary{arrows.meta}\n\\pagestyle{empty}\n\\setlength{\\topskip}{0pt}\n"
REF_SIZE = 10.0
BP_PER_PX = lambda fig: fig.unit * 72.0 / 72.27


# ------------------------------------------------------------------ helpers
def tex_escape(s):
    return (s.replace("\\", "\\textbackslash{}").replace("&", "\\&").replace("%", "\\%").replace("$", "\\$")
             .replace("#", "\\#").replace("_", "\\_").replace("{", "\\{").replace("}", "\\}")
             .replace("~", "\\textasciitilde{}").replace("^", "\\textasciicircum{}"))


def hexs(c):
    return "%02X%02X%02X" % tuple(int(round(v)) for v in c)


def run_xelatex(path, passes=2):
    d, name = os.path.split(path)
    for _ in range(passes):
        r = subprocess.run([F.XELATEX, "-interaction=nonstopmode", "-halt-on-error", name], cwd=d,
                           stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
        if r.returncode != 0:
            log = os.path.join(d, os.path.splitext(name)[0] + ".log")
            tail = open(log, errors="replace").read()[-1500:] if os.path.exists(log) else "(no log)"
            raise RuntimeError("xelatex failed for %s:\n%s" % (path, tail))


def parse_dimen(t):
    m = re.match(r"\s*(-?[\d.]+)pt", t)
    return float(m.group(1)) if m else float("nan")


def render_clip(pdf, w_bp, h_bp, zoom):
    doc = pymupdf.open(pdf)
    page = next((p for p in doc if p.get_drawings() or p.get_text().strip()), doc[0])   # the first page with content
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=pymupdf.Rect(0, 0, w_bp, h_bp), alpha=False)
    a = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3).copy()
    doc.close()
    return a


# ------------------------------------------------------------------ emission
def colour_defs(fig):
    out = []
    for i, c in enumerate(fig.cen):
        out.append("\\definecolor{fc%d}{HTML}{%s}%%" % (i, hexs(c)))
    for j, e in enumerate(fig.extra_cols):
        out.append("\\definecolor{ft%d}{HTML}{%s}%%" % (j, hexs(e["rgb"])))
    return out


def emit_body(fig, nodes):
    """nodes: list of dict(text, col, x, y, size, bold) in px / pt. returns list of TikZ lines."""
    u = fig.unit

    def P(x, y):
        return "(%.2f,%.2f)" % (x, -y)

    def lw(w):
        return "line width=%.3fpt" % (w * u)

    def path(pts, closed=False):
        s = " -- ".join(P(x, y) for x, y in pts)
        return s + (" -- cycle" if closed else "")

    L = []
    for p in fig.prims:
        k = p.get("t") or p.get("kind")
        col = "fc%d" % p["col"]
        if k == "stroke":
            a, b = (p["a"], p["b"]) if p["horiz"] else (p["c"], p["c"])
            y0, y1 = (p["c"], p["c"]) if p["horiz"] else (p["a"], p["b"])
            L.append("\\draw[%s,%s] %s -- %s;" % (col, lw(p["w"]), P(a, y0), P(b, y1)))
        elif k == "dash":
            if p["horiz"]:
                q0, q1 = P(p["a"], p["c"]), P(p["b"], p["c"])
            else:
                q0, q1 = P(p["c"], p["a"]), P(p["c"], p["b"])
            L.append("\\draw[%s,%s,dash pattern=on %.3fpt off %.3fpt] %s -- %s;" % (
                col, lw(p["w"]), p["on"] * u, p["off"] * u, q0, q1))
        elif k == "line":
            pts = p["pts"]
            if len(pts) >= 5 and p.get("smooth"):
                body = "plot [smooth, tension=0.7] coordinates {%s}" % " ".join(P(x, y) for x, y in pts)
            else:
                body = path(pts, p["closed"])
            L.append("\\draw[%s,%s,line cap=butt,line join=round] %s;" % (col, lw(p["w"]), body))
        elif k == "rect":
            x0, y0, x1, y1 = p["rect"]
            L.append("\\fill[%s] %s rectangle %s;" % (col, P(x0, y0), P(x1, y1)))
        elif k == "rrect":
            x0, y0, x1, y1 = p["rect"]
            L.append("\\fill[%s,rounded corners=%.2fpt] %s rectangle %s;" % (col, p["r"] * u, P(x0, y0), P(x1, y1)))
        elif k == "ellipse":
            cx, cy = p["c"]
            L.append("\\fill[%s] %s ellipse [x radius=%.2f, y radius=%.2f];" % (col, P(cx, cy), p["rx"], p["ry"]))
        elif k == "poly":
            L.append("\\fill[%s] %s;" % (col, path(p["pts"], True)))
        elif k == "restring":
            x0, y0, x1, y1 = p["rect"]
            L.append("\\draw[%s,%s] %s rectangle %s;" % (col, lw(p["width"]), P(x0, y0), P(x1, y1)))
        elif k == "fill":
            body = path(p["outer"], True) + " " + " ".join(path(h, True) for h in p["holes"])
            L.append("\\fill[%s,even odd rule] %s;" % (col, body))
        elif k == "head":
            L.append("\\fill[%s] %s -- %s -- %s -- cycle;" % (col, P(*p["tip"]), P(*p["p1"]), P(*p["p2"])))
        elif k == "dot":
            L.append("\\fill[%s] %s circle [radius=%.2f];" % (col, P(*p["c"]), p["r"]))
        else:
            raise ValueError("unknown primitive %r" % (k,))
    for n in nodes:
        fnt = n.get("famname", "\\sffamily") + ("\\bfseries" if n["bold"] else "") + "\\fontsize{%.2f}{%.2f}\\selectfont" % (n["size"], n["size"] * 1.2)
        rot = (",rotate=%.1f" % n["rotate"]) if isinstance(n.get("rotate"), float) else ((",rotate=%d" % n["rotate"]) if n.get("rotate") else "")
        L.append("\\node[anchor=center,inner sep=0pt,text=%s,font=%s%s] at %s {%s};" % (n["col"], fnt, rot, P(n["x"], n["y"]), tex_escape(n["text"])))
    return L


def emit_figure(fig, nodes, out_tex):
    body = emit_body(fig, nodes)
    head = ["%% TikZ figure redrawn from %s (%d x %d px); coordinates are source pixels, 1 px = %.5f pt" % (
                os.path.basename(fig.path), fig.W, fig.H, fig.unit),
            "%% text labels are real text; the font families below are system fonts (sans family fallback)"]
    head += [s.rstrip("\n") for s in font_pre(nodes)] + ["\\begingroup%"] + colour_defs(fig) + ["\\begin{tikzpicture}[x=%.5fpt, y=%.5fpt, baseline={(current bounding box.south)}]" % (fig.unit, fig.unit),
            "\\path[use as bounding box] (0,0) rectangle (%d,-%d);" % (fig.W, fig.H)]
    open(out_tex, "w").write("\n".join(head + body + ["\\end{tikzpicture}%", "\\endgroup"]))


# ------------------------------------------------------------------ text calibration
# ------------------------------------------------------------------ final text
_RAWU = None


def _underscore_tokens():
    """identifiers joined by '_' in the chapters ('E_Bit', 'PORT_CAP'): the token vocabulary splits them
    at the backslashes of the converted source, so they are read from the raw text once."""
    global _RAWU
    if _RAWU is None:
        import glob
        import io
        U = set()
        for fn in glob.glob(os.path.join(F.REPO, "chapters", "*.tex")) + glob.glob(os.path.join(F.REPO, "front", "*.tex")):
            try:
                raw = io.open(fn, encoding="utf-8").read()
            except OSError:
                continue
            raw = raw.replace("\\allowbreak{}", "").replace("\\_", "_")
            U.update(re.findall(r"[A-Za-z0-9]+(?:_[A-Za-z0-9]+)+", raw))
        _RAWU = U
    return _RAWU


def _norm_text(t):
    """punctuation the OCR mangles: full-width and CJK brackets to ASCII; an unclosed '[' closed with
    ']' -- replacing a trailing digit-like character when the range cannot end there ('Base[31:01' is
    'Base[31:0]', 'Limit[47:321' is 'Limit[47:32]'), else appended ('[7:0' is '[7:0]'); '_' followed by
    a space joined to its word."""
    t = unicodedata.normalize("NFKC", t)
    for a, b in (("「", "["), ("」", "]"), ("『", "["), ("』", "]")):
        t = t.replace(a, b)
    t = re.sub(r"_\s+(?=[A-Za-z0-9])", "_", t)
    while t.count("[") > t.count("]"):
        m = re.match(r"^(.*\[([0-9]+)\s*:\s*)([0-9A-Za-z|]+)$", t)
        if not m:
            break
        lo, hi = m.group(2), m.group(3)
        complete = hi.isdigit() and int(hi) <= int(lo) and not (len(hi) > 1 and hi[0] == "0")
        t = t + "]" if complete else t[:-1] + "]"    # '[7:0' is '[7:0]'; '[31:01' and '[47:321' lose a misread ']'
    # a hexadecimal number whose digits the OCR wrote as letters ('0XO' and 'JX1O' are '0x10'); A-F stay
    return re.sub(r"(?<![0-9A-Za-z_])[0OoQ][xXzZ]([0-9A-Za-z]+)(?![0-9A-Za-z_])", _hex_fix, t)


def _hex_fix(m):
    look = {c: d for c, d in _LOOK.items() if c not in "DB"}       # D and B are hexadecimal digits themselves
    return "0x" + "".join(look.get(c, c) for c in m.group(1))


def _look_variants(tok):
    """spellings of a token with one look-alike letter/digit exchanged that are tokens of the document
    ('TokenVall' -> 'TokenVal1'); for tokens that are not plain words (digits, '_', a capital inside)."""
    if len(tok) < 4 or not re.search(r"[0-9_]|[a-z][A-Z]", tok):
        return []
    V, _, _ = _vocab()
    back = {}
    for a, b in _LOOK.items():
        back.setdefault(b, []).append(a)
    out = []
    for k, ch in enumerate(tok):
        alts = list(_LOOK.get(ch, "")) + list(back.get(ch, []))
        if ch in "lI|!":
            alts.append("1")
        if ch in "OoQD":
            alts.append("0")
        for q in dict.fromkeys(alts):
            cand = tok[:k] + q + tok[k + 1:]
            if cand != tok and V.get(cand, 0) >= 1 and cand not in out:
                out.append(cand)
    return out


def _insert_variants(tok):
    """unknown plain word with one letter inserted that the OCR dropped ('bimap' -> 'bitmap'), when the
    result is a token of the document."""
    if len(tok) < 5 or not tok.isalpha() or not tok.islower():
        return []
    if tok in _vocab()[0] or tok.lower() in _vocab()[2]:
        return []
    V, _, _ = _vocab()
    out = []
    for k in range(1, len(tok) + 1):
        for q in "etaionsrlchdumfpgwybvkxjqz":
            cand = tok[:k] + q + tok[k:]
            if V.get(cand, 0) >= 1 and cand not in out:
                out.append(cand)
    return out


def _pen(t):
    return len(_unknown_words(t))


def _join_underscores(t, hint=""):
    """'E Bit' -> 'E_Bit' when the document joins these two words with an underscore, or when the
    calibrated text (hint) already had them joined."""
    toks = t.split(" ")
    joins = set()
    for h in re.findall(r"[A-Za-z0-9]+(?:_[A-Za-z0-9]+)+", hint):
        p = h.split("_")
        for a, b in zip(p, p[1:]):
            joins.add((a.lower(), b.lower()))
    for k in range(len(toks) - 1):
        a, b = toks[k], toks[k + 1]
        if not (re.fullmatch(r"[A-Za-z0-9]+", a) and re.fullmatch(r"[A-Za-z0-9]+", b)):
            continue
        if (a + "_" + b) in _underscore_tokens() or any(
                x == a.lower() and len(y) == len(b.lower()) and sum(p != q for p, q in zip(y, b.lower())) <= 1
                for x, y in joins):
            toks[k:k + 2] = [a + "_" + b]
            return " ".join(toks)
    return t


def _readings(fig, L, work, tag):
    """the enlarged re-readings of a label in the source bitmap (none for turned type: the crop would be
    read sideways)."""
    if "rr" not in L:
        try:
            if L.get("rot") in (1, 3):              # the turned line: what the first pass read, and two more readings
                L["rr"] = list(L.get("rr_rot") or [])
                u = dict(zip(("x0", "y0", "x1", "y1"), L["tight"]))
                for b in fig.band_reads(u, vmargin=max(8.0, 0.6 * (u["y1"] - u["y0"]))):    # the box may hold part of the word only
                    inter = max(0.0, min(b["x1"], L["tight"][2]) - max(b["x0"], L["tight"][0])) * max(0.0, min(b["y1"], L["tight"][3]) - max(b["y0"], L["tight"][1]))
                    own = (b["x1"] - b["x0"]) * (b["y1"] - b["y0"])
                    if b["text"] and inter >= 0.35 * max(1.0, own):      # only lines lying on this label: the strip shows its neighbours too
                        L["rr"].append(b["text"])
            elif L.get("rr_slant"):             # type on a slanted line: the readings in the turned frame
                L["rr"] = [t for t in list(L["rr_slant"]) + [r for r in source_reread(fig, L, work, tag) if r] if t]
            else:
                L["rr"] = [r for r in source_reread(fig, L, work, tag) if r]
        except Exception:
            L["rr"] = []
    return L["rr"]


def _glyph_shapes(fig, L):
    """the glyph boxes of a label in the source bitmap and what they look like: [(box, [(char, iou), ...])]"""
    import gridtab as G
    try:
        boxes, _ = G.glyph_boxes(fig.img, L["tight"], np.asarray(L["col"], float), np.asarray(L["bgc"], float))
        out = []
        for (x0, x1, y0, y1) in boxes:
            m = F.cov(fig.img[y0:y1, x0:x1], L["col"], L["bgc"]) > 0.5
            out.append(((x0, x1, y0, y1), G.classify_glyph(m) if m.any() else []))
        return out
    except Exception:
        return []


def _digit_completion(shapes, text):
    """the label has one glyph more than its reading has characters: the glyph that is left over, read by
    shape, completes a number of the document ('2' with the glyphs of '20')"""
    al = _alnum(text)
    if not al or len(shapes) != len(al) + 1 or not al.isdigit():
        return None
    V, _, _ = _vocab()
    best = None
    for p in range(len(shapes)):
        rest = [c for k, (box, c) in enumerate(shapes) if k != p]
        fit = sum(1 for c, ch in zip(rest, al) if any(a == ch for a, _ in c[:3]))     # the other glyphs read as the text
        tops = [(a, io) for a, io in shapes[p][1] if a.isdigit()]
        if not tops or fit < len(al):
            continue
        cand = al[:p] + tops[0][0] + al[p:]
        key = (-fit, -tops[0][1])
        if V.get(cand, 0) >= 1 and (best is None or key < best[0]):
            best = (key, cand)
    return best[1] if best else None


def _cap_height_o(shapes, text):
    """an identifier ending in 'o' whose last glyph is as tall as the capitals is '0' or 'O' (a slashed
    zero of a technical font): 'Routing_Table_Entryo' is 'Routing_Table_Entry0'"""
    m = re.search(r"^(.*_[A-Za-z]+)o$", text)
    if not m or not shapes:
        return None
    last, top = shapes[-1][0], min(b[2] for b, _ in shapes)
    if last[2] <= top + 1 and (last[3] - last[2]) >= 0.85 * max(b[3] - b[2] for b, _ in shapes):   # as tall as the capitals
        return m.group(1) + "0"
    return None


_UKEYS = None


def _ukeys():
    """the identifiers of the document with their look-alike keys, figured out once"""
    global _UKEYS
    if _UKEYS is None:
        _UKEYS = [(_alike(u), u) for u in sorted(_underscore_tokens())]
    return _UKEYS


def _identifier_like(text):
    """the identifier of the document (joined by '_') that the text spells, with its spaces or a slip of
    the pen: 'TCT PTRE' is 'TCT_PTR', 'NS_S2 MATT' is 'NS_S2_MATT', 'Routing Table Entry0' is
    'Routing_Table_Entry0'.  The part in brackets is kept."""
    m = re.match(r"^(.*?)\s*(\[[0-9]+:[0-9]+\])?$", text)
    core, tail = m.group(1), m.group(2) or ""
    if not re.search(r"[A-Za-z]", core) or "_" in core and core in _underscore_tokens():
        return []
    key = _alike(core)
    if len(key) < 5:
        return []
    out = []
    for k, u in _ukeys():
        if abs(len(k) - len(key)) > (2 if len(key) >= 9 else 1) or k[:2] != key[:2]:
            continue
        d = _edist(k, key)
        if d == 0 or (d == 1 and len(key) >= 5) or (d == 2 and len(key) >= 9):
            out.append((d, u + tail))
    return [u for d, u in sorted(out) if d == sorted(out)[0][0]]


def _same_reading(r, t):
    """a reading says the same as the text (look-alikes aside)"""
    return bool(r) and _alike(r) == _alike(t)


def final_text(fig, nodes, work, tag=None):
    """the reading of every label after the calibration.  The enlarged re-readings of the source are
    candidates beside the calibrated text: a text with unknown words gives way to the first candidate
    without them; a clean reading that differs from a clean text wins over it; a look-alike spelling that
    is a token of the document wins over one that is not.  The drawn text is corrected the same way, so
    what is compared is what is shipped."""
    tag = tag or fig.name
    V, _, _ = _vocab()
    changes = []
    for nd in nodes:
        i = nd["i"]
        L = fig.labels[i]
        raw = nd["text"]
        old = _norm_text(raw)
        rr = _readings(fig, L, work, tag) + [r for r in (L.get("rr_rot") or []) if r]
        new = old
        if L.get("rot"):
            # turned type: the readings of the turned band are the only other source; among the readings
            # and the text, the clean ones win, the most often read among them
            clean = [c for c in dict.fromkeys([old] + [_norm_text(r) for r in rr]) if not _pen(c)]
            clean = [_join_underscores(c, old) for c in clean]
            for c in list(clean):                              # an identifier of the document with spaces in it
                like = _identifier_like(c)
                if len(like) == 1 and not _pen(like[0]):
                    clean.append(like[0])
            if clean:
                cnt = {}
                for r in rr:
                    cnt[_norm_text(r)] = cnt.get(_norm_text(r), 0) + 1
                joined = lambda c: any(t in _underscore_tokens() for t in re.findall(r"[A-Za-z0-9]+(?:_[A-Za-z0-9]+)+", c))   # noqa: E731
                new = max(clean, key=lambda c: (joined(c), cnt.get(c, 0), c == old))
        else:
            cands = [old] + [_norm_text(r) for r in rr]
            for c in list(cands):
                cands += [_norm_text(v) for v in _vocab_variants(c)]
            for c in list(cands):                              # the look-alike spelling that is in the document
                for tk in dict.fromkeys(_TOKEN.findall(c)):
                    vs = sorted(_look_variants(tk) + _insert_variants(tk), key=lambda v: -V.get(v, 0))
                    if vs and V.get(vs[0], 0) >= max(1, V.get(tk, 0)):
                        cands.append(c.replace(tk, vs[0]))
            cands = [_join_underscores(c, old) for c in cands]
            for c in list(cands):                              # an identifier of the document with spaces in it
                like = _identifier_like(c)
                if len(like) == 1 and like[0] not in cands and not _pen(like[0]):
                    cands.append(like[0])
            cands = [c for c in cands if c and re.search(r"[A-Za-z0-9\u4e00-\u9fff]", c)]
            if cands:
                ident = lambda c: any(t in _underscore_tokens() for t in re.findall(r"[A-Za-z0-9]+(?:_[A-Za-z0-9]+)+", c))   # noqa: E731
                new = min(cands, key=lambda c: (_pen(c), 0 if ident(c) else 1,
                                                0 if _same_reading(c, old) or _alike(c) == _alike(old) else 1,
                                                len(c) != len(old)))
            shapes = _glyph_shapes(fig, L)                     # what the glyphs themselves say
            forced = (_digit_completion(shapes, new) or _cap_height_o(shapes, new)) if not L.get("rot") else None   # a glyph left over; a tall 'o'
            if forced and not _pen(forced):
                new = _join_underscores(forced, old)
            if _pen(old) == 0 and _alnum(old) == _alnum(raw) and not any(_same_reading(r, old) for r in rr):
                # a clean text as read, with no reading agreeing: a clean reading that says something else wins
                for r in rr:
                    a_, b_ = _alnum(r), _alnum(old)
                    if r and not _pen(r) and a_ and b_ and 0.85 <= len(a_) / float(len(b_)) <= 1.15 \
                            and not _same_reading(r, old) and not r.endswith(("-", "/", ",")):
                        new = _join_underscores(_norm_text(r), old)
                        break
        if new != raw:
            changes.append((i, raw, new, rr))
        nd["text"] = new
        L["text"] = new
        neg = False
        if not any(_same_reading(r, new) for r in rr):         # negative evidence for the support test
            for r in rr:
                a_, b_ = _alnum(r), _alnum(new)
                if r and not _pen(r) and a_ and b_ and 0.85 <= len(a_) / float(len(b_)) <= 1.15:
                    neg = True
        L["negative"] = neg
    return changes


def report_text_changes(fig, changes):
    if changes:
        print("texts changed after the calibration (reading without unknown words / clean re-reading / document spelling):")
        for i, old, new, rr in changes:
            print("   %d: %r -> %r   (source re-read %r)" % (i, old, new, rr))
def build_fig(fig, work, do_text=True, verbose=True):
    """complete pipeline: probe -> nodes -> figure tex -> standalone pdf -> render + compare."""
    os.makedirs(work, exist_ok=True)
    nodes = calibrate_text(fig, work) if (do_text and fig.labels) else []
    fig.text_changes = final_text(fig, nodes, work) if (SPELL_FIX and nodes) else []
    fig_tex = os.path.join(work, fig.name + ".tex")
    emit_figure(fig, nodes, fig_tex)
    doc = os.path.join(work, fig.name + "_doc.tex")
    open(doc, "w").write(BASE + "\\usepackage[paperwidth=%.3fbp,paperheight=%.3fbp,margin=0pt]{geometry}\n\\begin{document}\n\\noindent\\input{%s}\n\\end{document}\n"
                         % (fig.W * BP_PER_PX(fig), fig.H * BP_PER_PX(fig) + 10.0, os.path.abspath(fig_tex)))   # bp: a size given in pt is taken as bp here; 10 spare below the picture
    run_xelatex(doc, passes=1)
    ren = render_clip(os.path.join(work, fig.name + "_doc.pdf"), fig.W * BP_PER_PX(fig), fig.H * BP_PER_PX(fig), 1.0 / BP_PER_PX(fig))
    if ren.shape[:2] != (fig.H, fig.W):
        ren = cv2.resize(ren, (fig.W, fig.H), interpolation=cv2.INTER_AREA)
    fig.render = ren
    pymupdf.Pixmap(pymupdf.csRGB, ren.shape[1], ren.shape[0], ren.tobytes(), False).save(os.path.join(work, fig.name + "_render.png"))
    rep = compare(fig, ren)
    json.dump(nodes, open(os.path.join(work, fig.name + "_nodes.json"), "w"), ensure_ascii=False)
    rep = judge(fig, nodes, rep, work)
    if verbose:
        report(fig, nodes, rep)
        report_text_changes(fig, fig.text_changes)
    return nodes, rep


def judge(fig, nodes, rep, work):
    """complete the measurement record of a render: spelling evidence for the labels that need it, how
    every label was judged (pixel match or text evidence), and the record file <work>/<name>_rep.json.
    Shared by the TikZ and the SVG pipelines."""
    sizes = {n["i"]: n["size"] for n in nodes}
    texts = {n["i"]: n["text"] for n in nodes}
    for i, r in enumerate(rep["labels"]):
        r["size"] = sizes.get(i, 99.0)
        r["text"] = texts.get(i, "")
        r["unknown"] = _unknown_tokens(r["text"])
        if i < len(fig.labels) and i in sizes:
            fig.labels[i]["font_px"] = sizes[i] / fig.unit          # the type size in source pixels
    for i, r in enumerate(rep["labels"]):
        if i < len(fig.labels) and ((RELAX_TEXT and not label_ok(r)) or r["unknown"]) and not fig.labels[i].get("outline"):
            text_evidence(fig, i, work, fig.name, text=r["text"])
    for i, r in enumerate(rep["labels"]):          # how every label was judged, for later analysis
        if i < len(fig.labels):
            L = fig.labels[i]
            if L.get("outline"):                   # traced as vector shapes: no reading to judge
                r["ev"], r["how"] = [], "traced as vector outlines (its reading could not be settled)"
                continue
            r["ev"], r["how"] = list(L.get("evidence") or []), label_support(r, L)[1]
            r["rot"], r["neg"], r["reread"] = L.get("rot"), bool(L.get("negative")), L.get("reread")
    try:
        json.dump(rep, open(os.path.join(work, fig.name + "_rep.json"), "w"), ensure_ascii=False, default=str)
    except TypeError:
        pass
    return rep


# ------------------------------------------------------------------ fonts
# Candidate families for the labels of a figure: the TeX Live defaults (\sffamily, \rmfamily) plus the
# sans-serif system fonts listed in WANT_FAMILIES (found through the name tables of the installed fonts).
# fontspec switches are named \figfontH<letters> (letters only: a TeX control word ends at a digit).
FONT_DIRS = ["/System/Library/Fonts", "/System/Library/Fonts/Supplemental", "/Library/Fonts",
             os.path.expanduser("~/Library/Fonts")]
FONT_SCAN = "/tmp/svgpilot/sysfams.json"
FONT_CHECK = "/tmp/svgpilot/fonts_ok.json"
WANT_FAMILIES = ["Helvetica", "Helvetica Neue", "Arial", "Avenir Next", "Gill Sans", "Futura", "Trebuchet MS",
                 "Verdana", "Tahoma", "Optima", "Lucida Grande", "Arial Narrow", "PT Sans Narrow",
                  "Menlo", "Andale Mono"]        # appended: a switch name is the family's position in this list
REG_NAMES = ("Regular", "Roman", "Medium", "Book")
BOLD_NAMES = ("Bold", "Demi Bold", "SemiBold", "Semibold")


def _scan_system_families():
    """{family: {subfamily: full name}} from the name tables of the installed font files."""
    import glob
    from fontTools.ttLib import TTFont, TTCollection
    fams = {}
    for d in FONT_DIRS:
        files = []
        for pat in ("*.ttf", "*.otf", "*.ttc", "*.TTF", "*.OTF", "*.TTC"):
            files += glob.glob(os.path.join(d, "**", pat), recursive=True)
        for fn in files:
            try:
                fonts = TTCollection(fn).fonts if fn.lower().endswith(".ttc") else [TTFont(fn, lazy=True)]
            except Exception:
                continue
            for f in fonts:
                try:
                    nm = f["name"]
                    fam = nm.getDebugName(1) or ""
                except Exception:
                    continue
                if fam:
                    fams.setdefault(fam, {})[nm.getDebugName(2) or ""] = nm.getDebugName(4) or ""
    json.dump(fams, open(FONT_SCAN, "w"), ensure_ascii=False)
    return fams


def system_font_families():
    """[(family, regular face, bold face)] for the wanted families that have both faces."""
    fams = json.load(open(FONT_SCAN)) if os.path.exists(FONT_SCAN) else _scan_system_families()
    out = []
    for fam in WANT_FAMILIES:
        faces = fams.get(fam) or {}
        reg = next((faces[s] for s in REG_NAMES if s in faces), None)
        bold = next((faces[s] for s in BOLD_NAMES if s in faces), None)
        reg = reg or bold                   # a family with a bold face only serves both weights
        if reg and bold:
            out.append((fam, reg, bold))
    return out


def _fam_name(i):
    """name of the fontspec switch for system font family number i (letters only: a TeX control word ends at a digit)."""
    return "\\figfontH" + "".join(chr(97 + int(d)) for d in str(i))


def _fam_switch(i):
    """the node font switch: \\sffamily first so that CJK glyphs in the node use the sans CJK font."""
    return "\\sffamily" + _fam_name(i)


def _fam_setup(i, reg, bold):
    """one-time setup line defining the font-spec switch for a system font family (outside the group)."""
    sw = _fam_name(i)
    # a system family; where it is not installed the labels fall back to the document's sans family
    return ("\\ifdefined%s\\else\\IfFontExistsTF{%s}{\\newfontfamily%s[BoldFont={%s}]{%s}}{\\def%s{\\sffamily}}\\fi%%\n"
            % (sw, reg, sw, bold, reg, sw))


def usable_fonts(work):
    """the system families fontspec can load here (regular + bold): [(family, switch, setup)]; cached."""
    sysf = system_font_families()
    ok = json.load(open(FONT_CHECK)) if os.path.exists(FONT_CHECK) else {}
    key = lambda f: f[1] + "|" + f[2]
    todo = [f for f in sysf if key(f) not in ok]
    if todo:
        tex = [BASE, "\\usepackage[margin=0pt]{geometry}\n\\begin{document}\n"]
        for i, (fam, reg, bold) in enumerate(todo):
            tex.append(_fam_setup(i, reg, bold))
        for i, (fam, reg, bold) in enumerate(todo):
            tex.append("\\noindent{%s X1g \\bfseries X1g}\\par\n" % _fam_switch(i))
        tex.append("\\end{document}\n")
        chk = os.path.join(work, "_fontcheck.tex")
        open(chk, "w").write("".join(tex))
        subprocess.run([F.XELATEX, "-interaction=nonstopmode", os.path.basename(chk)], cwd=work,
                       stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
        logf = os.path.join(work, "_fontcheck.log")
        log = open(logf, errors="replace").read() if os.path.exists(logf) else ""
        missing = set(re.findall(r'The font "([^"]+)" cannot be found', log))
        for fam, reg, bold in todo:
            ok[key((fam, reg, bold))] = not (reg in missing or bold in missing)
        json.dump(ok, open(FONT_CHECK, "w"))
    return [(fam, _fam_switch(i), _fam_setup(i, reg, bold)) for i, (fam, reg, bold) in enumerate(sysf)
            if ok.get(key((fam, reg, bold)))]


def font_pre(nodes):
    """the setup lines the figure file needs for the font families its nodes use."""
    out = []
    for n in nodes:
        s = n.get("setup")
        if s and s not in out:
            out.append(s)
    return out


def per_fam_all(cands):
    s = set()
    for c in cands:
        s.update(c)
    return sorted(s)


def _uniq(seq):
    out = []
    for s in seq:
        if s and s not in out:
            out.append(s)
    return out


_CONF_SETS = [
    ("B", "R", "P"), ("D", "O", "0", "Q", "U"), ("G", "C", "6", "E"), ("S", "5"), ("Z", "2"), ("I", "l", "1", "|", "t"),
    ("U", "V", "Y"), ("N", "M", "W"), ("K", "X"), ("A", "4"), ("E", "F"), ("T", "Y", "F"), ("J", "U"), ("b", "h", "k"),
    ("n", "m", "r"), ("c", "e", "o"), ("a", "o", "e"), ("u", "v", "y"), ("x", "z"), ("3", "8", "9"), ("5", "6"),
]
_CONF_OF = {}
for _cs in _CONF_SETS:
    for _ch in _cs:
        _CONF_OF.setdefault(_ch, []).extend(c for c in _cs if c != _ch)
_WORDS = None


def _token_replacements(tk):
    """a token plus its spellings with OCR-confused characters replaced (O/0, B/R, l/I/1 ...):
    every single replacement, and every combination inside tokens of at most 3 letters ('RSO' -> 'BS0')."""
    al = tk.strip("()（）[]:：,，.。")
    if not al or len(al) > 8:
        return [tk]
    if al.isdigit() or _HEX.fullmatch(al):
        return [tk]                                # digits the OCR read are trusted ('22' never becomes 'Z2')
    a0 = tk.index(al)
    head, tail = tk[:a0], tk[a0 + len(al):]
    reps = set()
    for j, ch in enumerate(al):
        if ch.isdigit():
            continue                               # a digit is never turned into a letter here
        reps.update(al[:j] + r + al[j + 1:] for r in _CONF_OF.get(ch, []))
    if len(al) <= 3:
        combos = [""]
        for ch in al:
            combos = [c + r for c in combos for r in [ch] + ([] if ch.isdigit() else _CONF_OF.get(ch, []))]
        reps.update(combos)
    reps.discard(al)
    return _uniq([tk] + [head + r + tail for r in sorted(reps)])


def _respacings(text):
    """the text with every subset of its spaces removed (the OCR breaks words: 'F litO B yte0',
    or merges tokens): up to 16 spellings, the OCR spacing first."""
    toks = text.split(" ")
    m = len(toks) - 1
    if m == 0:
        return [text]
    masks = list(range(1 << m)) if m <= 4 else [0, (1 << m) - 1]
    out = []
    for mask in sorted(masks, key=lambda k: (bin(k).count("1"), k)):
        s = toks[0]
        for i in range(m):
            s += ("" if (mask >> i) & 1 else " ") + toks[i + 1]
        out.append(s)
    return _uniq(out)


def _spellings(text, cap=40):
    """token replacements combined on top of a spelling: the spelling itself, every single-token
    replacement, and every combination while there are at most `cap` of them."""
    per = [_token_replacements(tk) for tk in text.split(" ")]
    prod = 1
    for p in per:
        prod *= len(p)
    if prod <= cap:
        combos = [""]
        for p in per:
            combos = [c + (" " if c else "") + t for c in combos for t in p]
        return _uniq(combos)
    out = [text]
    for n, p in enumerate(per):
        out.extend(" ".join(q[0] if k != n else t for k, q in enumerate(per)) for t in p[1:])
    return _uniq(out)


def _variants(text):
    """text candidates: the OCR text plus head/tail trims of 1..3 characters (OCR turns neighbouring
    strokes into pseudo characters, e.g. an arrow tip read as '4')."""
    out = [text]
    for k in (1, 2, 3):
        if len(text) - k >= 1:
            out.append(text[k:])
            out.append(text[:-k])
    out.append(unicodedata.normalize("NFKC", text))       # full-width parentheses / punctuation read by the OCR
    return _uniq(t.strip() for t in out)


_VOCAB = None


def _vocab():
    """what a label may say: the tokens of the document's own text (the converted chapters) with their
    counts, an index of those tokens by 'one character deleted' keys, and an English word list."""
    global _VOCAB
    if _VOCAB is None:
        import glob
        V = {}
        for fn in glob.glob(os.path.join(F.REPO, "chapters/*.tex")) + glob.glob(os.path.join(F.REPO, "front/*.tex")):
            try:
                with open(fn, encoding="utf-8") as fh:
                    for tk in re.findall("[A-Za-z0-9_]+", fh.read()):
                        V[tk] = V.get(tk, 0) + 1
            except OSError:
                pass
        idx = {}
        for tk, n in V.items():
            if len(tk) >= 4 and n >= 2 and not tk.isdigit() and tk.isascii() and "_" not in tk:
                for j in range(len(tk)):
                    idx.setdefault(tk[:j] + tk[j + 1:], []).append(tk)
        W = set()
        try:
            with open("/usr/share/dict/words", encoding="utf-8", errors="ignore") as fh:
                W = set(w.strip().lower() for w in fh)
        except OSError:
            pass
        _VOCAB = (V, idx, W)
    return _VOCAB


_HEX = re.compile(r"0[xX][0-9A-Fa-f]+")
_BAD_HEX = re.compile(r"[ODQ][xXzZ][0-9A-Fa-f]+")
_LOOK = {"O": "0", "o": "0", "Q": "0", "D": "0", "l": "1", "I": "1", "|": "1", "Z": "2", "S": "5", "B": "8",
         "q": "9", "g": "9", "G": "6"}           # letters the OCR writes for digits ...
_RLOOK = {"0": "OoQD", "1": "lI", "2": "Z", "5": "S", "8": "B", "9": "gq", "6": "G"}   # ... and vice versa
_TOKEN = re.compile(r"[A-Za-z0-9_]*[A-Za-z][A-Za-z0-9_]*")      # a run of characters with at least one letter
_HEXCAPS = re.compile(r"[A-Fa-f]{2,}")                        # the digit part of a hex number: '0xFFF_FFFF'
_DIGITLIKE = set(_LOOK) | {"U"}                            # capitals an OCR reads for a digit
_INDEXED = re.compile(r"([A-Za-z]+)([0-9]{1,2})")             # a word followed by a 1-2 digit index: 'Mode0', 'Vector31'


def _part_known(p):
    V, idx, W = _vocab()
    if p in V or (p.lower() in W and (p.islower() or p.istitle() or p.isupper())) \
            or _HEX.fullmatch(p) or _HEXCAPS.fullmatch(p):
        # an English word only in its own case ('Flit', 'flit', 'FLIT'); 'FIt' is a misreading of one
        return True
    if len(p) > 4 and p.endswith("s") and (p[:-1] in V or p[:-1].lower() in W):
        return True                             # the plural of a word of the document ('errors')
    if len(p) < 3:
        return not (len(p) == 2 and p[1].isdigit() and p[0] in _LOOK and p[0] in _LOOK
                    and (_LOOK[p[0]] + p[1]) in V)      # 'Z2' -> '22'
    if any(ch.isdigit() for ch in p):
        # a word with a digit in it: known as a document token ('Space2', 'ERS0'), or as a known word
        # followed by a 1-2 digit index ('Mode0', 'Flit0', 'Vector31'); 'Tab1e' (digit inside) is not
        m = _INDEXED.fullmatch(p)
        return bool(m) and (m.group(1) in V or m.group(1).lower() in W or _part_known(m.group(1)))
    parts = re.findall(r"[A-Z]+(?![a-z])|[A-Z][a-z]+|[a-z]+", p)
    def ok(q):                                   # a part is a word of the document / the language, or a capital
        if len(q) == 1:                           # initial ('MsgType' = 'Msg' + 'Type'); a lone capital that looks
            return q.isupper() and q not in _DIGITLIKE   # like a digit is a misread digit ('ModeO' is 'Mode0')
        return q in V or q.lower() in W
    if len(parts) > 1 and all(ok(q) for q in parts):
        return True          # 'MsgType', 'VlanId': known words behind a capital initial
    return False


def _token_known(tk):
    """a token the labels may contain: a document token, an English word, a (hex) number, a short capital
    run, or known parts with short capitals / digits ('ByteA', 'Flit0'); '_' joins known parts.
    An identifier of the document (joined with '_', or with a digit or a capital inside: 'Write_with',
    'TAOpcode', 'Flit0_Field') is only known as the document spells it: 'Wite_with' is a misreading even
    though 'wite' is a word of the language, and a text set from it would read wrong while looking right."""
    parts = tk.split("_")
    ident = len(parts) > 1 or any(ch.isdigit() for ch in tk) or re.search(r"[a-z][A-Z]", tk) is not None
    if not ident:
        return all(not _BAD_HEX.fullmatch(p) and _part_known(p) for p in parts)   # 'OxFF' is not a word
    V = _vocab()[0]
    for p in parts:
        if _BAD_HEX.fullmatch(p):
            return False
        m = _INDEXED.fullmatch(p)
        if not (p in V or p.isdigit() or _HEX.fullmatch(p) or (len(p) <= 2 and p.isupper())
                or (m and m.group(1) in V) or (len(p) <= 3 and p.isupper() and p not in ("ODQ",))):
            return False
    return True


_CJK = None


def _doc_cjk():
    """the Chinese characters the document's own text uses (chapters and front matter)"""
    global _CJK
    if _CJK is None:
        import glob
        cs = set()
        for fn in glob.glob(os.path.join(F.REPO, "chapters/*.tex")) + glob.glob(os.path.join(F.REPO, "front/*.tex")):
            try:
                with open(fn, encoding="utf-8") as fh:
                    cs.update(ch for ch in fh.read() if "\u4e00" <= ch <= "\u9fff")
            except OSError:
                pass
        _CJK = cs
    return _CJK


_CJK_RUN = re.compile(r"[\u4e00-\u9fff]+")
_PAIRS = None


def _cjk_pairs():
    """the pairs of Chinese characters that sit side by side anywhere in the document"""
    global _PAIRS
    if _PAIRS is None:
        pa = set()
        for run in _CJK_RUN.findall(_doc_stream()):
            pa.update(a + b for a, b in zip(run, run[1:]))
        _PAIRS = (pa, set(p[0] for p in pa), set(p[1] for p in pa))
    return _PAIRS


def _off_by_one_cjk(text):
    """pairs of Chinese characters of a reading that never sit side by side in the document, while changing
    either one of the two gives a wording the document does use on both sides of it: one of the two is misread
    ('护展' for '扩展': 信扩展 is the document's wording)"""
    pa, first, second = _cjk_pairs()
    bad = []
    for run in _CJK_RUN.findall(unicodedata.normalize("NFKC", text or "")):
        for k in range(len(run) - 1):
            a, b = run[k], run[k + 1]
            if a + b in pa:
                continue
            prev = run[k - 1] if k > 0 else ""
            nxt = run[k + 2] if k + 2 < len(run) else ""
            for c in first | second:
                if c in (a, b):
                    continue
                if ((not prev or prev + c in pa) and c + b in pa) or ((not nxt or c + nxt in pa) and a + c in pa):
                    bad.append(a + b)
                    break
    return bad


def _odd_chars(text):
    """characters of the document's script that the document itself never uses ('香' read for '否')"""
    cs = _doc_cjk()
    return sorted(set(ch for ch in unicodedata.normalize("NFKC", text) if "\u4e00" <= ch <= "\u9fff" and ch not in cs))


_STREAM = None


def _doc_stream():
    """the document's own text as one string without spaces or TeX marks, full width forms folded, so that a
    phrase set along a slanted line is looked up as it reads ('PSN=m+1', 'TPACK')"""
    global _STREAM
    if _STREAM is None:
        import glob
        parts = []
        for fn in glob.glob(os.path.join(F.REPO, "chapters/*.tex")) + glob.glob(os.path.join(F.REPO, "front/*.tex")):
            try:
                with open(fn, encoding="utf-8") as fh:
                    t = fh.read()
            except OSError:
                continue
            t = re.sub(r"\\allowbreak\{\}", "", t)
            t = re.sub(r"\\([_%$#&])", r"\1", t)              # \_ and the like stand for the character
            t = re.sub(r"\\[A-Za-z]+\*?(\[[^\]]*\])?", "", t)   # control words
            t = re.sub(r"[{}~^$\\]", "", t)
            parts.append(re.sub(r"\s+", "", unicodedata.normalize("NFKC", t)))
        _STREAM = "\n".join(parts)
    return _STREAM


def _slant_unsupported(text):
    """what of a line of type found along a slanted line is not the document's own wording.  Such a line is
    read by the OCR alone (alike in enlarged crops), so every term of it has to stand in the document as it
    reads - 'Write_with_atomic_store_add', 'INI_TASSN', 'TPACK'; an 'M+1' the document only knows as 'm+1'
    is not - and its brackets have to close: a line whose last glyph is joined to an arrow of the drawing is
    cut short by the OCR ('PSN=m+2' for 'PSN=m+2)')."""
    t = unicodedata.normalize("NFKC", text)
    bad = []
    if any(ch in t for ch in ":;|") or t.count("(") != t.count(")") or t.count("[") != t.count("]") or t.count("{") != t.count("}"):
        bad.append("(punctuated or bracketed amiss)")
    doc, low = _doc_stream(), _doc_stream().lower()
    for x in re.findall(r"[A-Za-z0-9_]+=[A-Za-z0-9_]+(?:[+\-][A-Za-z0-9_]+)*", t):
        if x not in doc and x.lower() in low:                  # 'PSN=M+1': the document sets 'PSN=m+1'
            bad.append(x)
    for w in re.findall(r"[A-Za-z0-9_]+", t):
        n = sum(ch.isalnum() for ch in w)
        if n >= 4:
            if w not in doc and not ("_" in w and all(p in doc for p in w.split("_") if p)):
                bad.append(w)
        elif n and w not in doc and w.lower() in low:         # the document has the word, in another case
            bad.append(w)
    return bad


# identifiers that the vocabulary of the document does not contain but that were confirmed by hand,
# each against the table or the text it belongs to (table 9-1 of chapter 9, table B-1, appendix E)
VERIFIED_TERMS = set("""dport Eth EthType INST_SEL MEM_ATTR MTMC_PTR MTMC NS_S2_TSZ PRIV_SEL S2_VMID
    SECURE_SEL S_S2_TSZ TCT_FMT TCT_PTR MAPT_BTA TOKEN_CHK""".split())


def _unknown_tokens(text):
    """tokens of a label that are neither document vocabulary nor English words ('Switcn', 'Spaceo')."""
    t = unicodedata.normalize("NFKC", text)
    return [tk for tk in _TOKEN.findall(t) if not _token_known(tk)]


def _edit_ok(a, b):
    """is the one-character change from token a to vocabulary token b one the OCR could make?
    letters change to letters or look-alike digits; digits change to digits or look-alike letters;
    an inserted or deleted character must be a letter (the digits of an identifier stay)."""
    if len(a) == len(b):
        for x, y in zip(a, b):
            if x == y:
                continue
            if x.isalpha() and y.isalpha():
                continue                        # letter for letter; a digit never stands in for another digit
            if not ((x.isalpha() and y == _LOOK.get(x)) or (y.isalpha() and x == _LOOK.get(y))):
                return False
        return True
    if len(a) == len(b) + 1:                    # one character of a deleted
        for j in range(len(a)):
            if a[:j] + a[j + 1:] == b:
                return a[j].isalpha()
        return False
    for j in range(len(b)):                     # one character inserted
        if b[:j] + b[j + 1:] == a:
            return b[j].isalpha()
    return False


def _vocab_variants(text):
    """spellings with an unknown token replaced by a vocabulary token one character away ('Switcn' ->
    'Switch', 'Spaceo' -> 'Space0', 'nterrupt' -> 'Interrupt', 'Z2' -> '22'), and hex numbers read with
    O/D/z.  The digits of an identifier are never changed ('Space2' does not become 'Space0')."""
    out, frontier = [], [text]
    for _ in range(3):                            # one unknown token per step, until none is left
        nxt = []
        for t in frontier:
            for c in _vocab_variants1(t):
                if c not in out:
                    out.append(c)
                    nxt.append(c)
        frontier = nxt
        if not nxt:
            break
    return out


def _vocab_variants1(text):
    """the spellings of `text` with one unknown token replaced"""
    V, idx, W = _vocab()
    out = []
    toks = re.split(r"([A-Za-z][A-Za-z0-9_]*)", text)
    for n, tk in enumerate(toks):
        if not tk or _token_known(tk):
            continue
        reps = set()
        for cand in idx.get(tk, ()):            # a letter the OCR dropped: 'nterrupt' -> 'Interrupt'
            if _edit_ok(tk, cand):
                reps.add(cand)
        for j in range(len(tk)):                # a letter the OCR inserted
            for cand in idx.get(tk[:j] + tk[j + 1:], ()):
                if _edit_ok(tk, cand):
                    reps.add(cand)
        for j in range(len(tk)):                # a letter the OCR added: 'Entityb' -> 'Entity'
            cand = tk[:j] + tk[j + 1:]
            if len(cand) >= 5 and (V.get(cand, 0) >= 1 or cand.lower() in W) and _edit_ok(tk, cand):   # 'Correactable' -> 'Correctable'
                reps.add(cand)
        for j, ch in enumerate(tk):             # look-alike substitutions checked against the vocabulary
            for c2 in _LOOK.get(ch, "") + _RLOOK.get(ch, ""):
                cand = tk[:j] + c2 + tk[j + 1:]
                if cand in V or cand.lower() in W or _INDEXED.fullmatch(cand) and _part_known(cand):
                    reps.add(cand)
        fixed = "_".join("0x" + p[2:] if _BAD_HEX.fullmatch(p) else p for p in tk.split("_"))   # 'OxFFF' -> '0xFFF'
        if fixed != tk and all(_HEX.fullmatch(p) or re.fullmatch("[0-9A-Fa-f]+", p) or _token_known(p)
                               for p in fixed.split("_")):
            reps.add(fixed)
        for cand in sorted(reps, key=lambda c: (-V.get(c, 0), c))[:6]:
            out.append("".join(toks[:n] + [cand] + toks[n + 1:]))
    return _uniq(out)


def _edist(a, b):
    """edit distance (unit cost) of two strings"""
    a, b = a.replace(" ", ""), b.replace(" ", "")
    if a == b:
        return 0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _compatible(a, b):
    """may the candidate token `b` be the OCR token `a` with misread glyphs: the same token, single lookalike
    substitutions, or an unknown token replaced by a word of the document or the dictionary."""
    return a == b or _edit_ok(a, b) or (len(a) >= 3 and bool(_unknown_tokens(a)) and not _unknown_tokens(b))


_IDENT = re.compile(r"[A-Za-z]{1,4}[0-9]{1,4}|[0-9]{1,4}[A-Za-z]{1,4}")


def _ident_like(tk):
    """a token built like an identifier of the specification (CA127, MA119, S3, b1b0, 128b): not a word, and
    no misread word either"""
    return bool(_IDENT.fullmatch(tk))


def _known_identifier(tok):
    return tok in _underscore_tokens()


def _unknown_words(text):
    """the unknown tokens that are words (identifier-like tokens left out)"""
    return [t for t in _unknown_tokens(text) if not _ident_like(t) and not _known_identifier(t)]


def _word_penalty(text):
    """penalty for tokens that are neither document vocabulary nor English words: a prior towards
    correctly spelled labels ('Aqaress' -> 'Address', 'Switcn' -> 'Switch'); never a hard constraint."""
    # a word that is neither in the document nor in the dictionary is far more often a misread glyph than a real word
    return 0.40 * min(2, len(_unknown_words(text)))


def _probe(fig, work, FONTS, cells, tag):
    """render text cells (key, text, family, bold) on a grid and measure their ink.
    Returns boxes{key: (wd, ht, dp) in TeX pt} and ink{key: (ix0, iy0, ix1, iy1, count, bitmap)} with the
    ink box relative to the cell's anchor in bp."""
    ch, x_max, y_max = 34.0, 575.0, 820.0
    pages, meta = [], {}
    tex = [BASE + "".join(fs[2] for fs in FONTS) + "\\usepackage[margin=0pt]{geometry}\n\\begin{document}\n"]
    for key, t, f, b in cells:
        tex.append("\\sbox0{%s%s\\fontsize{%.1f}{%.1f}\\selectfont %s}\\typeout{FVBOX|%s|\\the\\wd0|\\the\\ht0|\\the\\dp0}\n" % (
            FONTS[f][1], "\\bfseries" if b else "", REF_SIZE, REF_SIZE * 1.2, tex_escape(t),
            "|".join(str(int(x)) for x in key)))
    page, cx, cy = [], 10.0, 40.0
    for key, t, f, b in cells:
        w = math.ceil((REF_SIZE * sum(1.0 if ord(c) >= 0x2E80 else 0.62 for c in t) + 16.0) * 2.0) / 2.0   # multiple of 0.5bp: cell anchors on the render grid
        if cx + w > x_max:
            cx, cy = 10.0, cy + ch
        if cy + ch > y_max:
            pages.append(page)
            page, cx, cy = [], 10.0, 40.0
        meta[key] = (len(pages), cx, cy, w)
        page.append((key, t, f, b))
        cx += w
    pages.append(page)
    for pi, pg in enumerate(pages):
        tex.append("\\noindent\\begin{tikzpicture}[x=1bp,y=1bp]\\path[use as bounding box] (0,0) rectangle (595,-830);\n")
        for key, t, f, b in pg:
            pi_, cx, cy, w = meta[key]
            fnt = FONTS[f][1] + ("\\bfseries" if b else "") + "\\fontsize{%.1f}{%.1f}\\selectfont" % (REF_SIZE, REF_SIZE * 1.2)
            tex.append("\\node[anchor=north west,inner sep=0pt,font=%s] at (%.2f,%.2f) {%s};\n" % (fnt, cx, -cy, tex_escape(t)))
        tex.append("\\end{tikzpicture}\n")
        if pi < len(pages) - 1:
            tex.append("\\newpage\n")
    tex.append("\\end{document}\n")
    probe = os.path.join(work, fig.name + "_probe%s.tex" % tag)
    open(probe, "w").write("".join(tex))
    run_xelatex(probe, passes=1)
    log = open(os.path.join(work, fig.name + "_probe%s.log" % tag), errors="replace").read()
    nk = len(cells[0][0])
    boxes = {}
    flat = "".join(log.split())          # TeX wraps long log lines
    for m in re.finditer("FVBOX[|]((?:[0-9]+[|]){%d})([0-9.]+)pt[|]([0-9.]+)pt[|]([0-9.]+)pt" % nk, flat):
        nums = [int(x) for x in m.group(1).split("|") if x != ""]
        boxes[tuple(bool(v) if j == nk - 2 else v for j, v in enumerate(nums))] = (float(m.group(2)), float(m.group(3)), float(m.group(4)))
    doc = pymupdf.open(os.path.join(work, fig.name + "_probe%s.pdf" % tag))
    zoom = 4.0
    ink = {}
    for key, (pi, cx, cy, w) in meta.items():
        page = doc[pi]
        r = pymupdf.Rect(cx - 2, cy - 2, cx + w - 4, cy + ch - 4)
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=r, alpha=False)
        a = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width, 3)
        g = (a.min(axis=2) < 150)
        ys, xs = np.nonzero(g)
        if len(xs) == 0:
            continue
        dk = (255.0 - a.min(axis=2).astype(np.float32)) / 255.0
        tot = float(dk.sum())
        ccx = float((dk.sum(axis=0) * np.arange(dk.shape[1], dtype=np.float32)).sum() / tot) / zoom - 2
        ccy = float((dk.sum(axis=1) * np.arange(dk.shape[0], dtype=np.float32)).sum() / tot) / zoom - 2
        ink[key] = (xs.min() / zoom - 2, ys.min() / zoom - 2, (xs.max() + 1) / zoom - 2, (ys.max() + 1) / zoom - 2, int(g.sum()),
                    g[ys.min():ys.max() + 1, xs.min():xs.max() + 1].astype(np.float32), ccx, ccy)
    doc.close()
    return boxes, ink


SPELL_FIX = True                      # False: the texts are taken as given (a table has already settled them by glyph consensus)


def _rot_M(h, w, ang):
    """the affine map that turns a w x h crop by `ang` degrees (counter-clockwise) about its centre onto the
    centre of a canvas that holds all of it.  Returns (map, canvas side)."""
    diag = int(math.ceil(math.hypot(w, h))) + 2
    M = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), ang, 1.0)
    M[0, 2] += diag / 2.0 - w / 2.0
    M[1, 2] += diag / 2.0 - h / 2.0
    return M, diag


def _upright(src, ang, bgc):
    """the crop turned by `ang` degrees (counter-clockwise) about its centre, on a canvas that holds all of
    it: the upright frame of type set along a slanted line.  Returns (image, canvas side)."""
    h, w = src.shape[:2]
    M, diag = _rot_M(h, w, ang)
    return cv2.warpAffine(src, M, (diag, diag), flags=cv2.INTER_LINEAR,
                          borderMode=cv2.BORDER_CONSTANT, borderValue=[float(c) for c in bgc]), diag


def calibrate_text(fig, work):
    """text / font family / weight / size / position of every label, chosen by probe renders compared with
    the original glyphs (family+weight+spelling by the ink overlap, size by the ink height/width, position by
    the ink centre). One family for the whole figure. Vertical labels are tried in every orientation on
    which the OCR read them; the glyph match picks the orientation."""
    labels = fig.labels
    FONTS = [(None, "\\sffamily", ""), (None, "\\rmfamily", "")] + usable_fonts(work)
    nf = len(FONTS)
    BP = 72.27 / 72.0            # measurements are in PDF bp; units/fonts in TeX pt
    ubp = fig.unit / BP          # bp per source pixel
    rots = [list(L.get("rots") or [L.get("rot", 0)]) for L in labels]
    orig = {}
    for i, L in enumerate(labels):
        x0, y0 = int(L["tight"][0]), int(L["tight"][1])
        x1, y1 = int(math.ceil(L["tight"][2])), int(math.ceil(L["tight"][3]))
        for rot in rots[i]:
            src = fig.img[y0:y1, x0:x1]
            diag = 0
            if rot in (1, 3):                     # upright frame of a vertical label
                src = np.ascontiguousarray(np.rot90(src, rot))
            gmask = None
            if rot in (1, 3):                     # upright frame of a vertical label
                src = np.ascontiguousarray(np.rot90(src, rot))
            elif rot:                             # upright frame of type on a slanted line
                M, diag = _rot_M(src.shape[0], src.shape[1], rot)
                if L.get("gmask"):
                    # only the glyphs of this label count: the corners of the turned crop hold neighbouring lines
                    mm = np.zeros(src.shape[:2], np.uint8)
                    for gx, gy, gw, gh in L["gmask"]:
                        mm[max(0, gy - y0):max(0, gy - y0) + gh, max(0, gx - x0):max(0, gx - x0) + gw] = 1
                    gmask = cv2.dilate(cv2.warpAffine(mm, M, (diag, diag), flags=cv2.INTER_NEAREST),
                                       np.ones((3, 3), np.uint8)) > 0
                src = cv2.warpAffine(src, M, (diag, diag), flags=cv2.INTER_LINEAR,
                                     borderMode=cv2.BORDER_CONSTANT, borderValue=[float(c) for c in L["bgc"]])
            cvr = F.cov(src, L["col"], L["bgc"])
            om = (cvr > 0.5)
            if gmask is not None:
                om &= gmask
            if gmask is not None:
                cvr = np.where(gmask, cvr, 0.0)
            slant = isinstance(rot, float)
            if slant:                                        # the turned canvas holds much beside the line of
                ys_, xs_ = np.nonzero(om)                    # type (the corners of the slanted box): only its ink
                if len(xs_):                                 # is compared, in coordinates of the turned canvas
                    bx0, bx1 = max(0, int(xs_.min()) - 1), min(om.shape[1], int(xs_.max()) + 2)
                    by0, by1 = max(0, int(ys_.min()) - 1), min(om.shape[0], int(ys_.max()) + 2)
                    om = np.ascontiguousarray(om[by0:by1, bx0:bx1])
                    cvr = np.ascontiguousarray(cvr[by0:by1, bx0:bx1])
                    ox, oy = float(bx0), float(by0)
                else:
                    ox, oy = 0.0, 0.0
            else:
                ox, oy = (x0, y0) if not rot else (0.0, 0.0)   # upright frame of the crop for a vertical label
            om2 = cv2.resize(om.astype(np.float32), (2 * om.shape[1], 2 * om.shape[0]), interpolation=cv2.INTER_AREA) > 0.5
            wsum = float(cvr.sum())
            ocx = ox + float((cvr.sum(axis=0) * np.arange(cvr.shape[1], dtype=np.float32)).sum() / wsum) if wsum > 0 else ox
            ocy = oy + float((cvr.sum(axis=1) * np.arange(cvr.shape[0], dtype=np.float32)).sum() / wsum) if wsum > 0 else oy
            orig[(i, rot)] = dict(om=om, omd=cv2.dilate(om.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0, om2=om2, d=float(om.sum()) / max(1.0, om.size), ocx=ocx, ocy=ocy,
                                  tw=(om.shape[1] if slant else src.shape[1]) * ubp, th=(om.shape[0] if slant else src.shape[0]) * ubp, rot=rot, diag=diag,
                                  crop=(x0, y0, x1 - x0, y1 - y0))

    # stage 1: the OCR text as read, every family and weight.  A label whose glyphs are small is read again from
    # its own crop (enlarged): the OCR of the whole page loses small text, and both readings are the OCR's.
    reads = []
    for L in labels:
        gh = L["tight"][3] - L["tight"][1]
        try:
            reads.append(fig.reread(L) if gh < 24 and SPELL_FIX else [])      # a table settles its texts itself
        except Exception:                      # the OCR is an external tool
            reads.append([])
    texts = [[L["text"]] for L in labels]
    fixed = [bool(L.get("script")) for L in labels]       # set down by hand (svgbuild.SCRIPTS): its text is not re-spelled
    reads = [r if not fx else [] for r, fx in zip(reads, fixed)]
    cells = [(i, f, b, 0) for i in range(len(labels)) for f in range(nf) for b in (False, True)]
    boxes, ink = _probe(fig, work, FONTS, [(c, texts[c[0]][c[3]], c[1], c[2]) for c in cells], "")

    ocr_text = [L["text"] for L in labels]
    single = []                       # one near-square glyph where the OCR read several characters ('876' over a '5')
    for L in labels:
        tw, th = L["tight"][2] - L["tight"][0], L["tight"][3] - L["tight"][1]
        single.append(int(L.get("nglyph") or 0) == 1 and th > 0 and tw / th < 1.4
                      and sum(1 for ch in L["text"] if not ch.isspace()) > 1)
    nglyph = [int(L.get("nglyph") or 0) for L in labels]

    def assess(cells):
        """{cell+(rot,): candidate dict} for the cells whose probe ink exists.

        score = base + prior + glyph term.  base: ink density and aspect of the probe (which family and weight);
        prior: how plausible the spelling is (OCR text, document vocabulary, as many characters as glyphs);
        glyph term: 1 - IoU of the probe ink against the label's ink.  Where no family reproduces the label's
        glyphs (best IoU < 0.6) every IoU is noise and the prior decides the spelling."""
        out = {}
        nOCR = [sum(1 for ch in t if not ch.isspace() and ch != "_") for t in ocr_text]
        dg = lambda t: "".join(ch for ch in t if ch.isdigit())
        for c in cells:
            i, f, b, v = c
            if c not in ink:
                continue
            text = texts[i][v]
            ix0, iy0, ix1, iy1, cnt, gimg, ccx, ccy = ink[c]
            wd, ht, dp = (x * BP for x in boxes[c])
            d = cnt / max(1.0, (ix1 - ix0) * (iy1 - iy0) * 16.0)
            nch = len(text.strip())
            # --- priors on the spelling itself ---
            ps = 0.0
            # the OCR's spelling, and the same with full-width punctuation folded (the OCR writes CJK-style
            # brackets and colons next to Latin text; the folding is not a change of reading)
            refs = _uniq([ocr_text[i], unicodedata.normalize("NFKC", ocr_text[i])]
                         + [unicodedata.normalize("NFKC", r) for r in reads[i]])
            resp = any(text.replace(" ", "") == r.replace(" ", "") for r in refs)
            if text in refs:
                ps -= 0.05                                # the OCR spelling is right most of the time
            elif resp:
                ps += 0.12                                # only re-spaced: real gains only ('F litO B yte0')
            else:
                # characters changed: on clear glyph evidence only, and the fewer the better (the reading
                # nearest to the OCR's is the likeliest: 'Taple' -> 'Table', not 'Fable')
                ps += 0.12 + 0.10 * max(0, min(_edist(text, r) for r in refs) - 1)
                ps += 0.15 * all(text.count(" ") != r.count(" ") for r in refs)   # keep the OCR's word layout
            one_glyph = single[i] and nch > 1
            if one_glyph:
                ps += 1.0                                # one glyph cannot spell two characters
            if b and (nch < 3 and not any(ord(ch) >= 0x2E80 for ch in text)):
                ps += 0.15                                # bold only on clear evidence
            ps += _word_penalty(text)                     # 'Aqaress' -> 'Address', 'Switcn' -> 'Switch'
            # the digits the OCR read are trusted (unless the new reading is made of document words:
            # 'Spaceo' -> 'Space0', 'ERSO' -> 'ERS0')
            dgd = dg(text) != dg(ocr_text[i]) and not (_unknown_tokens(text) == [] and _unknown_tokens(ocr_text[i]))
            # --- what the label's own ink says.  Only used where no family reproduces the glyphs (every IoU is
            #     noise there) and the spelling has to be decided by the ink's structure and the vocabulary alone ---
            nchar = sum(1 for ch in text if not ch.isspace() and ch != "_")   # an underscore is not a glyph
            # the label has as many glyphs as the text has characters.  The count is trustworthy only where the
            # OCR text nearly fits it (bold small print merges glyphs, and then every count is too low).
            off, off0 = min(3, abs(nchar - nglyph[i])), min(3, abs(nOCR[i] - nglyph[i]))
            # the count is trustworthy only for a single isolated glyph or a one-character reading (bold small
            # print merges glyphs, and then every count is too low and would reward every trimmed spelling)
            trust = single[i] or (off0 <= 1 and nOCR[i] <= 1)
            better = trust and off < off0                 # this spelling fits the glyph count better than the OCR's
            pw = ps + 0.25 * max(0, off - off0)
            if one_glyph:
                pw += 1.0                                # (the weak-evidence prior is totalled from here)
            if resp:
                pw += 0.10                                # where the glyph match is noise it cannot judge the spacing
            if trust and off == 0 and off0 > 0:
                pw -= 0.15                                # exactly as many characters as glyphs
            t0, tt = re.findall(r"[A-Za-z0-9_]+", ocr_text[i]), re.findall(r"[A-Za-z0-9_]+", text)
            lost = len(tt) < len(t0) or any(not _compatible(a, b) for a, b in zip(t0, tt))
            if not better and lost:
                pw += 0.30                                # a word of the label is missing or mangled beyond a misread glyph
            if not better and (len(text) < len(ocr_text[i]) and ocr_text[i].startswith(text) and ocr_text[i][len(text)].isalnum()
                               or len(text) < len(ocr_text[i]) and ocr_text[i].endswith(text) and ocr_text[i][-len(text) - 1].isalnum()):
                pw += 0.15                                # a token cut open at one end ('OxFF' -> 'xFF')
            if dgd:
                ps += 0.15
                if not better:                            # a better glyph count may vouch for the new digits ('89' -> '8')
                    pw += 0.15
            if nchar < nOCR[i] and not better:
                pw += 0.12                                # where the glyph match is noise, a dropped character is suspect
            t1 = [tk for tk in _TOKEN.findall(text) if len(tk) >= 4]
            if any(tk not in t0 and tk not in _vocab()[0] for tk in t1):
                ps += 0.10                                # a dictionary word the document never uses ('Coll')
                pw += 0.10
            for rot in rots[i]:
                O = orig[(i, rot)]
                pm = cv2.resize(gimg, (O["om2"].shape[1], O["om2"].shape[0]), interpolation=cv2.INTER_LINEAR) > 0.5
                inter = float((pm & O["om2"]).sum())
                union = float((pm | O["om2"]).sum())
                iou = inter / union if union else 0.0
                kh = O["th"] / (iy1 - iy0) if iy1 > iy0 else 1.0
                kw = O["tw"] / (ix1 - ix0) if ix1 > ix0 else 1.0
                k = kh if nch == 1 else (math.sqrt(kh * kw) if 0.8 <= kw / kh <= 1.25 else kw)
                # the same glyph match at the text's true scale (nothing stretched): the probe ink scaled by k,
                # its ink centre on the label's ink centre.  This is what the final check of the figure measures,
                # so it also sees the letter spacing and the size, which the stretched match cannot.
                sxp = k / ubp                            # source pixels per bp of the probe
                pu = cv2.resize(gimg, (max(1, int(round((ix1 - ix0) * sxp))), max(1, int(round((iy1 - iy0) * sxp)))),
                                interpolation=cv2.INTER_AREA)
                pum = pu > 0.5
                ptot = float(pu.sum())
                pcx = float((pu.sum(axis=0) * np.arange(pu.shape[1], dtype=np.float32)).sum() / ptot) if ptot else 0.0
                pcy = float((pu.sum(axis=1) * np.arange(pu.shape[0], dtype=np.float32)).sum() / ptot) if ptot else 0.0
                cxo = O["ocx"] - (O["crop"][0] if rot == 0 else 0.0)
                cyo = O["ocy"] - (O["crop"][1] if rot == 0 else 0.0)
                place = np.zeros(O["om"].shape, bool)
                lx, ly = int(round(cxo - pcx)), int(round(cyo - pcy))
                ys0, ys1 = max(0, ly), min(place.shape[0], ly + pum.shape[0])
                xs0, xs1 = max(0, lx), min(place.shape[1], lx + pum.shape[1])
                if ys1 > ys0 and xs1 > xs0:
                    place[ys0:ys1, xs0:xs1] = pum[ys0 - ly:ys1 - ly, xs0 - lx:xs1 - lx]
                # with the 1-pixel tolerance of the final check of the figure (thin strokes never coincide exactly)
                hit_ab = float((O["om"] & cv2.dilate(place, _K3)).sum())
                hit_ba = float((place & O["omd"]).sum())
                iou_u = min(hit_ab / max(1.0, float(O["om"].sum())), hit_ba / max(1.0, float(place.sum())))
                hr, wr = kh / k, kw / k
                # the text block of the right family has the right aspect ratio as well as the right glyphs:
                # with k between the height and the width scale, both stay off when the aspect differs
                base = 0.6 * abs(math.log(max(1e-6, O["d"]) / max(1e-6, d))) \
                    + 0.5 * abs(math.log(max(1e-6, hr))) + 0.35 * abs(math.log(max(1e-6, wr))) \
                    + (0.8 * abs(math.log(kh / kw)) if nch > 1 else 0.0)
                out[c + (rot,)] = dict(score=0.0, base=base, prior=ps, prior_w=pw, iou=iou, iou_u=iou_u, bold=b, fam=f, k=k,
                                       text=text, hr=hr, wr=wr, ink=(ix0, iy0, ix1, iy1), box=(wd, ht, dp), d=d, cc=ccx, ccr=ccy,
                                       r=rot)
        best, bestu = {}, {}
        for key, cnd in out.items():
            best[key[0]] = max(best.get(key[0], 0.0), cnd["iou"])
            bestu[key[0]] = max(bestu.get(key[0], 0.0), cnd["iou_u"])
        for key, cnd in out.items():
            strong = best[key[0]] >= 0.6
            # the true-scale match counts in proportion to the best one any family reaches for the label: where no
            # family reproduces the glyphs (tiny bold print) it is noise like the stretched match and stays small
            wu = 0.4 * min(1.0, bestu[key[0]] / 0.85)
            cnd["score"] = (cnd["prior"] if strong else cnd["prior_w"]) + cnd["base"] \
                + (1.0 if strong else 0.3) * (1.0 - cnd["iou"]) + wu * (1.0 - cnd["iou_u"])
        globals()["LAST_CANDS"] = out
        return out

    def pick(cands):
        """best candidate of every (label, family) and the figure-wide family."""
        best = {}
        for c, v in cands.items():
            k = (c[0], c[1])
            if k not in best or v["score"] < best[k]["score"]:
                best[k] = dict(v, cell=c)
        fams = _uniq(c[1] for c in cands)
        tot = {f: sum(best[(i, f)]["score"] for i in range(len(labels)) if (i, f) in best) /
               max(1, sum(1 for i in range(len(labels)) if (i, f) in best)) for f in fams}
        return best, min(fams, key=lambda f: (round(tot[f], 3), f)), tot

    def probe_more(cells, tag):
        """probe the new cells, keep their measurements, and take every cell into account again."""
        boxes2, ink2 = _probe(fig, work, FONTS, [(c, texts[c[0]][c[3]], c[1], c[2]) for c in cells], tag)
        boxes.update(boxes2)
        ink.update(ink2)
        probed.extend(cells)                  # every cell probed so far takes part in the choice
        return assess(probed)

    cells_all = [(i, f, b, 0) for i in range(len(labels)) for f in range(nf) for b in (False, True)]
    probed = list(cells_all)
    cands = assess(probed)
    if not cands:
        return []
    best, fbest, tot = pick(cands)
    fams2 = sorted(tot, key=lambda f: (round(tot[f], 3), f))[:3]     # further spellings: best three families only

    def weak_labels(limit):
        return [i for i in range(len(labels)) if not fixed[i]
                and ((i, fbest) not in best or best[(i, fbest)]["iou"] < limit
                or not (0.85 <= best[(i, fbest)]["hr"] <= 1.18) or not (0.80 <= best[(i, fbest)]["wr"] <= 1.25)
                or _unknown_tokens(best[(i, fbest)]["text"]))]        # not a word of the document: try to correct it

    # stage 2: labels that do not match well -> trimmed / re-spaced / re-read spellings
    weak = weak_labels(0.9) if SPELL_FIX else []
    if weak:
        cells2 = []
        for i in weak:
            extra = []
            if labels[i].get("alt"):
                extra.append(labels[i]["alt"])
            for r in reads[i]:                            # the label re-read by the OCR, upscaled
                extra += _variants(r) + _vocab_variants(r)
            extra += _variants(labels[i]["text"]) + _respacings(labels[i]["text"]) + _vocab_variants(labels[i]["text"])
            texts[i] = _uniq(texts[i] + extra)
            cells2 += [(i, f, b, v) for v in range(1, len(texts[i])) for f in fams2 for b in (False, True)]
        cands = probe_more(cells2, "b")
        best, fbest, tot = pick(cands)
        if fbest not in fams2:                  # the new spellings are also probed in the family the figure now uses
            fams2.append(fbest)
    # stage 3: OCR-confused characters (O/0, B/R ...) and vocabulary corrections on top of the best spellings so
    # far (the few best per label: the right correction may sit on the NFKC variant, not on the OCR text itself)
    weak = weak_labels(0.9) if SPELL_FIX else []
    if weak:
        cells3 = []
        ranked = {}
        for key, cnd in sorted(cands.items(), key=lambda kv: kv[1]["score"]):
            ranked.setdefault(key[0], [])
            if cnd["text"] not in ranked[key[0]]:
                ranked[key[0]].append(cnd["text"])
        for i in weak:
            n0 = len(texts[i])
            extra = []
            for t in ranked.get(i, [])[:3]:
                extra += _spellings(t) + _vocab_variants(t)
            texts[i] = _uniq(texts[i] + extra
                            + (list("0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz")
                               if single[i] and (i, fbest) in best and len(best[(i, fbest)]["text"].strip()) == 1
                               else []))          # one isolated glyph: compare it with every letter and digit
            cells3 += [(i, f, b, v) for v in range(n0, len(texts[i])) for f in fams2 for b in (False, True)]
        if cells3:
            cands = probe_more(cells3, "c")
            best, fbest, tot = pick(cands)
    # a label that does not match in the figure's family may take another family when it matches much
    # better there (its node carries its own family switch)
    for i in range(len(labels)):
        cur = best[(i, fbest)]["iou_u"] if (i, fbest) in best else 0.0       # the match at the true scale
        if cur >= 0.85:
            continue
        alt = [(best[(i, f)]["iou_u"], -f) for f in _uniq(c[1] for c in cands) if (i, f) in best and f != fbest]
        if alt:
            iou_f, nf_ = max(alt)
            if (iou_f >= 0.80 and iou_f >= cur + 0.04) or (cur < 0.60 and iou_f >= 0.60 and iou_f >= cur + 0.15):
                fig.warn.append("label %r uses family %r (IoU %.2f instead of %.2f)" % (
                    labels[i]["text"], FONTS[-nf_][0], iou_f, cur))
                best[(i, fbest)] = best[(i, -nf_)]
    nodes = []
    for i, L in enumerate(labels):
        if (i, fbest) not in best:
            fig.warn.append("label %r has no probe ink" % L["text"])
            continue
        c = best[(i, fbest)]
        k, (ix0, iy0, ix1, iy1), (wd, ht, dp) = c["k"], c["ink"], c["box"]
        icx = (c["cc"] - wd / 2.0) * k          # ink centre relative to the text-box centre (bp)
        icy = (c["ccr"] - (ht + dp) / 2.0) * k
        O = orig[(i, c["r"])]
        nx, ny = O["ocx"] - icx / ubp, O["ocy"] - icy / ubp   # coverage centroids: sub-pixel on both sides
        if c["r"]:                               # node centre in the upright frame -> image frame
            cx0, cy0, cw, ch = O["crop"]         # crop origin / size in the image frame
            if c["r"] in (1, 3):
                ddx, ddy = nx - ch / 2.0, ny - cw / 2.0      # offset from the crop centre, upright frame
                dx, dy = (-ddy, ddx) if c["r"] == 1 else (ddy, -ddx)
            else:                                # a slanted line: undo the rotation about the crop centre
                dg = O.get("diag") or 1
                ddx, ddy = nx - dg / 2.0, ny - dg / 2.0
                a = math.radians(c["r"])
                dx, dy = math.cos(a) * ddx - math.sin(a) * ddy, math.sin(a) * ddx + math.cos(a) * ddy
            nx, ny = cx0 + cw / 2.0 + dx, cy0 + ch / 2.0 + dy
        if c["text"] != L["text"]:
            fig.warn.append("label %r -> %r (chosen by glyph match, IoU %.2f)" % (L["text"], c["text"], c["iou"]))
        nodes.append(dict(text=c["text"], col=fig.col_name(L["col"]), colrgb=[float(v) for v in np.asarray(L["col"], float).ravel()[:3]], x=nx, y=ny,
                          size=REF_SIZE * k, bold=c["bold"], fam=c["fam"], famname=FONTS[c["fam"]][1],
                          setup=FONTS[c["fam"]][2], hr=c["hr"], giou=c["iou"], i=i, d_orig=O["d"], d_probe=c["d"],
                          rotate=(-float(c["r"]) if isinstance(c["r"], float) else {0: 0, 1: -90, 3: 90}[c["r"]])))
        if not (0.85 <= c["hr"] <= 1.18):
            fig.warn.append("label %r height ratio %.2f (size %.1fpt, bold=%s)" % (c["text"], c["hr"], REF_SIZE * k, c["bold"]))
        if c["iou"] < 0.6:
            fig.warn.append("label %r glyph mismatch (probe IoU %.2f) - check the OCR text" % (c["text"], c["iou"]))
    fig.font = FONTS[fbest][0] or ("Latin Modern Sans" if fbest == 0 else "Latin Modern Roman")
    return nodes


# ------------------------------------------------------------------ verification
# ------------------------------------------------------------------ text evidence
# The glyph IoU of a label shows that its reading is right only when a font like the source's is available;
# otherwise the IoU of a correct label stays low (commonly 0.4-0.8).  Such a label needs other, independent
# support for its reading before it is accepted:
#   reread - a second OCR pass on the source bitmap (the label's crop enlarged) reads the same text
#   vocab  - every Latin token is a word of the document / the language / a number, and every run of two or
#            more Chinese characters occurs in the document's text
#   glyph  - each character of the reading is among the best template matches of its glyph (two fonts of
#            template, so this does not depend on the font drawn into the figure)
RELAX_TEXT = True         # False: labels are accepted by glyph IoU only
TINY_TYPE = 14.0       # source pixels of type size below which the OCR's reading of a word is not trusted
RELAX_IOU = 0.35          # a label below this IoU is grossly different (another text, another size), whatever the evidence
_HAN = re.compile(u"[\u4e00-\u9fff]{2,}")
_HANCORPUS = None


def _hancorpus():
    global _HANCORPUS
    if _HANCORPUS is None:
        import glob
        parts = []
        for fn in glob.glob(os.path.join(F.REPO, "chapters/*.tex")) + glob.glob(os.path.join(F.REPO, "front/*.tex")):
            try:
                with open(fn, encoding="utf-8") as fh:
                    parts.append(re.sub(u"[^\\u4e00-\\u9fff]+", "|", fh.read()))
            except OSError:
                pass
        _HANCORPUS = "|" + "|".join(parts) + "|"
    return _HANCORPUS


def _alnum(t):
    return "".join(ch for ch in _norm_text(t) if ch.isalnum())


def _alike(t):
    """letters and digits only, spaces and punctuation dropped; look-alike letters and digits are one family"""
    import gridtab as G
    return G.look_alike(_alnum(t))


def source_reread(fig, L, work, tag):
    """A second OCR pass on the source bitmap itself: the label's crop, enlarged so that its glyphs are about
    30 px high.  Returns what was read."""
    import common as C
    x0, y0, x1, y1 = L["tight"]
    gh = max(4.0, y1 - y0)
    s = int(min(8, max(2, int(round(30.0 / gh)))))
    px, py = max(2, int(0.12 * (x1 - x0))), max(2, int(0.25 * gh))
    a, b = int(max(0, math.floor(x0 - px))), int(max(0, math.floor(y0 - py)))
    c, d = int(min(fig.W, math.ceil(x1 + px))), int(min(fig.H, math.ceil(y1 + py)))
    crop = fig.img[b:d, a:c]
    if crop.size == 0:
        return ""
    path = os.path.join(work, "reread_%s_%d.png" % (tag, int(L.get("i", -1))))
    out = []
    turned = isinstance(L.get("rot"), float)          # type set along a slanted line: read in its upright frame
    if turned:
        crop, D = _upright(crop, L["rot"], L["bgc"])
    try:
        for sc in _uniq([s, min(8, 2 * s)]):
            big = cv2.resize(crop, None, fx=sc, fy=sc, interpolation=cv2.INTER_CUBIC)
            if turned:
                # only the line of type itself: the corners of the turned crop hold neighbouring lines
                cv2.imwrite(path, cv2.cvtColor(big, cv2.COLOR_RGB2BGR))
                rows = [w for w in C.ocr(path) if abs(0.5 * (w["y0"] + w["y1"]) - 0.5 * D * sc) <= 0.12 * D * sc
                        and w["conf"] >= 0.3 and w["text"].strip()]
                os.remove(path)
                rows.sort(key=lambda w: w["x0"])
                out.append(" ".join(w["text"] for w in rows))
                continue
            cv2.imwrite(path, cv2.cvtColor(big, cv2.COLOR_RGB2BGR))
            out.append(" ".join(w["text"] for w in C.ocr(path)))
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    return out


def _alike_any(readings, text):
    a = _alike(text)
    return any(r and _alike(r) == a for r in readings)


def glyph_support(fig, L, text):
    """do the glyphs of the label (its ink in the source bitmap) look like the characters of `text`?
    Only when the reading has exactly one alphanumeric character per glyph."""
    import gridtab as G
    boxes, _ = G.glyph_boxes(fig.img, L["tight"], L["col"], L["bgc"])
    chars = [ch for ch in unicodedata.normalize("NFKC", text) if ch.isalnum()]
    if not boxes or len(chars) != len(boxes):
        return False, (len(chars), len(boxes))
    good, worst = 0, 9.9
    for ch, g in zip(chars, boxes):
        x0, x1, y0, y1 = g
        m = (F.cov(fig.img[y0:y1, x0:x1], L["col"], L["bgc"]) > 0.5).astype(np.uint8)
        cands = G.classify_glyph(m)
        if not cands:
            continue
        top = cands[0][1]
        mine = max([iou for c, iou in cands if G.look_alike(c) == G.look_alike(ch)] or [0.0])
        worst = min(worst, top - mine)
        if mine >= top - 0.12:
            good += 1
    return good >= math.ceil(0.85 * len(boxes)), worst


def render_reread(fig, L, i):
    """what the OCR reads in the rendered figure where the label is: the drawing is crisp type, so this
    says whether the label is legible, where it belongs, and with what text.  Turned labels are read from
    both turnings of their strip."""
    import common as C
    ren = getattr(fig, "render", None)
    if ren is None:
        return []
    tx0, ty0, tx1, ty1 = L["tight"]
    mx, my = max(6.0, 0.10 * (tx1 - tx0)), max(6.0, 0.10 * (ty1 - ty0))
    x0, y0 = int(max(0, math.floor(tx0 - mx))), int(max(0, math.floor(ty0 - my)))
    x1, y1 = int(min(fig.W, math.ceil(tx1 + mx))), int(min(fig.H, math.ceil(ty1 + my)))
    crop = np.ascontiguousarray(ren[y0:y1, x0:x1])
    if not crop.size:
        return []
    sc = max(2.0, min(8.0, 30.0 / max(1.0, min(ty1 - ty0, tx1 - tx0) if L.get("rot") else ty1 - ty0)))
    out = []
    for k in ((0,) if L.get("rot") not in (1, 3) else (1, 3)):
        B = np.ascontiguousarray(np.rot90(crop, k)) if k else crop
        fn = os.path.join(WORK, "_ocr_render%d_%d.png" % (k, os.getpid()))
        try:
            cv2.imwrite(fn, cv2.cvtColor(cv2.resize(B, None, fx=sc, fy=sc, interpolation=cv2.INTER_CUBIC), cv2.COLOR_RGB2BGR))
            out += [r["text"] for r in C.ocr(fn) if r["text"]]
        except Exception as ex:
            out.append("")
            L["render_err"] = repr(ex)
        finally:
            try:
                os.remove(fn)
            except OSError:
                pass
    return out


def text_evidence(fig, i, work, tag, text=None):
    """independent support for the reading of label i (the text that was drawn): a list out of
    ['reread', 'vocab', 'glyph']"""
    L = fig.labels[i]
    text = text if text is not None else L["text"]
    ev = []
    try:
        rr = _readings(fig, L, work, tag)       # taken once per label (after the calibration) and kept
    except Exception as ex:                      # the OCR is an external tool: a failure is no evidence
        rr = []
        L["reread_err"] = repr(ex)
    L["reread"] = " / ".join(r for r in rr if r)
    if _alike_any(rr, text):
        ev.append("reread")
    if not _unknown_words(text) and all(h in _hancorpus() for h in _HAN.findall(unicodedata.normalize("NFKC", text))):
        ev.append("vocab")
    try:
        okg, margin = glyph_support(fig, L, text)
    except Exception:
        okg, margin = False, None
    L["glyph_margin"] = margin
    if okg:
        ev.append("glyph")
    try:
        rrr = render_reread(fig, L, i)
    except Exception:
        rrr = []
    L["render_reread"] = rrr
    key = _alike(text)
    if key and any(key == _alike(t) or (len(key) >= 3 and key in _alike(t)) for t in rrr):
        ev.append("render")
    L["evidence"] = ev
    return ev


def _box_off(r, w):
    """why the ink box of a label is not where the original's is (None when it is): the measures a
    substitute font cannot always meet"""
    out = []
    if not (0.70 <= r["ink_ratio"] <= 1.30):
        out.append("ink %.2f" % r["ink_ratio"])
    if not (0.85 <= r["h_ratio"] <= 1.18):
        out.append("h %.2f" % r["h_ratio"])
    if not (0.80 <= r["w_ratio"] <= 1.25 or abs(r["w_ratio"] - 1.0) * w <= 1.5):
        out.append("w %.2f" % r["w_ratio"])
    if abs(r["dx"]) > max(4.0, 0.12 * w) or abs(r["dy"]) > max(4.0, 0.20 * (r.get("_h") or 1e9)):
        out.append("d(%s,%s)" % (r["dx"], r["dy"]))
    return ", ".join(out) or None


def label_support(r, L):
    """a label that does not reach the glyph IoU is accepted when it sits where the original's does
    and its reading has independent support.  Returns (accepted, how); 'imperfect' in `how` means the
    reading is verified but the substitute font's box is off (a local blemish, not a wrong word)."""
    text = r.get("text") or L.get("text", "")          # the reading as it stands (the node's text)
    if L.get("slanted") and L.get("slant_agree", 0) < 2:
        # type set along a slanted line is read from its turned crops only: a reading met with in two of the
        # three crops at least is type, whatever its glyph IoU (one letter misread still overlaps the rest)
        return False, "the line does not read alike in two of its three enlarged crops"
    off = _off_by_one_cjk(text) if not L.get("manual") else []      # a Chinese character misread for a like one
    if off:
        return False, "characters that never sit side by side in the document (one of them misread): " + ",".join(off)
    if L.get("slanted"):
        bad = _slant_unsupported(text)
        if bad:
            return False, "read along the slanted line, but not a wording of the document: " + ",".join(bad)
    if L.get("force_outline"):                      # listed in OUTLINE, or a fragment of a line of type: its reading
        return False, "its reading is in doubt; traced as outlines"      # is in doubt whatever its glyphs match
    if label_ok(r):
        return True, "pixel"
    if not RELAX_TEXT:
        return False, ""
    w, h = L["tight"][2] - L["tight"][0], L["tight"][3] - L["tight"][1]
    ev = L.get("evidence") or []
    neg = bool(L.get("negative"))
    near = abs(r["dx"]) <= max(8.0, 0.25 * w) and abs(r["dy"]) <= max(8.0, 0.35 * h)
    r["_h"] = h
    tag = "" if not _box_off(r, w) else " (imperfect: %s)" % _box_off(r, w)
    for key, why, floor in (("manual", "read from the source pixels by hand", 0.30),
                            ("ruler", "bit number of a ruler cell", 0.30),
                            ("vocab_read", "re-read against the document's words", RELAX_IOU),
                            ("vocab_fit", "document spelling chosen by the match of its glyphs", RELAX_IOU)):
        # the reading is settled, but the type must still sit on the glyphs: a line set sideways on, or a
        # box that holds a few glyphs of a long line, is traced instead (its reading is right, its place is not)
        if L.get(key):
            if r["iou"] >= floor:
                return True, why + tag
            return False, "reading settled (%s) but the type does not sit on the glyphs (IoU %.2f)" % (why, r["iou"])
    if L.get("wide_read"):                         # a fragment read again over the whole of its OCR box
        if r["iou"] >= RELAX_IOU:
            return True, "read at 5x over the whole of its box"
        return False, "read over the whole of its box, but the type does not sit on the glyphs (IoU %.2f)" % r["iou"]
    unk = [tk for tk in _unknown_tokens(text) if tk not in VERIFIED_TERMS] + _odd_chars(text)
    if unk:
        if L.get("font_px", 99.0) < TINY_TYPE:
            return False, "small type, and a word the document does not use"     # a reading of type this small is not to be trusted
        return False, "a word the document does not use: " + ",".join(unk)
    if "render" in ev and "reread" in ev and near and not neg and not _unknown_tokens(text) and r["iou"] >= RELAX_IOU:
        # the source and the drawing read alike where the label is: a font that is merely unlike the
        # original's, or a box of the original that takes in its neighbour's strokes.  Not for a reading
        # with a word the document never uses: the drawing shows that word, so of course it reads alike.
        return True, "read alike in source and render" + tag
    if r["iou"] < RELAX_IOU:
        return False, ""
    if neg:                                      # a clean re-reading of the source says something else
        return False, "re-reading differs"
    if not near:
        return False, ""
    if not (0.35 <= r["ink_ratio"] <= 2.80 and 0.70 <= r["h_ratio"] <= 1.70 and 0.70 <= r["w_ratio"] <= 1.60):
        return False, ""
    if len(ev) < 2:                              # two independent kinds of support at least
        return False, ""
    return True, "+".join(ev) + tag


def tol_iou(A, B, r=1):
    k = np.ones((2 * r + 1, 2 * r + 1), np.uint8)
    Bd = cv2.dilate(B.astype(np.uint8), k).astype(bool)
    Ad = cv2.dilate(A.astype(np.uint8), k).astype(bool)
    p = float((A & Bd).sum()) / max(1.0, float(A.sum()))
    q = float((B & Ad).sum()) / max(1.0, float(B.sum()))
    return min(p, q)


def label_windows(fig):
    """window of every label: its tight ink box grown by 45 % (>= 4 px) on each side.  A reasonably
    matching glyph stays inside, so colour layers are compared outside these windows and the labels
    inside them."""
    wins = []
    Twin = np.zeros((fig.H, fig.W), bool)
    for L in fig.labels:
        tx0, ty0, tx1, ty1 = L["tight"]
        if L.get("outline"):                    # traced as outlines: only its own box is left out of the comparison;
            mx, my = 3.0, 3.0                   # the drawing around it is compared like any other graphics
        else:
            mx, my = max(4.0, 0.45 * (tx1 - tx0)), max(4.0, 0.45 * (ty1 - ty0))
        x0, y0 = int(max(0, math.floor(tx0 - mx))), int(max(0, math.floor(ty0 - my)))
        x1, y1 = int(min(fig.W, math.ceil(tx1 + mx))), int(min(fig.H, math.ceil(ty1 + my)))
        wins.append((x0, y0, x1, y1))
        Twin[y0:y1, x0:x1] = True
    return wins, Twin


def compare(fig, ren):
    """the render against the original, in four parts:
       ink    - shape: every palette colour at once outside the label windows, tolerance IoU.  Catches
                missing and extra elements whatever their colour.
       colour - blurred colour difference outside the label windows.  Thin anti-aliased lines blend
                with their background and are labelled to neighbouring palette colours on either
                side, so colour layers are not compared pixel by pixel as a whole.
       fills  - the thick parts of every colour layer (fills, thick strokes) pixel by pixel.
       labels - inside their windows: glyph IoU, ink amount and box ratios."""
    rep = dict(colours=[], labels=[], extra_ink=0.0)
    lab_r = F.assign(ren, fig.cen)
    wins, Twin = label_windows(fig)
    out = ~Twin
    if getattr(fig, "soft", False):
        # traced band by band of darkness: a pixel is ink with its band (a tint paler than ink on either side,
        # whatever single pixel of it the JPEG made a shade darker), not with its own shade
        tone_ink = np.asarray(fig.cen, np.float64).min(axis=1) < INK_MAX
        ink_o = (fig.lab >= 0) & tone_ink[np.clip(fig.lab, 0, None)] & out
        ink_r = (lab_r >= 0) & tone_ink[np.clip(lab_r, 0, None)] & out
    else:
        ink_o = (fig.lab >= 0) & (fig.img.min(axis=2) < INK_MAX) & out
        ink_r = (lab_r >= 0) & (ren.min(axis=2) < INK_MAX) & out
    if getattr(fig, "soft", False):
        # ... and a pixel the other side leaves out counts as missing or extra only where it is visibly darker
        # (the chroma noise of the JPEG, a shade of the tint, is not ink the drawing lost)
        dk_o = (255 - fig.img.min(axis=2)).astype(np.int16)
        dk_r = (255 - ren.min(axis=2)).astype(np.int16)
        k1 = np.ones((3, 3), np.uint8)
        ink_o &= ~(~cv2.dilate(ink_r.astype(np.uint8), k1).astype(bool) & (dk_o <= dk_r + SOFT_CONTRAST))
        ink_r &= ~(~cv2.dilate(ink_o.astype(np.uint8), k1).astype(bool) & (dk_r <= dk_o + SOFT_CONTRAST))
    ni = int(ink_o.sum())
    if ni < 30:                                  # (nearly) every label is traced as outlines: no shape left to compare,
        i1 = i2 = 1.0                            # each outline is judged by outline_coverage instead
    else:
        i1, i2 = tol_iou(ink_o, ink_r), tol_iou(ink_o, ink_r, 2)
    rep["ink"] = dict(px=ni, iou=i1, iou2=i2,
                      strict=float((ink_o & ink_r).sum()) / max(1.0, float((ink_o | ink_r).sum())))
    o = cv2.blur(fig.img.astype(np.float32), (5, 5))
    r = cv2.blur(ren.astype(np.float32), (5, 5))
    err = np.abs(o - r).max(axis=2)
    m = ((err > COLOUR_ERR) & out).astype(np.uint8)
    n, cl, st, _ = cv2.connectedComponentsWithStats(cv2.dilate(m, np.ones((5, 5), np.uint8)))
    rep["colour"] = dict(frac=float(m.sum()) / max(1.0, float(ink_o.sum())), blob=int(st[1:, 4].max()) if n > 1 else 0)
    if n > 1:                                    # where the largest error region is and what the two sides show there
        bi = 1 + int(np.argmax(st[1:, 4]))
        sel = cl == bi
        rep["colour"]["at"] = [int(v) for v in st[bi, :4]]
        rep["colour"]["src"] = [int(v) for v in o[sel].mean(axis=0)]
        rep["colour"]["ren"] = [int(v) for v in r[sel].mean(axis=0)]
    k5 = np.ones((5, 5), np.uint8)
    for ci in range(len(fig.cen)):
        A = (fig.lab == ci) & out
        B = (lab_r == ci) & out            # the same nearest-palette labelling on both sides
        thick = F.thick_map(A) > FILL_MIN_THICK
        soft = bool(getattr(fig, "soft", False))
        if soft:                           # traced band by band of darkness: a fill is drawn in the tones of its bands, not in the layer's own colour
            B = ink_r.copy()
        mq = cv2.dilate(thick.astype(np.uint8), k5).astype(bool)
        Aq, Bq = A & mq, B & mq
        # the darkness of the solid ink against the source's: counted where the source is really dark (a pale
        # tint or the anti-aliased edge of the blob inside the two-pixel margin of mq weighs little in the source
        # and upsets the ratio, although the colour of a fill is judged by the colour criterion)
        deep = mq & ((255 - fig.img.min(axis=2)) >= 100)
        mass = ((float((255 - ren.min(axis=2))[deep].sum()) / max(1.0, float((255 - fig.img.min(axis=2))[deep].sum()))
                 if deep.sum() >= 100 else 1.0) if soft else 1.0)
        rep["colours"].append(dict(col=ci, px=int(A.sum()), px_r=int(B.sum()), iou=tol_iou(A, B), iou2=tol_iou(A, B, 2),
                                   strict=float((A & B).sum()) / max(1.0, float((A | B).sum())),
                                   thick_px=int(Aq.sum()), thick_iou=tol_iou(Aq, Bq), thick_mass=mass))
    # everything not accounted for by palette colours / labels in the render
    unk = (lab_r < 0) & (ren.min(axis=2) < INK_MAX) & out
    rep["extra_ink"] = float(unk.sum())
    for L, (x0, y0, x1, y1) in zip(fig.labels, wins):
        O = F.cov(fig.img[y0:y1, x0:x1], L["col"], L["bgc"]) > 0.5
        R = F.cov(ren[y0:y1, x0:x1], L["col"], L["bgc"]) > 0.5
        # only the ink inside the label's own box (grown by 3 px) counts: a frame line that runs through the
        # window is faint in the JPEG original (below the coverage threshold) but crisp in the render, and
        # would make the rendered label look taller and heavier than it is
        core = (L["tight"][0] - x0 - 3, L["tight"][1] - y0 - 3, L["tight"][2] - x0 + 3, L["tight"][3] - y0 + 3)
        O, R = _glyph_ink(O, core), _glyph_ink(R, core)

        def bbox(Z):
            ys, xs = np.nonzero(Z)
            return (xs.min(), ys.min(), xs.max() + 1, ys.max() + 1) if len(xs) else None
        ob, rb = bbox(O), bbox(R)                 # both windows contain the same neighbouring graphics
        rep["labels"].append(dict(text=L["text"], iou=tol_iou(O, R), iou2=tol_iou(O, R, 2),
                                  strict=float((O & R).sum()) / max(1.0, float((O | R).sum())),
                                  ink_ratio=float(R.sum()) / max(1.0, float(O.sum())),
                                  h_ratio=(rb[3] - rb[1]) / max(1.0, ob[3] - ob[1]) if (rb and ob) else 0.0,
                                  w_ratio=(rb[2] - rb[0]) / max(1.0, ob[2] - ob[0]) if (rb and ob) else 0.0,
                                  dx=((rb[0] + rb[2]) - (ob[0] + ob[2])) / 2.0 if (rb and ob) else 99.0,
                                  dy=((rb[1] + rb[3]) - (ob[1] + ob[3])) / 2.0 if (rb and ob) else 99.0))
    return rep


def _glyph_ink(Z, box, frac=0.60):
    """the connected components of Z that lie (at least `frac` of their box) inside `box` (window
    coordinates): the glyphs of the label, not the graphics that run through its window.  A substitute
    font may be wider or taller than the original's glyph, so the glyphs are not required to fit."""
    n, lab, st, _ = cv2.connectedComponentsWithStats(Z.astype(np.uint8), connectivity=8)
    keep = np.zeros(n, bool)
    bx0, by0, bx1, by1 = box
    for k in range(1, n):
        ax, ay, aw, ah = [int(v) for v in st[k, :4]]
        iw, ih = max(0, min(ax + aw, bx1) - max(ax, bx0)), max(0, min(ay + ah, by1) - max(ay, by0))
        if iw * ih >= frac * max(1, aw * ah):
            keep[k] = True
    return keep[lab]


def label_ok(r):
    """a label matches: ink amount within 30 %, box height/width within 15/20 %, and glyph IoU >= 0.80 at
    1 px tolerance; below 6 pt the 1 px overlap is limited by letter-shape differences alone, so the
    tiny labels are judged at 2 px tolerance instead (>= 0.86)."""
    if not (0.70 <= r["ink_ratio"] <= 1.30 and 0.85 <= r["h_ratio"] <= 1.18 and 0.80 <= r["w_ratio"] <= 1.25):
        return False
    if r["iou"] >= 0.80:
        return True
    return r.get("size", 99.0) < 6.0 and r.get("iou2", 0.0) >= 0.86


INK_MAX = 222            # a pixel is ink only if its darkest channel is below this: the faint JPEG ringing
                         # around strokes (and the near-white strokes that would reproduce it) is not ink
INK_IOU = 0.98           # shape: tolerance IoU of all ink (label windows excluded)
COLOUR_ERR = 64          # colour: max-channel difference of the 5x5 blurred images that counts as an error
COLOUR_FRAC = 0.06       #         at most this fraction of the ink pixels may be in error ...
COLOUR_BLOB = 700        #         ... and no connected error region may exceed this many pixels
FILL_MIN_THICK = 3.5     # fills: ink at least this thick (px) is compared pixel by pixel
FILL_IOU = 0.85


RELAX_INK_IOU = 0.975      # relaxed tier: the shape is still the original's, a few hairlines differ in weight
SOFT_CONTRAST = 40                         # band-traced figure: a pixel counts as missing ink only where it is this much darker
RELAX_COLOUR_FRAC = 0.25  #              ... and thin strokes may differ in lightness, but no solid area is of the wrong colour


def verdict(fig, rep, relax=False, labels=True):
    """True when shape, colours, fills and labels all match the original within tolerance; the failing
    parts are listed in rep['bad'].

    relax=True is the relaxed tier for bitmaps drawn with hairlines (a low-resolution original whose text and
    lines are one pixel wide): the shape must still match (ink IoU >= RELAX_INK_IOU) and every label must
    still have its reading verified, but thin strokes may come out lighter or heavier than the original's.
    A solid area of the wrong colour (an error region that fills its box) is still refused.  What needed
    the relaxation is listed in rep['relaxed'].  labels=False leaves the readings of the labels out."""
    bad = []
    relaxed = []
    if rep["ink"]["iou"] < (RELAX_INK_IOU if relax else INK_IOU):
        bad.append("shape")
    elif relax and rep["ink"]["iou"] < INK_IOU:
        relaxed.append("shape: ink IoU %.4f (< %.2f, >= %.3f)" % (rep["ink"]["iou"], INK_IOU, RELAX_INK_IOU))
    col = rep["colour"]
    at = col.get("at") or [0, 0, 1, 1]
    solid = col["blob"] / float(max(1.0, at[2] * at[3])) if col["blob"] else 0.0     # how much of its box the largest error region fills
    area = min(at[2], at[3]) >= 12.0        # an error region is a solid area only when it is thick both ways; a long
    if relax:                               # strip a few pixels tall or wide is a rule drawn lighter or heavier
        if col["frac"] > RELAX_COLOUR_FRAC or (col["blob"] > COLOUR_BLOB and solid > 0.5 and area):
            bad.append("colour")
        elif col["frac"] > COLOUR_FRAC or col["blob"] > COLOUR_BLOB:
            relaxed.append("thin strokes of another lightness: %.1f%% of the ink (<= %.0f%%), largest strip %d px" % (
                100.0 * col["frac"], 100.0 * RELAX_COLOUR_FRAC, col["blob"]))
    elif col["frac"] > COLOUR_FRAC or col["blob"] > COLOUR_BLOB:
        bad.append("colour")
    # the thick parts of every visible colour layer are compared; a palette colour at or above INK_MAX is the
    # halo of the JPEG original and is not redrawn
    bad += ["fill %d" % c["col"] for c in rep["colours"]
            if c["thick_px"] > 200 and (c["thick_iou"] < FILL_IOU or not 0.80 <= c.get("thick_mass", 1.0) <= 1.25)
            and min(fig.cen[c["col"]]) < INK_MAX
            and not getattr(fig, "soft", False)]      # traced band by band: the colours of fills are those of the
                                                       # source pixels; the colour criterion above is what judges them
    # labels=False: the readings are not judged here (a figure whose text is that of the TikZ version already
    # in the document; its parity with that version is what admits it)
    bad += ["label %d" % i for i, r in enumerate(rep["labels"])
            if labels and i < len(fig.labels) and not fig.labels[i].get("outline")
            and not label_support(r, fig.labels[i])[0]]
    # a word that is not in the vocabulary is a misreading - unless the original itself spells it so: a second
    # OCR pass reads it again and its glyphs do look like those characters ('Correactable' in a register map)
    rep["source_typos"] = []
    for i, r in enumerate(rep["labels"]):
        if labels and _unknown_words(r.get("text") or "") and _vocab_variants(r["text"]) \
                and not (i < len(fig.labels) and (fig.labels[i].get("outline") or fig.labels[i].get("manual"))) \
                and not (i < len(fig.labels) and fig.labels[i].get("font_px", 99.0) < TINY_TYPE):
            ev = (fig.labels[i].get("evidence") if i < len(fig.labels) else None) or []
            if "reread" in ev and "glyph" in ev:
                rep["source_typos"].append((i, "/".join(r["unknown"])))
            else:
                bad.append("label %d (misspelled %s)" % (i, "/".join(r["unknown"])))
    rep["unusual"] = [(i, t) for i, r in enumerate(rep["labels"]) for t in (r.get("unknown") or [])
                      if not _ident_like(t) and not (i < len(fig.labels) and fig.labels[i].get("outline"))]
    # a label traced as outlines must show the original's ink (its box is left out of the shape comparison)
    # (a group of a few characters, traced stroke by stroke, keeps less of the anti-aliased darkness of the bitmap)
    bad += ["outline %d (shows %d%% of its ink)" % (i, round(100.0 * r)) for i, r, a in (rep.get("outline_cov") or []) if a >= 20 and r < (0.55 if a >= 60 else 0.40)]
    rep["outlined"] = [i for i, L in enumerate(fig.labels) if L.get("outline")]
    rep["bad"] = bad
    rep["relaxed"] = relaxed
    return not bad


def report(fig, nodes, rep):
    print("== %s  %dx%d  unit %.5fpt  font %s" % (fig.name, fig.W, fig.H, fig.unit, getattr(fig, "font", "?")))
    kinds = {}
    for p in fig.prims:
        k = p.get("t") or p.get("kind")
        kinds[k] = kinds.get(k, 0) + 1
    print("   primitives:", kinds, " labels:", len(fig.labels))
    print("   shape: ink %d px, IoU strict %.3f  tol1 %.4f  tol2 %.4f" % (rep["ink"]["px"], rep["ink"]["strict"], rep["ink"]["iou"], rep["ink"]["iou2"]))
    print("   colour: error >%d at %.3f %% of the ink, largest error region %d px" % (COLOUR_ERR, 100.0 * rep["colour"]["frac"], rep["colour"]["blob"]))
    if rep["colour"].get("at"):
        print("   largest colour error: box x %d y %d w %d h %d; source rgb %s, render rgb %s"
              % (tuple(rep["colour"]["at"]) + (rep["colour"]["src"], rep["colour"]["ren"])))
    for c in rep["colours"]:
        if c["px"] > 200:
            print("   colour %d #%s  %7d px (render %d)  layer IoU %.3f / %.3f (tol1/tol2)   thick part %d px IoU %.4f%s" % (
                c["col"], hexs(fig.cen[c["col"]]), c["px"], c["px_r"], c["iou"], c["iou2"], c["thick_px"], c["thick_iou"],
                "" if not (c["thick_px"] > 200 and c["thick_iou"] < FILL_IOU) else "  <-- CHECK"))
    worst = []
    for i, (n, r) in enumerate(zip(nodes, rep["labels"])):
        L = fig.labels[i] if i < len(fig.labels) else {}
        acc, how = label_support(r, L)
        flag = "" if acc else "  <-- CHECK"
        note = "" if (acc and how == "pixel") else "  [%s; reread %r]" % (how, L.get("reread", ""))
        worst.append((r["iou"], "%r iou %.2f h %.2f w %.2f ink %.2f d(%.1f,%.1f) size %.1f%s%s%s" % (
            r["text"], r["iou"], r["h_ratio"], r["w_ratio"], r["ink_ratio"], r["dx"], r["dy"], n["size"],
            " bold" if n["bold"] else "", flag, note)))
    for _, s in sorted(worst)[:14]:
        print("   label", s)
    for w in fig.warn:
        if not w.startswith("small leftover"):
            print("   WARN", w)
    ok = verdict(fig, rep)
    print("   RESULT:", "OK" if ok else "REVIEW (%s)" % ", ".join(rep["bad"]))
    if rep.get("source_typos"):
        print("   spellings of the original kept (not in the vocabulary, but read again and matched glyph by glyph): %s"
              % ", ".join("%d:%r" % (i, t) for i, t in rep["source_typos"]))
    if rep.get("unusual"):
        print("   unusual words (not in the document vocabulary; check by eye): %s" % ", ".join(
            "%d:%r" % (i, t) for i, t in rep["unusual"] if i not in [k for k, _ in rep.get("source_typos", [])]))
    return ok


# the source PDF is kept in the repository root (three levels up from this file)
SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                   "UB-Base-Specification-2.1.0-zh-marked.pdf")
WORK = "/tmp/svgpilot/fkwork"
_srcdoc = None


def unit_for(png, repo=None):
    """TeX pt per source pixel of a raster figure = (placement width in the source PDF, bp) / pixel width * 72.27/72.
    Falls back to the width written in the chapter file when the source placement is ambiguous."""
    repo = repo or F.REPO
    global _srcdoc
    m = re.search(r"p(\d+)_f(\d+)\.png$", png)
    W = pymupdf.Pixmap(png).width
    if m:
        if _srcdoc is None:
            _srcdoc = pymupdf.open(SRC)
        page = _srcdoc[int(m.group(1)) - 1]
        c = [i for i in page.get_image_info() if abs(i["width"] - W) <= 1 and abs(i["height"] - pymupdf.Pixmap(png).height) <= 1]
        c.sort(key=lambda i: (round(i["bbox"][1]), i["bbox"][0]))
        k = int(m.group(2))
        if len(c) == 1 or k < len(c):
            bb = c[0 if len(c) == 1 else k]["bbox"]
            wb = bb[2] - bb[0]
            if (wb < bb[3] - bb[1]) != (W < pymupdf.Pixmap(png).height):      # rotated placement
                wb = bb[3] - bb[1]
            return wb / W * 72.27 / 72.0
    ch = os.path.basename(os.path.dirname(png))
    tex = open(os.path.join(repo, "chapters", ch + ".tex"), errors="replace").read()
    mm = re.search(r"\\includegraphics\[width=([0-9.]+)(pt|\\textwidth)\]\{figures/%s/%s\}" % (ch, os.path.basename(png)), tex)
    if not mm or mm.group(2) != "pt":
        raise RuntimeError("cannot determine the placement of %s" % png)
    return float(mm.group(1)) / W


def process(path, unit=None, verbose=True):
    """one figure end to end: decompose -> calibrate -> emit -> compile -> render -> compare."""
    name = os.path.splitext(os.path.basename(path))[0]
    fig = F.Fig(path, unit_pt=unit if unit is not None else unit_for(path))
    fig.decompose()
    nodes, rep = build_fig(fig, os.path.join(WORK, name), verbose=False)
    ok = verdict(fig, rep)
    if verbose:
        report(fig, nodes, rep)
    return fig, nodes, rep, ok


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "-q"]
    quiet = "-q" in sys.argv
    for path in args:
        t0 = time.time()
        try:
            fig, nodes, rep, ok = process(path, verbose=not quiet)
            if quiet:
                kinds = {}
                for p in fig.prims:
                    k = p.get("t") or p.get("kind")
                    kinds[k] = kinds.get(k, 0) + 1
                ci = min([c["thick_iou"] for c in rep["colours"] if c["thick_px"] > 200] or [1.0])
                li = [r["iou"] for r in rep["labels"]]
                print("%-28s %5dx%-5d u=%.4f %s ncol=%d fillIoU=%.3f inkIoU=%.3f labels=%d minIoU=%.2f%s RESULT=%s  %.0fs" % (
                    "/".join(os.path.normpath(path).split(os.sep)[-2:]), fig.W, fig.H, fig.unit, kinds, len(fig.cen), ci, rep["ink"]["iou"],
                    len(li), min(li) if li else 1.0, "" if ok else " (%d check)" % len(rep["bad"]),
                    "OK" if ok else "REVIEW", time.time() - t0), flush=True)
        except Exception as e:
            import traceback
            traceback.print_exc()
            print("%-28s FAILED: %s" % (os.path.basename(path), e), flush=True)
