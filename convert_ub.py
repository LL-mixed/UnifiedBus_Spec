#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Convert UB-Base-Specification-2.1.0-zh-marked.pdf into a chapter-split TeX project.

Usage: python3 convert_ub.py [ch01 ch02 ... appA ... front]
"""
import pymupdf, re, os, sys, json, collections, subprocess

# the source PDF is kept in the repository root, next to this script
OUT = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(OUT, "UB-Base-Specification-2.1.0-zh-marked.pdf")
FIGDIR = os.path.join(OUT, "figures")

PUA = {0xF028: "(", 0xF029: ")", 0xF02B: "+", 0xF03D: "=", 0xF061: "\u03b1"}
BUL0, BUL1 = "\uf06c", "\uf0a7"

CH = [
    ("ch01", "1简介", 13), ("ch02", "2架构", 18), ("ch03", "3物理层", 22),
    ("ch04", "4数据链路层", 99), ("ch05", "5网络层", 155), ("ch06", "6传输层", 177),
    ("ch07", "7事务层", 227), ("ch08", "8功能层", 280), ("ch09", "9内存管理", 299),
    ("ch10", "10资源管理", 330), ("ch11", "11安全", 387),
    ("appA", "附录A缩略语", 406), ("appB", "附录B包格式", 414),
    ("appC", "附录CGUID和Class Code编码", 421), ("appD", "附录D配置空间寄存器", 424),
    ("appE", "附录E以太互通", 555), ("appF", "附录F基于UB链路的网络管理", 556),
    ("appG", "附录G设备热插拔", 563), ("appH", "附录HURPC消息格式", 567),
    ("appI", "附录I应用示例", 573),
]
LAST_PAGE = 584  # 图目录 starts here
IS_APP = {k: 1 for k in ("appA", "appB", "appC", "appD", "appE", "appF",
                         "appG", "appH", "appI")}
LONGTABLE_ROWS = 25

CJK = re.compile(r"[\u2e80-\u9fff\u3000-\u303f\uff00-\uffef\u2018\u2019\u201c\u201d"
                 r"\u2026\u00b7\u2013\u2014\u2022\u25aa]")

def is_cjk(ch):
    return bool(CJK.match(ch))

_RUN_RE = re.compile(
    r"[A-Za-z0-9]+(?:(?:\\_|[.\/*\-,()+\[\]=<>])[A-Za-z0-9]+)*")

def _allowbreak_long(s):
    # s is already TeX-escaped. Long identifier-like runs (visible length
    # >= 7) are otherwise unbreakable and overfull the line; give TeX
    # break points: after ".", "/", "-", "*", "+", "," and before "\_"
    # (macro brace-terminated because backslash+letters is one control
    # sequence). Zero penalty: only adds break options, never forces.
    def fix(m):
        g = m.group(0)
        if len(g) - g.count("\\_") < 7:
            return g
        g = g.replace("\\_", "\\allowbreak{}\\_")
        for sep in (".", "/", "-", "*", "+", ",", "(", ")", "[", "]", "=",
                    "<", ">"):
            g = g.replace(sep, sep + "\\allowbreak{}")
        return g
    return _RUN_RE.sub(fix, s)

_SCRIPT_RE = re.compile(r"(\^\{[^{}]*\}|_\{[^{}]*\})")

def _esc_basic(t):
    t = t.replace("\\", r"\textbackslash{}")
    for a, b in [("&", r"\&"), ("%", r"\%"), ("$", r"\$"), ("#", r"\#"),
                 ("_", r"\_"), ("{", r"\{"), ("}", r"\}"),
                 ("~", r"\textasciitilde{}"), ("^", r"\textasciicircum{}")]:
        t = t.replace(a, b)
    # Unicode math glyphs / bullets that lmroman lacks -> LaTeX equivalents
    # (822 invisible U+25CF bullets in table cells, formula dots, greek)
    for a, b in [("\u25cf", r"\textbullet{}"), ("\u2022", r"\textbullet{}"),
                 ("\u25aa", r"\textbullet{}"),
                 ("\u2219", r"\ensuremath{\cdot}"), ("\u00b7", r"\ensuremath{\cdot}"),
                 ("\u22ef", r"\ensuremath{\cdots}"), ("\u2026", r"\ldots{}"),
                 ("\u2264", r"\ensuremath{\leq}"), ("\u2265", r"\ensuremath{\geq}"),
                 ("\u2260", r"\ensuremath{\neq}"),
                 ("\u03b1", r"\ensuremath{\alpha}"), ("\u03b2", r"\ensuremath{\beta}"),
                 ("\u03b3", r"\ensuremath{\gamma}"), ("\u03b4", r"\ensuremath{\delta}"),
                 ("\u03bc", r"\ensuremath{\mu}"), ("\u03bb", r"\ensuremath{\lambda}"),
                 ("\u03c0", r"\ensuremath{\pi}"), ("\u03c3", r"\ensuremath{\sigma}"),
                 ("\u2192", r"\ensuremath{\rightarrow}"), ("\u2190", r"\ensuremath{\leftarrow}")]:
        t = t.replace(a, b)
    return t

_RAW_RE = re.compile("\x01(.*?)\x01")

def esc(t):
    # \x01...\x01 wraps TeX that is built elsewhere (inline math): keep it
    # verbatim instead of escaping it
    parts = _RAW_RE.split(t)
    if len(parts) > 1:
        return "".join(p if k % 2 else esc(p) for k, p in enumerate(parts))
    # ^{...}/_{...} groups are produced by script_flat(): keep them as real
    # superscripts/subscripts instead of escaping ^ and _
    parts = _SCRIPT_RE.split(t)
    if len(parts) > 1:
        out = []
        for p in parts:
            if len(p) > 3 and p[0] in "^_" and p[1] == "{" and p[-1] == "}":
                out.append("\\ensuremath{%s}" % p)
            else:
                out.append(_esc_basic(p))
        return _allowbreak_long("".join(out))
    return _allowbreak_long(_esc_basic(t))

_SCRIPT_RATIO = 0.82

def _is_dash_span(t):
    # lone dash spans are bullet markers, not subscripts
    t = t.strip()
    return bool(t) and all(c in "\u2212\u2013\u2014-" for c in t)

def _base_size(L):
    # modal font size weighted by visible text length (max() would let a
    # single oversized glyph turn whole prose runs into "superscripts")
    import collections
    w = collections.defaultdict(float)
    for s in L.get("spans") or []:
        if s["text"].strip():
            w[round(s["size"], 1)] += len(s["text"].strip())
    if not w:
        return 0.0
    return max(w.items(), key=lambda kv: (kv[1], kv[0]))[0]

def _has_scripts(L):
    spans = L.get("spans") or []
    if len(spans) < 2:
        return False
    base = _base_size(L)
    return base > 0 and any(s["size"] < _SCRIPT_RATIO * base for s in spans)

def script_flat(L):
    # rebuild superscripts/subscripts that plain text flattening loses:
    # spans set markedly smaller than the line's base size and shifted off
    # its baseline become ^{..} / _{..} (esc keeps them as real scripts)
    spans = L.get("spans") or []
    if len(spans) < 2:
        return pua_map(L["text"])
    base = _base_size(L)
    if base <= 0:
        return pua_map(L["text"])
    bases = [s for s in spans if s["size"] >= _SCRIPT_RATIO * base]
    if not bases or len(bases) == len(spans):
        return pua_map(L["text"])
    b_y0 = min(_sb(s)[1] for s in bases)
    b_y1 = max(_sb(s)[3] for s in bases)
    parts = []
    for s in sorted(spans, key=lambda s: (_sb(s)[0], _sb(s)[1])):
        txt = pua_map(s["text"])
        small = s["size"] < _SCRIPT_RATIO * base and not _is_dash_span(txt)
        if small and _sb(s)[3] < b_y1 - 1.2:
            parts.append("^{%s}" % txt.strip())
        elif small and _sb(s)[1] > b_y0 + 1.2:
            parts.append("_{%s}" % txt.strip())
        else:
            parts.append(txt)
    return "".join(parts)

def pua_map(t):
    return "".join(PUA.get(ord(c), c) for c in t)

def map_bullet(c):
    if c == BUL0:
        return "\u2022"
    if c == BUL1:
        return "\u25aa"
    return c

def join_para(a, b):
    if not a:
        return b
    if not b:
        return a
    if is_cjk(a[-1]) or is_cjk(b[0]):
        return a + b
    return a + " " + b

def join_parts(texs, plains):
    if not texs:
        return ""
    s = texs[0]
    for i in range(1, len(texs)):
        if is_cjk(plains[i - 1][-1]) or is_cjk(plains[i][0]):
            s += texs[i]
        else:
            s += " " + texs[i]
    return s

COLOR_DEFS = {}
def color_macro(c):
    if c == 0:
        return None
    if c not in COLOR_DEFS:
        r, g, b = (c >> 16) & 255, (c >> 8) & 255, c & 255
        COLOR_DEFS[c] = ("ubc%d" % len(COLOR_DEFS), r, g, b)
    return "\\textcolor{%s}{" % COLOR_DEFS[c][0]

def color_name(c):
    color_macro(c)
    return COLOR_DEFS[c][0]

def color_preamble():
    return "\n".join("\\definecolor{%s}{rgb}{%.3f,%.3f,%.3f}" % (n, r / 255.0, g / 255.0, b / 255.0)
                     for n, r, g, b in [tuple(v) for v in COLOR_DEFS.values()])

def tex_runs(runs):
    out = []
    for t, col, bold in runs:
        t = map_bullet(t)
        if not t:
            continue
        s = esc(t)
        if bold:
            s = "\\textbf{%s}" % s
        cm = color_macro(col)
        if cm:
            s = cm + s + "}"
        out.append(s)
    return "".join(out)

# --------------------------------------------------------------- extraction
def _join_spans(spans):
    t = ""
    prev = None
    for s in spans:
        if not s["text"]:
            continue
        if prev is not None:
            g = s["x0"] - prev["x1"]
            pb = prev["text"][-1] if prev["text"] else ""
            if (g > 0.5 and pb and pb != " "
                    and (not is_cjk(pb) or not is_cjk(s["text"][0]))):
                t += " "
        t += s["text"]
        prev = s
    return t.strip()

def _finish_line(L):
    L["spans"].sort(key=lambda s: (s["x0"], s["y0"]))
    L["text"] = _join_spans(L["spans"])
    L["bold"] = any(s["bold"] for s in L["spans"])
    L["size"] = max(s["size"] for s in L["spans"])
    return L

def _eff_size(s):
    # PyMuPDF reports Symbol spans 1.27x their font size (font metrics)
    return s["size"] * (0.785 if _font_base(s["font"]) == "SymbolMT" else 1.0)

def _math_font_span(s):
    return _font_base(s["font"]).startswith(MATH_FONTS)

def page_visual_lines(page):
    d = page.get_text("dict")
    units = []
    has_math = False
    real_math = page_has_math(page)
    for b in d["blocks"]:
        if b["type"] != 0:
            continue
        for ln in b["lines"]:
            spans = []
            for s in ln["spans"]:
                sp = dict(text=pua_map(s["text"]), color=s["color"],
                          size=s["size"], bold=bool(s["flags"] & 16),
                          font=s["font"], x0=s["bbox"][0], y0=s["bbox"][1],
                          x1=s["bbox"][2], y1=s["bbox"][3],
                          oy=s["origin"][1])
                spans.append(sp)
            if real_math and any(_math_span(s) for s in spans):
                # the embedded math subsets report glyph boxes up to 4x
                # the font size (40pt tall for a 10pt letter): box their
                # glyphs from the baseline instead
                has_math = True
                for sp in spans:
                    if _math_font_span(sp):
                        sp["math"] = _math_span(sp)
                        sp["y0"] = sp["oy"] - sp["size"]
                        sp["y1"] = sp["oy"] + 0.3 * sp["size"]
            if spans:
                units.append(spans)

    def box(spans):
        return dict(x0=min(s["x0"] for s in spans),
                    y0=min(s["y0"] for s in spans),
                    x1=max(s["x1"] for s in spans),
                    y1=max(s["y1"] for s in spans),
                    spans=spans)

    if has_math:
        gl = page_math_glyphs(page)
        lines = []
        for L in math_page_rows(units):
            _mathify(_finish_line(L), gl)
            lines.append(L)
        return lines
    raw = [box(spans) for spans in units]
    raw.sort(key=lambda L: (L["y0"], L["x0"]))
    vis = []
    band_y0 = None
    for L in raw:
        if (band_y0 is not None and L["y0"] - band_y0 <= 6.5
                and L["x0"] <= vis[-1]["x1"] + 40):
            cur = vis[-1]
            cur["spans"].extend(L["spans"])
            cur["x0"] = min(cur["x0"], L["x0"])
            cur["x1"] = max(cur["x1"], L["x1"])
            cur["y1"] = max(cur["y1"], L["y1"])
        else:
            vis.append(L)
            band_y0 = L["y0"]
    return [_finish_line(L) for L in vis]

def page_chars(page):
    chars = []
    rd = page.get_text("rawdict")
    for b in rd["blocks"]:
        if b["type"] != 0:
            continue
        for ln in b["lines"]:
            for s in ln["spans"]:
                col = s["color"]
                bold = bool(s["flags"] & 16)
                for c in s["chars"]:
                    x = (c["bbox"][0] + c["bbox"][2]) / 2
                    y = (c["bbox"][1] + c["bbox"][3]) / 2
                    h = c["bbox"][3] - c["bbox"][1]
                    chars.append((x, y, map_bullet(pua_map(c["c"])), col, bold,
                                  ln["bbox"][1], h))
    return chars

def cellrect(r):
    if r is None or isinstance(r, float):
        return None
    if isinstance(r, pymupdf.Rect):
        return r
    try:
        vals = [float(v) for v in r]
    except Exception:
        return None
    if len(vals) != 4 or any(v != v for v in vals):
        return None
    rr = pymupdf.Rect(vals)
    return rr if not rr.is_empty else None

def cell_lines(chars, rect):
    cx0, cy0, cx1, cy1 = rect
    sel = [(x, y, c, col, bold, h) for (x, y, c, col, bold, ly, h) in chars
           if cx0 - 1.5 <= x <= cx1 + 1.5 and cy0 - 1.5 <= y <= cy1 + 1.5]
    # Cluster on per-char CENTER y (robust to pathological span bboxes, e.g.
    # CambriaMath vertical-ellipsis spans 58pt tall that drag a line's y0 down).
    # Tolerance is relative to the MEDIAN char height of the current line so a
    # single pathological char cannot inflate it and swallow the next line.
    sel.sort(key=lambda t: (t[1], t[0]))
    lines, cur, basey, hs = [], [], None, []
    for x, y, c, col, bold, h in sel:
        med = sorted(hs)[len(hs) // 2] if hs else 11.0
        if basey is None or y - basey > max(2.5, 0.35 * med):
            if cur:
                lines.append(cur)
            cur = [(x, c, col, bold)]
            basey, hs = y, [h]
        else:
            cur.append((x, c, col, bold))
            hs.append(h)
    if cur:
        lines.append(cur)
    for i, ln in enumerate(lines):
        lines[i] = [(c, col, bold) for _, c, col, bold in
                    sorted(ln, key=lambda t: t[0])]
    out = []
    for ln in lines:
        runs, lastc, lastcol, lastb = [], "", 0, False
        for c, col, bold in ln:
            if lastc and (col != lastcol or bold != lastb):
                runs.append((lastc, lastcol, lastb))
                lastc = ""
            lastc += c
            lastcol = col
            lastb = bold
        if lastc:
            runs.append((lastc, lastcol, lastb))
        if any(t.strip() for t, _, _ in runs):
            out.append(runs)
    return out

# ------------------------------------------------------------ classification
RE_CH     = re.compile(r"^(\d+)\s*(\S.*)$")
RE_NUM    = re.compile(r"^(\d+(?:\.\d+)+)[\s\u00a0]*(\S.*)$")
RE_APPCH  = re.compile(r"^附录\s*([A-Z])\s*(\S.*)$")
RE_APPSEC = re.compile(r"^([A-Z])(?:\.\d+)+\s*(\S.*)$")
RE_FIGCAP = re.compile(r"^图\s*([A-Za-z]?[\d\-\.]+)\s*(.*)$")
RE_TABCAP = re.compile(r"^表\s*([A-Za-z]?[\d\-\.]+)\s*(.*)$")
RE_ENUMM  = re.compile(r"^(\d{1,2})[\.、](?!\d)\s*(.*)$")
RE_LABELS = re.compile(r"^\d{1,2}(\s+\d{1,2})+$")
HEADCMD = {1: "\\chapter", 2: "\\section", 3: "\\subsection",
           4: "\\subsubsection", 5: "\\paragraph"}

def classify_heading(L, is_app):
    t = L["text"]
    if not ((L["bold"] or L["size"] >= 19) and L["size"] >= 11.0 and L["x0"] < 62):
        return None
    m = RE_CH.match(t)
    if m and L["size"] >= 19:
        return ("heading", 1, m.group(2))
    m = RE_APPCH.match(t)
    if m and L["size"] >= 19:
        return ("heading", 1, m.group(2))
    m = RE_NUM.match(t)
    if m:
        depth = m.group(1).count(".") + 1
        return ("heading", min(depth, 5), m.group(2))
    if is_app:
        m = RE_APPSEC.match(t)
        if m:
            depth = len(re.findall(r"\.\d+", t))
            return ("heading", min(depth + 1, 5), m.group(2))
    return None

def has_wingdings(L):
    return any("Wingdings" in s["font"] for s in L["spans"])

def is_mathy(L):
    for s in L["spans"]:
        if any(mf in s["font"] for mf in ("CambriaMath", "SymbolMT", "Garamond")):
            return True
        if "Wingdings" not in s["font"] and any(0xE000 <= ord(c) <= 0xF8FF for c in s["text"]):
            return True
    return False

def _math_glyphs(t):
    return sum(1 for c in t if 0xE000 <= ord(c) <= 0xF8FF)

_LONG_TOKEN = re.compile(r"[A-Za-z0-9_\.\[\]{}<>=,()\-]{25,}")

def is_prose(L):
    """Body prose line: some Chinese text whose text layer is clean.

    Typeset formulas carry PUA glyphs / U+FFFD in the text layer even
    after pua_map, so the bad-glyph guard keeps them out (they stay
    figures).  Inline math written with plain characters (r_255*x^254,
    S_j=r(alpha^j), ==, ->, <=) is kept: _allowbreak_long inserts
    breakpoints and _math_glyphs maps the few Unicode math glyphs.
    """
    t = pua_map(L["text"])
    if not t.strip():
        return False
    cjk = sum(1 for c in t if is_cjk(c))
    if cjk == 0:
        return False
    bad = _math_glyphs(t) + 20 * t.count("\ufffd")
    if bad > 2 or bad > 0.06 * len(t):
        return False
    if cjk < 3 and is_mathy(L):
        return False
    return True

def _in_drawing_box(L, draws):
    for (y0, y1, x0, x1, a) in draws:
        if a < 400:
            continue
        if y0 - 3 <= L["y0"] and L["y1"] <= y1 + 3 \
                and x0 - 3 <= L["x0"] and L["x1"] <= x1 + 3:
            return True
    return False

_CODE_KW = re.compile(r"^(if|else|for|while|switch|case|return|break|continue)\b")

def _code_line(L, prev=None):
    """Line of a pseudocode block: short, indented, braces/semicolons/keyword.

    Also accepts plain assignments like ``Lane<0,i> = CA<(N-1)-i/2>`` and
    keyword lines with a leading dash bullet (``- if LaneNum=1:``); line
    pitch up to 21pt covers the 20pt-lead pseudocode blocks.
    """
    if L.get("mdisp") or L.get("mcont"):
        return False                # typeset formula, never a code line
    t = L["text"].strip()
    if not t or len(t) > 60:
        return False
    if not (74 <= L["x0"] <= 215):
        return False
    t2 = re.sub(r"^[\u2212\-\u00b7*\u2022\u25cf]\s+", "", t)
    if not re.search(r"[{};]", t2) and not _CODE_KW.match(t2) \
            and not re.match(r"[A-Za-z][A-Za-z0-9_]*(<[^<>]{0,40}>)?\s*=[^=]", t2):
        return False
    if prev is not None:
        dy = L["y0"] - prev["y0"]
        if not (10 <= dy <= 21):
            return False
    return True

def _script_spans(L):
    # transform spans into text where superscript/subscript spans are
    # marked ^{..} / _{..} (esc renders them as real scripts); None when
    # the line has no marked-small spans
    spans = L.get("spans") or []
    if len(spans) < 2 or not _has_scripts(L):
        return None
    base = _base_size(L)
    bases = [s for s in spans if s["size"] >= _SCRIPT_RATIO * base]
    b_y0 = min(_sb(s)[1] for s in bases)
    b_y1 = max(_sb(s)[3] for s in bases)
    out = []
    for s in spans:
        t = s["text"]
        small = s["size"] < _SCRIPT_RATIO * base and not _is_dash_span(t)
        if small and _sb(s)[3] < b_y1 - 1.2:
            t = "^{%s}" % t.strip()
        elif small and _sb(s)[1] > b_y0 + 1.2:
            t = "_{%s}" % t.strip()
        out.append(dict(s, text=t))
    return out                 # aligned with L["spans"] (index-wise)

def _drop_gap_spans(out):
    # drop whitespace-only spans directly followed by a script span
    # ("x 8" -> "x^{8}" instead of "x ^{8}")
    return [s for k, s in enumerate(out)
            if s["text"].strip()
            or k + 1 >= len(out)
            or out[k + 1]["text"][:2] not in ("^{", "_{")]

def _runs_from(spans, runs, prev, plain=None):
    # append text spans to `runs` ((text, color, bold) with the same merge
    # rules as before); returns the last span used (gap reference)
    for s in spans:
        if not s["text"]:
            continue
        gap = ""
        if prev is not None:
            g = s["x0"] - prev["x1"]
            pb = prev["text"][-1] if prev["text"] else ""
            if (g > 0.5 and pb and pb != " "
                    and s["text"][:2] not in ("^{", "_{")
                    and (not is_cjk(pb) or not is_cjk(s["text"][0]))):
                gap = " "
        if plain is not None:
            plain.append(gap + s["text"])
        if runs and runs[-1][1] == s["color"] and runs[-1][2] == s["bold"]:
            runs[-1] = (runs[-1][0] + gap + s["text"], s["color"], s["bold"])
        else:
            runs.append((s["text"], s["color"], s["bold"]))
        prev = s
    return prev

def line_runs(L):
    if L.get("mruns") is not None:
        return L["mruns"]          # line with typeset math: mixed text/math
    sp2 = _script_spans(L)
    runs = []
    _runs_from(_drop_gap_spans(sp2) if sp2 is not None else L["spans"],
               runs, None)
    return runs

def render_line(L):
    return tex_runs(line_runs(L))

def render_paras(lines):
    if not lines:
        return ""
    texs = [render_line(L) for L in lines]
    plains = [L["text"] for L in lines]
    return join_parts(texs, plains)

# --------------------------------------------------------------- page model
class Elem:
    def __init__(self, y, x, kind, **kw):
        self.y, self.x, self.kind = y, x, kind
        self.y1 = kw.pop("y1", y + 12)
        self.__dict__.update(kw)

def get_tables(page):
    try:
        return page.find_tables().tables
    except Exception:
        return []

def get_imgs(page, tabrects):
    imgs, seen = [], set()
    for im in page.get_images(full=True):
        xref = im[0]
        try:
            rects = page.get_image_rects(xref)
        except Exception:
            continue
        for r in rects:
            r = pymupdf.Rect(r)
            if (xref, round(r.x0), round(r.y0)) in seen:
                continue
            seen.add((xref, round(r.x0), round(r.y0)))
            if r.width < 30 or r.height < 20:
                continue
            if r.y0 < 52 or r.y0 > 788:
                continue
            if any(tr.contains(pymupdf.Point((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2)) for tr in tabrects):
                continue
            imgs.append(dict(xref=xref, r=r))
    return imgs

def get_draws(page):
    ds = []
    for dr in page.get_drawings():
        r = dr["rect"]
        a = r.get_area()
        if 200 < a < 100000 and r.y0 >= 53:
            ds.append((r.y0, r.y1, r.x0, r.x1, a))
    return ds

_TABHDR_RE = re.compile(r"^位宽\s*（.*）\s*描述$")

def _is_tabhdr_text(t):
    """Cell text of a vector-drawn table header row (域段名称 | 位宽 | 描述).
    Cross-page tables whose body is on the next page are not detected by
    find_tables; their header row would be cropped as an image strip and
    duplicated as a text line, so both are dropped (the real table always
    repeats its own header)."""
    t = t.strip()
    if t == "域段名称" or _TABHDR_RE.match(t):
        return True
    return t.startswith("域段名称") and "位宽" in t and "描述" in t and len(t) < 30

_RULES = {}

def stroke_rules(page):
    """(H, V): the page's horizontal and vertical rule segments as
    (pos, lo, hi).  Unlike the area-filtered `get_draws` list this includes
    zero-area strokes, i.e. the 0.5pt grid lines of bit-field diagrams."""
    k = (id(page.parent), page.number)
    if k not in _RULES:
        H, V = [], []
        for dr in page.get_drawings():
            for it in dr["items"]:
                if it[0] == "l":
                    a, b = it[1], it[2]
                    if abs(a.y - b.y) < 1.5 and abs(a.x - b.x) > 15:
                        H.append(((a.y + b.y) / 2, min(a.x, b.x), max(a.x, b.x)))
                    elif abs(a.x - b.x) < 1.5 and abs(a.y - b.y) > 15:
                        V.append(((a.x + b.x) / 2, min(a.y, b.y), max(a.y, b.y)))
                elif it[0] == "re":
                    r = it[1]
                    if r.height < 2.5 and r.width > 15:
                        H.append(((r.y0 + r.y1) / 2, r.x0, r.x1))
                    elif r.width < 2.5 and r.height > 15:
                        V.append(((r.x0 + r.x1) / 2, r.y0, r.y1))
        _RULES[k] = (H, V)
    return _RULES[k]

def framed_cell(L, rules, pad=3.0):
    """The ruled cell enclosing line L - a rule above, below, left and
    right of it, each spanning the line's box - or None."""
    H, V = rules
    x0, y0, x1, y1 = L["x0"], L["y0"], L["x1"], L["y1"]
    top = [h for (h, a, b) in H if h <= y0 + 1 and a <= x0 + pad and b >= x1 - pad]
    bot = [h for (h, a, b) in H if h >= y1 - 1 and a <= x0 + pad and b >= x1 - pad]
    lef = [v for (v, a, b) in V if v <= x0 + 1 and a <= y0 + pad and b >= y1 - pad]
    rig = [v for (v, a, b) in V if v >= x1 - 1 and a <= y0 + pad and b >= y1 - pad]
    if not (top and bot and lef and rig):
        return None
    return pymupdf.Rect(max(lef), max(top), min(rig), min(bot))

def _is_labelrow(L, lines, draws):
    if not (96 <= L["x0"] <= 104 or 135 <= L["x0"] <= 146):
        return False
    n = 0
    for M in lines:
        if M is L:
            continue
        if abs(M["y0"] - L["y0"]) <= 2 and M["x0"] >= L["x1"] - 1:
            n += 1
            if n >= 2:
                return True
    for d in draws:
        if d[1] >= L["y1"] - 1 and d[0] <= L["y0"] + 1 and d[3] - d[2] > 200:
            return True
    return False

def _sb(s):
    # span rect: page_visual_lines spans carry x0/y0/x1/y1
    if "bbox" in s:
        return s["bbox"]
    return [s["x0"], s["y0"], s["x1"], s["y1"]]

def _ink_clean(page, L, pad=4):
    # true when the pixels under this line are its own glyphs: any other
    # ink (box lines, shading) means the line sits inside a figure
    import numpy as np
    rect = pymupdf.Rect(L["x0"] - pad, L["y0"] - pad,
                        L["x1"] + pad, L["y1"] + pad)
    pix = page.get_pixmap(matrix=pymupdf.Matrix(2, 2), clip=rect)
    if pix.alpha or pix.colorspace is None \
            or pix.colorspace.name not in ("DeviceRGB", "rgb"):
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(
        pix.height, pix.width, pix.n)[..., :3]
    ink = arr.mean(axis=2) < 240
    for s in L.get("spans") or []:
        b = _sb(s)
        x0 = max(0, int((b[0] - rect.x0) * 2) - 2)
        x1 = min(pix.width, int((b[2] - rect.x0) * 2) + 2)
        y0 = max(0, int((b[1] - rect.y0) * 2) - 2)
        y1 = min(pix.height, int((b[3] - rect.y0) * 2) + 2)
        ink[y0:y1, x0:x1] = False
    return ink.sum() <= 0.005 * ink.size

# ---------------------------------------------------------- typeset formulas
# Formulas typeset with Word's equation editor (Cambria Math, with Symbol
# and Times italic for simple inline math) become real TeX math.  The
# embedded font subsets are Identity-H fonts without a cmap, so a math
# italic letter reaches the text layer as U+FFFD or a lone surrogate: it
# is identified by its glyph id instead.  Roles follow the baselines:
# glyphs on the formula's baseline are its atoms, smaller glyphs above or
# below are scripts of the atom to their left, and scripts far from the
# baseline over a product/sum sign are its limits.
MATH_FONTS = ("CambriaMath", "SymbolMT", "TimesNewRomanPS-ItalicMT")
MATH_ROMAN = "TimesNewRomanPSMT"     # upright Times touching a formula
_CAM_GID = {9: "F", 10: "G", 481: ",", 484: ".", 1710: "\u22ef",
            2009: "\u03b1", 3397: "+", 3398: "\u2212", 3404: "=",
            3533: "\u2211", 3537: "\u220f", 4666: "(", 4667: ")"}
# Cambria Math files its mathematical italic letters in alphabet order,
# A-Z at 1827-1852 and a-z at 1853-1878 (K/N/T and g/i/m/o/p/x verified
# against their use in the formulas and against the rendered glyphs)
for _k in range(26):
    _CAM_GID[1827 + _k] = chr(65 + _k)
    _CAM_GID[1853 + _k] = chr(97 + _k)
_CAM_GID.update({882 + k: str(k) for k in range(10)})
_PAREN_FONT = "(paren)"               # pseudo-font of drawn brackets
_SYM_GID = {11: "(", 12: ")", 14: "+", 32: "=", 68: "\u03b1"}
_TEXCH = {                            # glyph -> (TeX, plain text)
    "\u2212": ("-", "\u2212"), "\u03b1": ("\\alpha", "\u03b1"),
    "\u220f": ("\\prod", "\u220f"), "\u2211": ("\\sum", "\u2211"),
    "\u22ef": ("\\cdots", "\u22ef")}
_WORDS = (("GF", "\\mathrm{GF}"), ("mod", "\\bmod"))
_SPACED = ("+", "-", "=", "\\cdot", "\\bmod", "\\prod", "\\sum",
           "\\ldots", "\\cdots")
_CJK_PUNCT = "。，；：、（）"
_CJK_CLOSE = "，。；：、！？）》」』】”’"   # never preceded by a space

def _font_base(name):
    return name.split("+", 1)[-1]

def _math_span(s):
    # span set in a formula font; a lone centered-dots glyph in running
    # text is ordinary punctuation
    if not _font_base(s["font"]).startswith(MATH_FONTS):
        return False
    t = s["text"].strip()
    return bool(t) and t != "\u22ef"

_MG_CACHE = {}

def page_has_math(page):
    """the page carries typeset formula glyphs (math-italic letters,
    operators, Symbol brackets) rather than only plain words set in Cambria
    Math or a lone centered-dots glyph"""
    for g in page_math_glyphs(page):
        f = g["font"]
        if (f.startswith("CambriaMath") and g["gid"] >= 1800) \
                or f == "SymbolMT" or f == "TimesNewRomanPS-ItalicMT":
            return True
    return False

def _glyph_char(base, gid, u):
    if base.startswith("CambriaMath") and gid in _CAM_GID:
        return _CAM_GID[gid]
    if base == "SymbolMT" and gid in _SYM_GID:
        return _SYM_GID[gid]
    if u is None or u < 32 or 0xD800 <= u <= 0xDFFF or u == 0xFFFD \
            or 0xE000 <= u <= 0xF8FF:
        return None
    return chr(u)

def page_math_glyphs(page):
    """glyphs of the formula fonts on a page, in drawing order"""
    key = (id(page.parent), page.number)
    if key not in _MG_CACHE:
        gl = []
        for s in page.get_texttrace():
            base = _font_base(s["font"])
            if not (base.startswith(MATH_FONTS) or base == MATH_ROMAN):
                continue
            for u, gid, org, bb in s["chars"]:
                gl.append(dict(font=base, size=s["size"], ox=org[0],
                               oy=org[1], bx0=bb[0], bx1=bb[2], gid=gid,
                               ch=_glyph_char(base, gid, u)))
        gl.extend(_paren_glyphs(page))
        _MG_CACHE[key] = gl
    return _MG_CACHE[key]

def _paren_glyphs(page):
    """brackets drawn as filled pen paths instead of glyphs (the revised
    pages of the source carry hand-drawn brackets around m(x), g(x), ...)"""
    out = []
    for d in page.get_drawings():
        r = d["rect"]
        if d["type"] != "f" or not (4.5 <= r.height <= 14.0
                                    and 2.5 <= r.width <= 4.5):
            continue
        pts = [q for it in d["items"] for q in it[1:]]
        if len(pts) < 20:
            continue
        band = [(q.x, (q.y - r.y0) / r.height) for q in pts]
        top = [x for x, f in band if f < 1 / 3]
        mid = [x for x, f in band if 1 / 3 <= f <= 2 / 3]
        bot = [x for x, f in band if f > 2 / 3]
        if not (top and mid and bot):
            continue
        mt, mm, mb = (sum(v) / len(v) for v in (top, mid, bot))
        if abs(mt - mb) > 0.6 or not 0.7 <= abs(mm - mt) <= 2.5:
            continue
        size = r.height / 0.933
        out.append(dict(font=_PAREN_FONT, size=size, ox=r.x0,
                        oy=r.y1 - 0.18 * size, bx0=r.x0, bx1=r.x1,
                        ch="(" if mm < mt else ")"))
    return out

def _parens_near(gl, x0, x1, oy):
    """drawn brackets lying in a formula's x-range on its baseline"""
    return [g for g in gl if g["font"] == _PAREN_FONT
            and x0 - 8 <= g["ox"] <= x1 + 8 and abs(g["oy"] - oy) <= 6]

def _line_glyphs(L, gl):
    """formula glyphs printed by the math/Times spans of line L"""
    spans = [s for s in L["spans"]
             if _math_font_span(s)
             or _font_base(s["font"]) == MATH_ROMAN]
    if not spans:
        return []
    x0 = min(s["x0"] for s in spans) - 1.5
    x1 = max(s["x1"] for s in spans) + 1.5
    out = [g for g in gl if x0 <= g["ox"] <= x1
           and any(_same_font_span(g, s) for s in spans)]
    if out:
        oys = collections.Counter(round(g["oy"], 1) for g in out
                                  if g["font"] != _PAREN_FONT)
        oy = max(oys.items(), key=lambda kv: (kv[1], kv[0]))[0]
        out.extend(_parens_near(gl, x0, x1, oy))
    return out

def _same_font_span(g, s):
    """glyph g is printed by span s (same font and baseline, inside it)"""
    return (_font_base(s["font"]) == g["font"]
            and abs(s["oy"] - g["oy"]) <= 2.0
            and s["x0"] - 1.5 <= g["ox"] <= s["x1"] + 1.5)

def _seq(gs):
    """TeX and plain text of glyphs sharing one role"""
    t = p = ""
    for g in sorted(gs, key=lambda g: g["ox"]):
        if g["ch"].strip():
            a, b = _TEXCH.get(g["ch"], (g["ch"], g["ch"]))
            t += a
            p += b
    return t, p

def _tok(t):
    m = re.match(r"\\[A-Za-z]+|.", t)
    return m.group(0) if m else t

def _touch(a, b):
    """letters of one word: no visible gap between them"""
    return b["g"][0]["bx0"] - a["g"][-1]["bx1"] < 1.5

def math_tex(glyphs):
    """(TeX, plain text) of a formula given its glyphs, or None when a
    glyph cannot be identified"""
    if not glyphs or any(g["ch"] is None for g in glyphs):
        return None
    gs = sorted((g for g in glyphs if g["ch"].strip()),
                key=lambda g: (g["ox"], g["oy"]))
    if not gs:
        return None
    mx = max(g["size"] for g in gs)
    n = collections.Counter(round(g["oy"], 1) for g in gs
                            if g["size"] >= 0.9 * mx)
    oy0 = max(n.items(), key=lambda kv: (kv[1], kv[0]))[0]
    near = [g["oy"] for g in gs if abs(g["oy"] - oy0) <= 1.5]
    base_oy = sum(near) / len(near)
    def is_script(g):
        # sub/superscripts of the math fonts sit only 2pt off the baseline,
        # while Symbol brackets hang 1.7pt below it; drawn brackets are
        # hand-placed and always belong to the baseline
        if g["font"] == _PAREN_FONT:
            return False
        d = abs(g["oy"] - base_oy)
        return d > 1.85 or (d > 1.2 and g["size"] < 0.85 * mx)
    base = [g for g in gs if not is_script(g)]
    scr = [g for g in gs if is_script(g)]
    if not base:
        return None
    atoms = []                         # a glyph, or a run of digits
    for g in base:
        if g["ch"].isdigit() and atoms and atoms[-1]["ch"].isdigit():
            atoms[-1]["g"].append(g)
            atoms[-1]["ch"] += g["ch"]
        else:
            atoms.append(dict(g=[g], ch=g["ch"]))
    lim = {}                           # limits over/under a big operator
    for a in atoms:
        op = a["g"][0]
        if op["ch"] in "\u220f\u2211":
            for s in scr:
                if abs(s["oy"] - base_oy) >= 0.6 * mx and \
                        op["bx0"] - 3 <= (s["bx0"] + s["bx1"]) / 2 <= op["bx1"] + 3:
                    lim.setdefault(id(a), []).append(s)
    used = {id(s) for v in lim.values() for s in v}
    asc = {}                           # scripts of the atom on their left
    for s in scr:
        if id(s) in used:
            continue
        idx = None
        for k, a in enumerate(atoms):
            if a["g"][0]["ox"] <= s["ox"] + 0.5:
                idx = k
            else:
                break
        asc.setdefault(idx, {}).setdefault(
            "sup" if s["oy"] < base_oy else "sub", []).append(s)
    items = []
    k = 0
    while k < len(atoms):
        a = atoms[k]
        hit = None
        for word, tex in _WORDS:       # upright "GF", the operator "mod"
            w = atoms[k:k + len(word)]
            if len(w) == len(word) and "".join(x["ch"] for x in w) == word \
                    and not any(asc.get(k + q) for q in range(len(word))) \
                    and all(_touch(w[q], w[q + 1]) for q in range(len(w) - 1)):
                hit = (w, tex, word)
        if hit:
            items.append(dict(atoms=hit[0], tex=hit[1], plain=hit[2],
                              i0=k, i1=k + len(hit[0])))
            k += len(hit[0])
            continue
        if a["ch"] in ".\u22ef":       # dots: one item
            j = k + 1
            while j < len(atoms) and atoms[j]["ch"] in ".\u22ef" \
                    and not asc.get(j):
                j += 1
            items.append(dict(atoms=atoms[k:j], tex=None, plain=None,
                              i0=k, i1=j))
            k = j
            continue
        items.append(dict(atoms=[a], tex=None, plain=None, i0=k, i1=k + 1))
        k += 1
    pairs = []
    for it in items:
        subs = [s for q in range(it["i0"], it["i1"])
                for s in asc.get(q, {}).get("sub", [])]
        sups = [s for q in range(it["i0"], it["i1"])
                for s in asc.get(q, {}).get("sup", [])]
        if it["tex"] is not None:
            t, p = it["tex"], it["plain"]
        else:
            chs = "".join(a["ch"] for a in it["atoms"])
            if set(chs) <= set(".\u22ef"):
                # one baseline dot is \cdot, runs of dots an ellipsis
                # (centred between operators, on the baseline in lists)
                if len(it["atoms"]) == 1 and chs == ".":
                    t, p = "\\cdot", "\u00b7"
                else:
                    prev_tok = _tok(pairs[-1][0]) if pairs else None
                    t = "\\cdots" if prev_tok in _SPACED else "\\ldots"
                    p = "\u22ef"
            else:
                t = p = ""
                for a in it["atoms"]:
                    x, y = _TEXCH.get(a["ch"], (a["ch"], a["ch"]))
                    t += x
                    p += y
        lm = lim.get(id(it["atoms"][0]))
        if lm:
            lo = [s for s in lm if s["oy"] > base_oy]
            hi = [s for s in lm if s["oy"] <= base_oy]
            if lo:
                t += "_{%s}" % _seq(lo)[0]
                p += "_{%s}" % _seq(lo)[1]
            if hi:
                t += "^{%s}" % _seq(hi)[0]
                p += "^{%s}" % _seq(hi)[1]
        if subs:
            t += "_{%s}" % _seq(subs)[0]
            p += "_{%s}" % _seq(subs)[1]
        if sups:
            t += "^{%s}" % _seq(sups)[0]
            p += "^{%s}" % _seq(sups)[1]
        pairs.append((t, p))
    pre = asc.get(None)                # scripts before the first atom
    if pre:
        t = p = "{}"
        if pre.get("sub"):
            t += "_{%s}" % _seq(pre["sub"])[0]
            p += "_{%s}" % _seq(pre["sub"])[1]
        if pre.get("sup"):
            t += "^{%s}" % _seq(pre["sup"])[0]
            p += "^{%s}" % _seq(pre["sup"])[1]
        pairs.insert(0, (t, p))
    tex = plain = ""
    for i, (t, p) in enumerate(pairs):
        if i:
            a, b = _tok(pairs[i - 1][0]), _tok(t)
            if b != "," and (a in _SPACED or b in _SPACED or a == ","):
                tex += " "
                plain += " "
        tex += t
        plain += p
    return tex, plain

def _pure_math(L):
    """line holding nothing but a formula (plus closing punctuation)"""
    for s in L["spans"]:
        t = s["text"].strip()
        if not t or s.get("math") or _font_base(s["font"]).startswith(MATH_FONTS):
            continue
        if _font_base(s["font"]) == MATH_ROMAN:
            continue
        if all(c in _CJK_PUNCT for c in t):
            continue
        return False
    return any(s.get("math") for s in L["spans"])

def _mathify(L, gl):
    """replace the formula spans of line L by inline TeX math"""
    Lsp = L["spans"]
    if not any(s.get("math") for s in Lsp):
        return
    lg = _line_glyphs(L, gl)
    # spans of the formula fonts and of upright Times form runs; a run
    # holding at least one formula span is one inline formula (operators,
    # exponents and trailing digits of simple formulas are upright Times)
    kinds = ["f" if not s["text"].strip() or _math_font_span(s)
             or _font_base(s["font"]) == MATH_ROMAN else "t" for s in Lsp]
    inz = [False] * len(Lsp)
    k = 0
    while k < len(Lsp):
        if kinds[k] == "t":
            k += 1
            continue
        j = k
        while j < len(Lsp) and kinds[j] == "f":
            j += 1
        if any(Lsp[q].get("math") for q in range(k, j)):
            for q in range(k, j):
                inz[q] = True
        k = j
    sp2 = _script_spans(L)
    if sp2 is not None:                # the sentence punctuation of a
        for s, t2 in zip(Lsp, sp2):    # formula line is no superscript
            if t2["text"][:2] in ("^{", "_{") and \
                    not any(c.isalnum() for c in s["text"]):
                t2["text"] = s["text"]
    runs, plain = [], []
    prev = None
    k = 0
    while k < len(Lsp):
        j = k
        while j < len(Lsp) and inz[j] == inz[k]:
            j += 1
        seg = Lsp[k:j]
        if inz[k]:
            zone = [s for s in seg if s["text"].strip()]
            zg = [g for g in lg if any(_same_font_span(g, s) for s in seg)]
            if zg:
                oys = collections.Counter(round(g["oy"], 1) for g in zg)
                zg.extend(_parens_near(gl, seg[0]["x0"], seg[-1]["x1"],
                                       max(oys.items(), key=lambda kv: (kv[1], kv[0]))[0]))
            res = math_tex(zg)
            if res is None:
                return              # unidentified glyph: keep the figure
            gap = ""
            if prev is not None:
                g = zone[0]["x0"] - prev["x1"]
                pb = prev["text"][-1] if prev["text"] else ""
                nt = seg[[q for q in range(len(seg))
                          if seg[q]["text"].strip()][0]]["text"][0]
                if g > 0.5 and pb and pb != " " and not is_cjk(nt) \
                        and nt not in _CJK_CLOSE and \
                        prev["text"][:2] not in ("^{", "_{"):
                    gap = " "
            runs.append((gap + "\x01$%s$\x01" % res[0],
                         zone[-1]["color"], zone[-1]["bold"]))
            plain.append(gap + res[1])
            prev = dict(zone[-1], text=res[1])
        else:
            if prev is not None and seg[0]["text"][:1] in _CJK_CLOSE \
                    and prev["text"] and prev["text"][-1] != " ":
                # closing punctuation sticks to the formula before it
                prev = dict(prev, x1=max(prev["x1"], seg[0]["x0"]))
            prev = _runs_from([dict(s, text=t2["text"]) for s, t2 in
                               zip(seg, (sp2 if sp2 is not None else Lsp)[k:j])],
                              runs, prev, plain)
        k = j
    L["mruns"], L["text"] = runs, "".join(plain).strip()
    L["pure"] = _pure_math(L)

def math_page_rows(units):
    """visual lines of a page with typeset formulas, grouped by baseline.

    The 40pt glyph boxes of the math fonts also grouped prose set beside a
    formula into one text line (an inline formula and its sentence, or a
    sentence and the display formula below it).  On such a page the spans
    of those lines are placed by their baseline instead: spans sharing a
    baseline (+-3pt) that follow each other within 40pt form a row, and a
    smaller span 3..9.5pt off a row's baseline, inside its x-range, is
    one of its sub/superscripts (the limits of a product sit 13pt away
    and stay rows of their own).
    """
    items = []
    for spans in units:
        if len(spans) > 1 and any(s.get("math") for s in spans):
            items.extend([s] for s in spans if s["text"].strip())
        else:
            items.append(spans)
    info = []
    for sp in items:
        w = collections.defaultdict(float)
        for s in sp:
            if s["text"].strip():
                w[round(s["oy"], 1)] += len(s["text"].strip())
        base = max(w.items(), key=lambda kv: (kv[1], kv[0]))[0] if w \
            else round(sp[0]["oy"], 1)
        info.append(dict(spans=sp, base=base, n=sum(w.values()),
                         size=max(_eff_size(s) for s in sp),
                         x0=min(s["x0"] for s in sp),
                         x1=max(s["x1"] for s in sp)))
    def ref(R):
        # baseline and font size of a row's full-size text (its
        # sub/superscripts are smaller and sit off that baseline)
        w, ws = collections.defaultdict(float), collections.defaultdict(float)
        for it in R["items"]:
            for s in it["spans"]:
                if s["text"].strip():
                    w[round(s["oy"], 1)] += len(s["text"].strip())
                    ws[round(_eff_size(s), 1)] += len(s["text"].strip())
        if not w:
            return None, 0.0
        big = max(ws.items(), key=lambda kv: (kv[1], kv[0]))[0]
        w2 = collections.defaultdict(float)
        for it in R["items"]:
            for s in it["spans"]:
                if s["text"].strip() and _eff_size(s) >= 0.85 * big:
                    w2[round(s["oy"], 1)] += len(s["text"].strip())
        return max(w2.items(), key=lambda kv: (kv[1], kv[0]))[0], big

    info.sort(key=lambda it: (it["base"], it["x0"]))
    rows = []
    for it in info:
        tgt = None
        for R in rows:
            if abs(R["base"] - it["base"]) <= 3.0 \
                    and it["x0"] <= R["x1"] + 40 and it["x1"] >= R["x0"] - 40:
                tgt = R
                break
        if tgt is None:
            it["items"] = [it]
            rows.append(it)
            it["ref"], it["rsize"] = ref(it)
        else:
            n0, n1 = tgt["n"], it["n"]
            if n0 + n1:
                tgt["base"] = (tgt["base"] * n0 + it["base"] * n1) / (n0 + n1)
            tgt["n"] = n0 + n1
            tgt["items"].append(it)
            tgt["x0"] = min(tgt["x0"], it["x0"])
            tgt["x1"] = max(tgt["x1"], it["x1"])
            tgt["ref"], tgt["rsize"] = ref(tgt)

    while True:                         # a printed row whose spans were
        hit = None                     # listed by increasing baseline
        for a in range(len(rows)):
            for b in range(a + 1, len(rows)):
                A, B = rows[a], rows[b]
                gap = max(A["x0"] - B["x1"], B["x0"] - A["x1"])
                if abs(A["ref"] - B["ref"]) <= 3.0 and gap <= 40:
                    hit = (a, b)
                    break
            if hit:
                break
        if not hit:
            break
        A, B = (rows[hit[0]], rows[hit[1]])
        A["items"].extend(B["items"])
        A["x0"], A["x1"] = min(A["x0"], B["x0"]), max(A["x1"], B["x1"])
        A["ref"], A["rsize"] = ref(A)
        del rows[hit[1]]

    while True:                         # sub/superscripts: smaller spans
        moved = False                   # 3..9.5pt off a row's baseline,
        for R in rows:                  # beside its text
            for it in list(R["items"]):
                best = None
                for B in rows:
                    if B is R or not B["items"] or B["ref"] is None:
                        continue
                    d = abs(it["base"] - B["ref"])
                    if 3.0 < d <= 9.5 and it["size"] < 0.87 * B["rsize"] \
                            and it["x0"] <= B["x1"] + 6 \
                            and it["x1"] >= B["x0"] - 6 \
                            and (best is None or d < best[0]):
                        best = (d, B)
                if best:
                    R["items"].remove(it)
                    best[1]["items"].append(it)
                    moved = True
        if not moved:
            break
    out = []
    for R in rows:
        if not R["items"]:
            continue
        spans = [s for it in R["items"] for s in it["spans"]]
        out.append(dict(x0=min(s["x0"] for s in spans),
                        y0=min(s["y0"] for s in spans),
                        x1=max(s["x1"] for s in spans),
                        y1=max(s["y1"] for s in spans),
                        spans=spans))
    return out

def build_nodes(page, tabrects, tabs, imgs, is_app, draws=None):
    lines = page_visual_lines(page)
    draws = draws or []
    nodes = []
    # typeset formulas: consecutive formula-only lines (the limits of a
    # product sit on lines of their own) are one displayed equation; a
    # formula-only line that continues an unfinished prose line is inline
    # math of that paragraph (the sentence goes on after it)
    gl = page_math_glyphs(page)
    mdisp, mskip, mcont = {}, set(), set()
    k = 0
    while k < len(lines):
        if not lines[k].get("pure"):
            k += 1
            continue
        j = k + 1
        while j < len(lines) and lines[j].get("pure") \
                and 0 <= lines[j]["y0"] - lines[j - 1]["y0"] <= 24:
            j += 1
        blk = lines[k:j]
        P = lines[k - 1] if k else None
        if len(blk) == 1 and blk[0]["x0"] < 62 and P is not None \
                and is_prose(P) and P["y0"] < blk[0]["y0"] \
                and blk[0]["y0"] - P["y1"] <= 27 \
                and pua_map(P["text"]).rstrip()[-1:] not in "\u3002\uff1b\uff1a\uff01\uff1f":
            mcont.add(id(blk[0]))
        else:
            res = math_tex([g for Q in blk for g in _line_glyphs(Q, gl)])
            if res is not None:
                # revision colour of the equation: the colour most of
                # its characters are printed in (0 = black)
                wcol = {}
                for Q in blk:
                    for sp in Q["spans"]:
                        n = len(sp["text"].strip())
                        if n:
                            wcol[sp["color"]] = wcol.get(sp["color"], 0) + n
                tot = sum(wcol.values()) or 1
                col = max(wcol, key=lambda c: wcol[c]) if wcol else 0
                if wcol.get(col, 0) < 0.5 * tot:
                    col = 0
                mdisp[id(blk[0])] = (res[0], res[1], max(Q["y1"] for Q in blk), col)
                mskip.update(id(Q) for Q in blk)
        k = j
    for L in lines:
        if id(L) in mskip:
            L["mdisp"] = True
        if id(L) in mcont:
            L["mcont"] = True
    # A bit-field diagram's field labels ("TAOpcode", "Address[31:6]" ...)
    # are text lines enclosed in ruled cells.  Their cell lines are
    # zero-area strokes, invisible to `draws`, so nothing distinguished
    # them from body text: they were emitted as text and at the same time
    # rendered inside the figure crop above them (duplicated), while the
    # rest of their row was blanked out of the crop.  Such labels stay in
    # the figure: `cell` is the ruled cell they sit in.
    rules = []
    def diagram_label(L):
        if not rules:
            rules.append(stroke_rules(page))
        cell = framed_cell(L, rules[0])
        if cell is None or cell.height < 45 or cell.width > 400:
            return None
        for n in reversed(nodes):          # nearest caption above decides
            if L["y0"] - n.y1 > 300:
                break
            if n.kind in ("figcap", "tabcap"):
                if n.kind == "tabcap":
                    return None
                break
        for tr in tabrects:                # row of a detected table
            if tr.x1 > cell.x0 and tr.x0 < cell.x1 and (
                    abs(cell.y0 - tr.y1) <= 3 or abs(tr.y0 - cell.y1) <= 3):
                return None
        return cell
    # pseudocode blocks: keep the whole listing as one figure instead of
    # emitting its brace/semicolon lines as tiny image slivers
    # Rows whose left fragment is body prose: page_visual_lines keeps
    # differently-styled spans of one printed row as separate lines, so
    # the remaining fragments of a prose row (English terms, trailing
    # clauses starting right of x=170) belong to the same sentence and
    # must become text as well instead of tiny figure crops.
    para_row = set()
    rows, rr = [], []
    for L in lines:
        if rr and L["y0"] - rr[-1]["y0"] <= 3:
            rr.append(L)
        else:
            if rr:
                rows.append(rr)
            rr = [L]
    if rr:
        rows.append(rr)
    for ri, row in enumerate(rows):
        if any(Q["x0"] < 170 and is_prose(Q) for Q in row):
            para_row.update(id(Q) for Q in row)
            continue
        # an ASCII-only row directly under a dangling prose line is the
        # wrapped continuation of that sentence (protocol chains etc.)
        if len(row) == 1 and ri and rows[ri - 1][0]["y0"] > 55 \
                and 0 < row[0]["y0"] - rows[ri - 1][0]["y0"] < 40 \
                and any(is_prose(Q) for Q in rows[ri - 1]):
            ptxt = pua_map([Q for Q in rows[ri - 1] if is_prose(Q)][-1]["text"]).rstrip()
            tt = pua_map(row[0]["text"]).strip()
            if ptxt and ptxt[-1] not in "\u3002\uff1b\uff1a\uff01\uff1f" and tt \
                    and sum(1 for c in tt if is_cjk(c)) == 0 and "=" not in tt \
                    and len(tt) <= 90:
                para_row.add(id(row[0]))
    code_skips = set()
    i = 0
    while i < len(lines):
        if not _code_line(lines[i]):
            i += 1
            continue
        j = i + 1
        while j < len(lines) and _code_line(lines[j], lines[j - 1]):
            j += 1
        run = lines[i:j]
        if all(any(tr.x0 - 2 <= (R["x0"] + R["x1"]) / 2 <= tr.x1 + 2
                   and tr.y0 - 2 <= (R["y0"] + R["y1"]) / 2 <= tr.y1 + 2
                   for tr in tabrects) for R in run):
            i = j                   # text of a detected table's cell: the
            continue                # table renders it, no separate listing
        n_code = sum(1 for R in run
                     if re.search(r"[{};]", R["text"]) or _CODE_KW.match(R["text"].strip())
                     or re.match(r"[A-Za-z][A-Za-z0-9_]*(<[^<>]{0,40}>)?\s*=[^=]", R["text"].strip()))
        if len(run) >= 2 and n_code >= 2:
            x0 = min(R["x0"] for R in run); x1 = max(R["x1"] for R in run)
            y0 = min(R["y0"] for R in run); y1 = max(R["y1"] for R in run)
            if y1 - y0 < 420:
                nodes.append(Elem(y0, x0, "code", x0=x0, x1=x1, y0=y0, y1=y1,
                                  lines=[(R["x0"], R["text"].strip()) for R in run]))
                code_skips.update(range(i, j))
        i = j
    for li, L in enumerate(lines):
        if li in code_skips:
            continue
        if L["y0"] < 52 or L["y0"] > 788:
            continue
        cx = (L["x0"] + L["x1"]) / 2
        cy = (L["y0"] + L["y1"]) / 2
        if any(tr.x0 - 2 <= cx <= tr.x1 + 2 and tr.y0 - 2 <= cy <= tr.y1 + 2 for tr in tabrects):
            continue
        t = L["text"]
        if not t:
            continue
        if t.strip() in ("\u2026", "\u2026\u2026", "\u22ef", "\u22ef\u22ef"):
            continue
        # typeset display formula (classified in the formula pass above)
        if L.get("mdisp"):
            if id(L) in mdisp:
                tex, plain, yb, col = mdisp[id(L)]
                nodes.append(Elem(L["y0"], L["x0"], "math", tex=tex,
                                  plain=plain, y1=yb, L=L, color=col))
            continue                # further lines of the same equation
        if id(L) in mcont:
            nodes.append(Elem(L["y0"], L["x0"], "para", L=L, y1=L["y1"]))
            continue
        h = classify_heading(L, is_app)
        if h:
            nodes.append(Elem(L["y0"], L["x0"], "heading", level=h[1], title=h[2],
                              y1=L["y1"], L=L))
            continue
        if has_wingdings(L):
            glyph = BUL0 if BUL0 in t else BUL1
            lvl = 0 if glyph == BUL0 else 1
            rest = "".join(s["text"] for s in L["spans"] if "Wingdings" not in s["font"]).strip()
            nodes.append(Elem(L["y0"], L["x0"], "liststart", level=lvl, L=L,
                              rest=rest, enum=False, y1=L["y1"]))
            continue
        if not L["bold"] and L["size"] <= 11 and L["x0"] < 85:
            m = RE_ENUMM.match(t)
            if m:
                nodes.append(Elem(L["y0"], L["x0"], "liststart", level=0, L=L,
                                  rest=m.group(2).strip(), enum=True,
                                  num=m.group(1), y1=L["y1"]))
                continue
        _ncjk = sum(1 for c in t if is_cjk(c))
        if 150 <= L["x0"] <= 300 and len(t) <= 24 and 4 <= _ncjk <= 8 \
                and not re.search(r"[。；：，]", t) and not _is_tabhdr_text(t) \
                and not RE_FIGCAP.match(t) and not RE_TABCAP.match(t):
            nodes.append(Elem(L["y0"], L["x0"], "minicap", title=t, y1=L["y1"], L=L))
            continue
        if L["x0"] >= 150:
            m = RE_FIGCAP.match(t)
            if m:
                nodes.append(Elem(L["y0"], L["x0"], "figcap", num=m.group(1),
                                  title=m.group(2).strip(), y1=L["y1"], L=L))
                continue
            m = RE_TABCAP.match(t)
            if m:
                nodes.append(Elem(L["y0"], L["x0"], "tabcap", num=m.group(1),
                                  title=m.group(2).strip(), y1=L["y1"], L=L))
                continue
        dcell = diagram_label(L)
        bx = (50 <= L["x0"] <= 62) or (74 <= L["x0"] <= 82) or \
             (96 <= L["x0"] <= 104) or (135 <= L["x0"] <= 146)
        if bx and not RE_LABELS.match(t) and not _is_labelrow(L, lines, draws) \
                and not _in_drawing_box(L, draws) and not _is_tabhdr_text(t):
            if is_prose(L):
                nodes.append(Elem(L["y0"], L["x0"], "para", L=L, y1=L["y1"]))
                continue
            # short plain ASCII lines are still body text; long unbreakable
            # identifier/formula runs become figures (they cannot be typeset
            # as flowing text without overfull lines)
            if not is_mathy(L) and not _LONG_TOKEN.search(t) \
                    and dcell is None:
                nodes.append(Elem(L["y0"], L["x0"], "para", L=L, y1=L["y1"]))
                continue
        if L["x0"] < 170 and is_prose(L) and not _in_drawing_box(L, draws) \
                and not _is_tabhdr_text(t):
            nodes.append(Elem(L["y0"], L["x0"], "para", L=L, y1=L["y1"]))
            continue
        if id(L) in para_row and not _in_drawing_box(L, draws) \
                and not _is_tabhdr_text(t) and not _math_glyphs(pua_map(t)):
            nodes.append(Elem(L["y0"], L["x0"], "para", L=L, y1=L["y1"]))
            continue
        # an isolated clean display line (formula, protocol chain, field
        # label, annotation) is text, not a figure: its neighbourhood must
        # be free of tables/drawings/captions, and the pixels under it must
        # be its own glyphs only (any other ink = diagram -> keep the crop)
        flat = script_flat(L) if _has_scripts(L) else None
        tt = (flat if flat is not None else pua_map(t)).strip()
        mxs = max((s["size"] for s in L["spans"]), default=10.0)
        # vertical figure labels ("Check_En" rotated 90deg) are tall
        # relative to their font size; boxed-cell labels sit between
        # horizontal rules of the surrounding diagram
        near_rule = (L["y1"] - L["y0"]) > 2.6 * mxs or any(
            (d[1] - d[0]) < 2 and (d[3] - d[2]) > 20
            and not any(tr.x0 - 3 <= (d[2] + d[3]) / 2 <= tr.x1 + 3
                        and tr.y0 - 3 <= d[0] <= tr.y1 + 3
                        for tr in tabrects)
            and L["y0"] - 20 < d[0] < L["y1"] + 20
            for d in draws)
        if tt and dcell is None and not near_rule \
                and sum(1 for c in tt if is_cjk(c)) == 0 \
                and not _math_glyphs(pua_map(t)) and 8 <= len(tt) <= 90 \
                and not _in_drawing_box(L, draws) and _ink_clean(page, L):
            ylo, yhi = L["y0"] - 8, L["y0"] + 42
            ok = not any(d[4] >= 400 and d[0] <= yhi and d[1] >= ylo
                         for d in draws)
            # field-row ladder: L sits directly below another clean ASCII
            # label line (SEID[127:96]..[31:0] rows of a bit-field figure);
            # the ladder's last row may face the figure caption, which must
            # not veto it - the ladder IS the figure's text
            ladder = False
            if tt and all(c.isascii() for c in tt):
                for Q in lines:
                    if Q is L:
                        continue
                    if 15 <= L["y0"] - Q["y0"] <= 35:
                        qt2 = pua_map(Q["text"]).strip()
                        if (qt2 and all(c.isascii() for c in qt2)
                                and not _math_glyphs(qt2)
                                and not _in_drawing_box(Q, draws)
                                and _ink_clean(page, Q)):
                            ladder = True
                        break
            if ok:
                for Q in lines:
                    if Q is L or not (ylo <= Q["y0"] <= yhi):
                        continue
                    qc = (Q["x0"] + Q["x1"]) / 2
                    if any(tr.x0 - 2 <= qc <= tr.x1 + 2
                           and tr.y0 - 2 <= Q["y0"] <= tr.y1 + 2
                           for tr in tabrects):
                        continue
                    if classify_heading(Q, is_app):
                        continue
                    qt = pua_map(Q["text"])
                    if RE_FIGCAP.match(qt) or RE_TABCAP.match(qt):
                        if not ladder:
                            ok = False
                            break
                        continue
                    # a non-prose neighbour only vetoes when it carries
                    # graphics ink; clean sibling labels convert together
                    if not is_prose(Q) and not _ink_clean(page, Q):
                        ok = False
                        break
            if ok:
                nodes.append(Elem(L["y0"], L["x0"], "disp", text=tt,
                                  y1=L["y1"], L=L))
                continue
        nodes.append(Elem(L["y0"], L["x0"], "mat", L=L, y1=L["y1"],
                          hdr=_is_tabhdr_text(t), cell=dcell))
    for t in tabs:
        nodes.append(Elem(t.bbox[1], t.bbox[0], "table", t=t, y1=t.bbox[3]))
    for im in imgs:
        nodes.append(Elem(im["r"].y0, im["r"].x0, "img", im=im, y1=im["r"].y1))
    nodes.sort(key=lambda e: (e.y, e.x))
    # caption continuation (2nd line of a caption)
    merged, i = [], 0
    while i < len(nodes):
        e = nodes[i]
        if e.kind in ("figcap", "tabcap") and i + 1 < len(nodes):
            n2 = nodes[i + 1]
            if n2.kind == "mat" and 12 < n2.y - e.y < 28 and n2.L["x0"] >= 150 \
               and n2.L["x1"] - n2.L["x0"] < 350:
                e.title = (e.title + " " + n2.L["text"]).strip()
                i += 2
                merged.append(e)
                continue
        merged.append(e)
        i += 1
    # inline script-formula splice: clean single-line mat fragments holding
    # only the superscript tail of a sentence that flows around them
    # ("...项式为：x" + mats("^{30} + x^{28} + ... + 1。")) rejoin the
    # paragraph instead of becoming a figure crop
    out = []
    i = 0
    while i < len(merged):
        e = merged[i]
        if e.kind == "mat" and e.L is not None and i > 0 \
                and merged[i - 1].kind == "para":
            j = i
            mats = []
            while j < len(merged) and merged[j].kind == "mat" \
                    and merged[j].L is not None:
                mats.append(merged[j])
                j += 1
            if j < len(merged) and 1 <= len(mats) <= 30 \
                    and merged[j].kind == "para" \
                    and not _math_glyphs("".join(m.L["text"] for m in mats)):
                nxt = merged[j]
                mats.sort(key=lambda m: m.x)
                mx0 = mats[0].x
                mx1 = max(m.L["x1"] for m in mats)
                my0 = min(m.y for m in mats)
                my1 = max(m.y1 for m in mats)
                pt = pua_map(merged[i - 1].L["text"])
                nt = pua_map(nxt.L["text"])
                if (pt and nt and my1 - my0 <= 40
                        and pt.rstrip()[-1:] not in ("", "。", "；", "：", "！", "？")
                        and nxt.y >= my0 - 2 and nxt.y1 <= my1 + 2
                        and nxt.x < mx0 - 10 and mx0 - nxt.L["x1"] < 12
                        and len(nt.strip()) <= 24):
                    flat = "".join(script_flat(m.L) for m in mats).strip()
                    prev = merged[i - 1]
                    spans = list(prev.L["spans"]) + list(nxt.L["spans"])
                    spans.append(dict(text=flat, color=0, bold=False, font="",
                                      size=10.0, x0=mx0, y0=my0, x1=mx1, y1=my1))
                    comb = dict(x0=prev.L["x0"], y0=prev.L["y0"],
                                x1=max(prev.L["x1"], mx1, nxt.L["x1"]),
                                y1=my1, spans=spans,
                                text=join_para(join_para(prev.L["text"],
                                                         nxt.L["text"]), flat))
                    out[-1] = Elem(prev.y, prev.x, "para", L=comb, y1=my1)
                    i = j + 1
                    continue
        out.append(e)
        i += 1
    return out

def group_flow(nodes):
    flow = []
    for e in nodes:
        if e.kind == "liststart":
            head = None
            if flow and flow[-1][0] == "para":
                pe = flow[-1][1]
                tx = 99 if e.level == 0 else 139
                if tx - 8 <= pe.x <= tx + 8 and 0 <= e.y - pe.y <= 5:
                    head = pe.L
                    flow.pop()
            it = dict(level=e.level, y=e.y, y1=e.y1, L=e.L, rest=e.rest,
                      enum=e.enum, num=getattr(e, "num", None), head=head, lines=[])
            flow.append(("list", it))
            continue
        flow.append((e.kind, e))
    out, open_it = [], None
    for (kind, payload) in flow:
        if kind == "list":
            open_it = payload
            out.append((kind, payload))
            continue
        if open_it is not None and kind == "para":
            tx = 99 if open_it["level"] == 0 else 139
            if tx - 8 <= payload.x <= tx + 8 and 0 <= payload.y - open_it["y1"] < 27:
                open_it["lines"].append(payload.L)
                open_it["y1"] = max(open_it["y1"], payload.y1)
                continue
        open_it = None
        out.append((kind, payload))
    return out

# ------------------------------------------------------------ table rendering
def colspec_for(grid, fscale=1.0):
    ncols = max((len(r) for r in grid), default=0)
    if ncols == 0:
        return [], [], []
    maxw = [0] * ncols
    multi = [False] * ncols
    for row in grid:
        for ci in range(ncols):
            cell = row[ci] if ci < len(row) else None
            if not cell:
                continue
            if len(cell) > 1:
                multi[ci] = True
            for runs in cell:
                w = 0
                for t, _, _ in runs:
                    w += sum(2 if is_cjk(c) else 1 for c in t)
                maxw[ci] = max(maxw[ci], w)
    W = 481.0
    tot = sum(maxw) + ncols
    specs = []
    for ci, mx in enumerate(maxw):
        w = W * (mx + 1) / tot
        if mx > 12 or multi[ci]:
            # multi-line cells need a p column: \\ inside l/c cells is a row
            # break (row separator), \newline only works in paragraph cells.
            minw = min(340.0, mx * 5.25 + 12.0)
            # keep centered alignment only for columns that would have been c
            center = (mx <= 12) and ci != 0
            specs.append(("p", max(28.0, min(340.0, max(w, minw))), center))
        elif ci == 0:
            specs.append(("l", mx * 5.25 + 12.0, False))
        else:
            specs.append(("c", mx * 5.25 + 12.0, False))
    # total table width must fit W: p widths + non-p natural widths +
    # intercolumn spacing (outer tabcolsep removed via @{} in the preamble)
    spacing = 12.0 * (ncols - 1) + (ncols + 1) * 0.4
    nonp_w = sum(w for k, w, _ in specs if k != "p")
    pw = sum(w for k, w, _ in specs if k == "p")
    budget = W - spacing - nonp_w
    if pw > budget and pw > 0:
        scale = max(0.5, budget / pw)
        specs = [(k, w * scale if k == "p" else w, c) for k, w, c in specs]
    out = []
    for k, w, center in specs:
        if k == "p":
            pre = "\\centering" if center else "\\raggedright"
            out.append(">{%s\\arraybackslash}p{%.0fpt}" % (pre, w))
        else:
            out.append(k)
    # natural (unpadded) width per column, at the applied font scale:
    # used for total-width and multicolumn-span estimates. The +12pt
    # padding in the l/c spec entries is a safety margin, not width.
    natw = [(w - 12.0) * fscale if k != "p" else w for k, w, _ in specs]
    return out, specs, natw

def render_cell(cell, pcol, force_bold=False):
    if not cell:
        return ""
    plain = ["".join(t for t, _, _ in ln) for ln in cell]
    if pcol:
        bstarts = [t.lstrip().startswith(("\u2022", "\u25aa")) for t in plain]
        if any(bstarts):
            items = []
            for t in plain:
                ts = t.strip()
                if ts.startswith(("\u2022", "\u25aa")):
                    items.append(ts[1:].strip())
                elif items and ts:
                    items[-1] = join_para(items[-1], ts)
            if items:
                it = "\\begin{itemize}[leftmargin=1.4em,itemsep=0pt,parsep=0pt]\n"
                if force_bold:
                    it += "".join("\\item \\textbf{%s}\n" % esc(a) for a in items)
                else:
                    it += "".join("\\item %s\n" % esc(a) for a in items)
                it += "\\end{itemize}"
                return it
        parts = [tex_runs(ln) for ln in cell]
        if force_bold:
            parts = ["\\textbf{%s}" % p for p in parts]
        # \newline{} (braces!): \\ inside cells is the row separator, and a
        # bare \newline would swallow the next letter into one control word.
        return "\\newline{}".join(parts)
    parts = [tex_runs(ln) for ln in cell]
    if force_bold:
        parts = ["\\textbf{%s}" % p for p in parts]
    return "\\newline{}".join(parts)

def table_grid(t, chars):
    # PyMuPDF 2.x: t.rows[ri].cells[ci] is the cell rect for grid position
    # (ri, ci), or None where that position is covered by a merged cell
    # (the merge owner's full rect appears in the top-left covered position).
    # The flat t.cells list must not be indexed directly: it is deduplicated
    # (len < nrows*ncols whenever the table has merged cells) and its order
    # is not stable (row-major on some tables, column-major on others).
    rows = t.rows
    rects = [[cellrect(c) for c in row.cells] for row in rows]
    grid = [[cell_lines(chars, r) if r is not None else None for r in row]
            for row in rects]
    # horizontal spans: spans[ri][ci] = number of consecutive columns the
    # cell at (ri,ci) occupies (0 = position covered by a merge)
    ncols = max((len(r) for r in grid), default=0)
    xs = sorted({round(v, 1) for row in rects for r in row if r is not None
                for v in (r.x0, r.x1)})
    spans = [[1] * ncols for _ in grid]
    if ncols and len(xs) == ncols + 1:
        for ri, row in enumerate(rects):
            for ci, r in enumerate(row):
                if r is None:
                    spans[ri][ci] = 0
                else:
                    j = ci
                    while j + 1 < ncols and xs[j + 2] <= r.x1 + 0.6:
                        j += 1
                    spans[ri][ci] = j - ci + 1
    return grid, spans

def render_table(t, chars, cap):
    grid, spans = table_grid(t, chars)
    nrows = len(grid)
    ncols = max((len(r) for r in grid), default=0)
    if ncols == 0:
        return ""
    # font size for wide tables (applied around the environment; for
    # longtable the state set in the surrounding group persists across
    # page breaks). fscale scales the width estimates to the applied font.
    if ncols > 8:
        font, fscale = "\\scriptsize", 0.70
    elif ncols > 6:
        font, fscale = "\\small", 0.86
    else:
        font, fscale = None, 1.0
    spec, specs, natw = colspec_for(grid, fscale)
    # wide tables: the default tabcolsep (6pt -> 12pt gaps) can push the
    # total width past the text block; shrink it so the natural estimate
    # fits. Set before the environment (a length change inside longtable at
    # row-start is illegal) and restored afterwards so following tables
    # keep the default.
    W = 481.0
    ts = None
    if ncols > 1 and sum(natw) + 12.0 * (ncols - 1) + (ncols + 1) * 0.4 > W:
        ts = (W - sum(natw) - (ncols + 1) * 0.4) / (2.0 * (ncols - 1))
        ts = max(1.0, int(ts * 0.95 * 10) / 10.0)
    gap = 2.0 * (ts if ts is not None else 6.0) + 0.4
    def row_tex(ri, boldrow=False):
        row = grid[ri]
        cells = []
        ci = 0
        while ci < ncols:
            sp = spans[ri][ci] if ci < len(spans[ri]) else 1
            cell = row[ci] if ci < len(row) else None
            if sp >= 2:
                # horizontally merged cell: owner text spans sp columns.
                # Single-line bodies use a plain l multicolumn (no fixed
                # width: the text fit the span in the source, so it cannot
                # overflow). Multi-line bodies need a p column to wrap; its
                # width is the estimated span width (natural column widths
                # plus the intercolumn gaps, at the applied tabcolsep).
                nlines = len(cell) if cell else 0
                if nlines > 1:
                    tot = sum(natw[j] for j in range(ci, ci + sp)) \
                        + (sp - 1) * gap
                    cells.append("\\multicolumn{%d}{p{%.0fpt}}{%s}"
                                 % (sp, tot, render_cell(cell, True, boldrow)))
                else:
                    cells.append("\\multicolumn{%d}{l}{%s}"
                                 % (sp, render_cell(cell, False, boldrow)))
                ci += sp
            else:
                pcol = spec[ci].startswith(">")
                cells.append(render_cell(cell, pcol, boldrow))
                ci += 1
        return " & ".join(cells) + " \\\\"
    def emit_ts(out):
        if ts is not None:
            out.append("\\setlength{\\tabcolsep}{%.1fpt}" % ts)
    # estimated typeset height. A tabular box taller than the text block
    # (727.9pt) cannot break across pages: TeX overflows it into the bottom
    # margin (the worst tables spill off the page, hiding their last rows)
    # and can leave a whole blank page behind. Route such tables to
    # longtable, which breaks at row boundaries and repeats the header.
    # The estimate is deliberately pessimistic (5.5pt per half-width char
    # for wrap, 13pt/line, 7pt/row padding) so borderline tables become
    # longtables rather than overflow.
    line_h = 13.0 if font is None else (10.8 if font == "\\small" else 8.5)
    def est_lines(ri):
        lines = 1
        row = grid[ri]
        ci = 0
        while ci < ncols:
            sp = spans[ri][ci] if ci < len(spans[ri]) else 1
            cell = row[ci] if ci < len(row) else None
            if cell:
                if sp >= 2 and len(cell) > 1:
                    cw = sum(natw[j] for j in range(ci, ci + sp)) \
                        + (sp - 1) * gap - 2.0 * (ts if ts is not None else 6.0)
                elif spec[ci].startswith(">"):
                    cw = specs[ci][1] - 2.0 * (ts if ts is not None else 6.0)
                else:
                    cw = None  # natural-width l/c column: never wraps
                if cw is None:
                    lines = max(lines, len(cell))
                else:
                    n = 0
                    for ln in cell:
                        u = sum(2 if is_cjk(c) else 1
                                for t, _, _ in ln for c in t)
                        cw_i = int(max(20.0, cw))
                        n += max(1, (int(u * 5.5) + cw_i - 1) // cw_i)
                    lines = max(lines, n)
            ci += max(1, sp)  # max(1,.) : vertical merges leave span-0 cells
        return lines
    tall = sum(est_lines(ri) for ri in range(nrows)) * line_h \
        + nrows * 7.0 > 700.0
    if nrows <= LONGTABLE_ROWS and not tall:
        out = ["\\begin{center}"]
        if cap:
            out.append("\\captionof{table}{%s}" % cap)
        if font:
            out.append(font)
        emit_ts(out)
        out.append("\\begin{tabular}{|@{}%s@{}|}" % "|".join(spec))
        out.append("\\hline")
        out.append(row_tex(0, True))
        out.append("\\hline")
        for ri in range(1, nrows):
            out.append(row_tex(ri))
            out.append("\\hline")
        out.append("\\end{tabular}")
        if ts is not None:
            out.append("\\setlength{\\tabcolsep}{6pt}")
        out.append("\\end{center}")
        return "\n".join(out)
    else:
        # font size and tabcolsep go BEFORE \begin{longtable}: a change
        # inside the environment (at row-start) would start cell content
        # and make the following \hline a "Misplaced \noalign". The state
        # set in the surrounding group persists across longtable page
        # breaks; tabcolsep is restored after the table.
        out = []
        if font:
            out.append(font)
        emit_ts(out)
        out.append("\\begin{longtable}{|@{}%s@{}|}" % "|".join(spec))
        if cap:
            out.append("\\caption{%s} \\\\" % cap)
        out.append("\\hline")
        out.append(row_tex(0, True))
        out.append("\\hline")
        out.append("\\endfirsthead")
        out.append("\\multicolumn{%d}{l}{\\small 续表} \\\\" % ncols)
        out.append("\\hline")
        out.append(row_tex(0, True))
        out.append("\\hline")
        out.append("\\endhead")
        for ri in range(1, nrows):
            out.append(row_tex(ri))
            out.append("\\hline")
        out.append("\\end{longtable}")
        # the font switch made before \begin{longtable} (outside any group)
        # would otherwise leak into the rest of the chapter; restore it.
        if font:
            out.append("\\normalsize")
        if ts is not None:
            out.append("\\setlength{\\tabcolsep}{6pt}")
        return "\n".join(out)

# --------------------------------------------------------------- figures
# vector working copy of the source: fig crops are emitted as vector PDF
# fragments (show_pdf_page) so they stay sharp at any zoom
_vdoc = None


def _src_doc():
    global _vdoc
    if _vdoc is None:
        _vdoc = pymupdf.open(SRC)
    return _vdoc


def hole_boxes(rect, redact):
    """Padded boxes of the re-emitted text lines, clipped to `rect`.

    A line that is emitted again as body text must vanish from the
    fragment.  It is NOT redacted: MuPDF drops every glyph whose bbox
    merely touches the redaction box, which beheads the tall scalable
    glyphs of a formula beside the line.  Each fragment instead clips
    the source page to (rect - these boxes), the exact vector
    counterpart of painting the boxes white in the old raster crops.
    Nothing is ever removed from the page, so fragments of the same
    source page cannot affect each other either.
    """
    holes = []
    for Q in redact:
        H = pymupdf.Rect(Q["x0"] - 2, Q["y0"] - 1,
                         Q["x1"] + 2, Q["y1"] + 1) & rect
        if not H.is_empty and H.width > 0.01 and H.height > 0.01:
            holes.append(pymupdf.Rect(H))
    return holes


def rect_minus(rect, holes):
    """Disjoint sub-rectangles covering `rect` minus the union of `holes`."""
    parts = [pymupdf.Rect(rect)]
    for H in holes:
        nxt = []
        for P in parts:
            I = P & H
            if I.is_empty or I.width <= 0.01 or I.height <= 0.01:
                nxt.append(P)
                continue
            if I.x0 - P.x0 > 0.01:
                nxt.append(pymupdf.Rect(P.x0, P.y0, I.x0, P.y1))
            if P.x1 - I.x1 > 0.01:
                nxt.append(pymupdf.Rect(I.x1, P.y0, P.x1, P.y1))
            if I.y0 - P.y0 > 0.01:
                nxt.append(pymupdf.Rect(I.x0, P.y0, I.x1, I.y0))
            if P.y1 - I.y1 > 0.01:
                nxt.append(pymupdf.Rect(I.x0, I.y1, I.x1, P.y1))
        parts = nxt
    return parts


def _remaining_ink_rect(page, rect, holes, zoom=2, margin_px=4):
    """`rect` shrunk to the ink that survives once `holes` are blanked
    (probe render of the untouched source page), or None when nothing
    survives."""
    import numpy as np
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=rect)
    if pix.alpha or pix.colorspace is None \
            or pix.colorspace.name not in ("DeviceRGB", "rgb"):
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    w, h = pix.width, pix.height
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(
        h, w, pix.n)[..., :3].copy()
    for H in holes:
        x0 = max(0, min(w, int(np.floor((H.x0 - rect.x0) * zoom))))
        x1 = max(0, min(w, int(np.ceil((H.x1 - rect.x0) * zoom))))
        y0 = max(0, min(h, int(np.floor((H.y0 - rect.y0) * zoom))))
        y1 = max(0, min(h, int(np.ceil((H.y1 - rect.y0) * zoom))))
        arr[y0:y1, x0:x1] = 255
    ink = arr.mean(axis=2) < 250
    rows = np.nonzero(ink.any(axis=1))[0]
    cols = np.nonzero(ink.any(axis=0))[0]
    if not len(rows) or not len(cols):
        return None
    r0, r1 = max(0, rows[0] - margin_px), min(h, rows[-1] + 1 + margin_px)
    c0, c1 = max(0, cols[0] - margin_px), min(w, cols[-1] + 1 + margin_px)
    return pymupdf.Rect(rect.x0 + c0 / float(zoom),
                        rect.y0 + r0 / float(zoom),
                        rect.x0 + c1 / float(zoom),
                        rect.y0 + r1 / float(zoom))


def _clip_out_holes(frag, fpage, rect, holes):
    """Wrap the fragment's page stream in a clip path equal to the page
    minus `holes` (given in source coordinates): the grafted source page
    is then drawn only where it must remain visible."""
    local = [pymupdf.Rect(h.x0 - rect.x0, h.y0 - rect.y0,
                          h.x1 - rect.x0, h.y1 - rect.y0) for h in holes]
    subs = rect_minus(pymupdf.Rect(0, 0, rect.width, rect.height), local)
    bottom = fpage.rect.height          # PDF user space has y pointing up
    ops = " ".join("%.3f %.3f %.3f %.3f re" % (
        P.x0, bottom - P.y1, P.width, P.height) for P in subs)
    original = fpage.read_contents().decode("latin-1")
    stream = "q %s W n\n%s\nQ\n" % (ops, original)
    xref = frag.get_new_xref()
    frag.update_object(xref, "<<>>")
    frag.update_stream(xref, stream.encode("latin-1"))
    fpage.set_contents(xref)


def save_region(page, key, pno, n, rect, stats, redact=()):
    os.makedirs(os.path.join(FIGDIR, key), exist_ok=True)
    eff_w = None
    holes = hole_boxes(rect, redact)
    if holes:
        # trim the borders left blank by the clipped-out lines so the
        # fragment hugs its remaining ink
        trimmed = _remaining_ink_rect(page, rect, holes)
        if trimmed is None or trimmed.is_empty:
            return None             # the clipped-out lines were all there was
        rect = trimmed
        eff_w = rect.width
        holes = hole_boxes(rect, redact)
    frag = pymupdf.open()
    fpage = frag.new_page(width=rect.width, height=rect.height)
    fpage.show_pdf_page(fpage.rect, _src_doc(), pno, clip=rect)
    if holes:
        _clip_out_holes(frag, fpage, rect, holes)
    fn = "p%03d_f%d.pdf" % (pno + 1, n)
    frag.subset_fonts()
    frag.save(os.path.join(FIGDIR, key, fn), garbage=4, deflate=True)
    frag.close()
    stats["fig_crop"] += 1
    return os.path.join("figures", key, fn), eff_w

def flatten_white(doc, xref):
    """Load image xref and composite its /SMask transparency over white.

    PyMuPDF returns the base image only (with a dummy all-opaque alpha
    channel when the image has a /SMask), so transparent regions would
    otherwise stay black. Returns an RGB Pixmap without alpha, or None.
    """
    import numpy as np
    try:
        pix = pymupdf.Pixmap(doc, xref)
    except Exception:
        try:
            pix = pymupdf.Pixmap(doc.extract_image(xref)["image"])
        except Exception:
            return None
    if pix.colorspace is None or pix.colorspace.name not in ("DeviceRGB", "rgb"):
        try:
            pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
        except Exception:
            return None
    w, h = pix.width, pix.height
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(h, w, pix.n)
    rgb = arr[..., :3].astype(np.uint16)
    alpha = None
    if pix.alpha:
        a = arr[..., 3:4]
        if a.min() < 255:
            alpha = a
    # PDF /SMask: 0 = fully transparent, 255 = fully opaque
    sm = doc.xref_get_key(xref, "SMask")
    if sm[0] == "xref":
        try:
            mp = pymupdf.Pixmap(doc, int(sm[1].split()[0]))
            if mp.n == 1 and mp.width == w and mp.height == h \
                    and len(mp.samples) == w * h:
                alpha = np.frombuffer(mp.samples, dtype=np.uint8).reshape(h, w, 1)
        except Exception:
            pass
    if alpha is not None:
        a = alpha.astype(np.uint16)
        out = (rgb * a + 255 * (255 - a)) // 255
    else:
        out = rgb
    return pymupdf.Pixmap(pymupdf.csRGB, w, h,
                          out.astype(np.uint8).tobytes(), False)

def save_raster(doc, im, key, pno, n, stats):
    os.makedirs(os.path.join(FIGDIR, key), exist_ok=True)
    flat = flatten_white(doc, im["xref"])
    if flat is None:
        return None
    data = flat.tobytes("png")
    fn = "p%03d_f%d.png" % (pno + 1, n)
    with open(os.path.join(FIGDIR, key, fn), "wb") as f:
        f.write(data)
    stats["fig_raster"] += 1
    return os.path.join("figures", key, fn)

def tikz_source(key, pno, n):
    """Hand-redrawn TikZ version of an embedded bitmap (figures/tikz/<chapter>/<name>.tex, same
    name as the PNG would have, natural size = the placement in the source).  When it exists the
    figure is taken from there and no PNG is written."""
    rel = os.path.join("figures", "tikz", key, "p%03d_f%d.tex" % (pno + 1, n))
    return rel if os.path.exists(os.path.join(OUT, rel)) else None


def svg_source(key, pno, n):
    """Hand-redrawn SVG version of an embedded bitmap: figures/svg/<chapter>/<name>.svg is the editable
    source, figures/svgpdf/<chapter>/<name>.pdf the page printed from it (a build product, not kept in
    git: printed here with Inkscape when the build has not printed it yet, as the Makefile does),
    included at its natural size = the placement in the source."""
    rel = os.path.join("figures", "svgpdf", key, "p%03d_f%d.pdf" % (pno + 1, n))
    svg = os.path.join(FIGDIR, "svg", key, "p%03d_f%d.svg" % (pno + 1, n))
    if not os.path.exists(os.path.join(OUT, rel)) and os.path.exists(svg):
        print_svg(svg, os.path.join(OUT, rel))
    return rel if os.path.exists(os.path.join(OUT, rel)) else None


def print_svg(svg, pdf):
    """print an SVG figure to the PDF page the document includes (the Makefile / CMakeLists do the same)"""
    os.makedirs(os.path.dirname(pdf), exist_ok=True)
    subprocess.run([os.environ.get("INKSCAPE", "inkscape"), "--export-area-page", "--export-type=pdf",
                    "--export-filename=" + pdf, svg], check=True)
    if not os.path.isfile(pdf):    # Inkscape exits 0 when it cannot open or parse the SVG
        raise RuntimeError("Inkscape printed no PDF for " + svg)


def svg_fragment_source(key, pno, n):
    """SVG redraw of a clipped fragment (figures/svgpdf/<chapter>/<name>.pdf, same name as the fragment PDF
    would have; tools/tikz_redraw/svgbuild.py --fragment): when it exists it takes the place of the
    fragment and no fragment PDF is written.  Returns (path, width of its page in bp) like save_region()."""
    rel = svg_source(key, pno, n)
    if not rel:
        return None
    d = pymupdf.open(os.path.join(OUT, rel))
    w = d[0].rect.width
    d.close()
    return rel, w

def fig_wrap(texs, cap=None):
    out = ["\\begin{center}", "\\vspace{2pt}"]
    out += texs
    if cap:
        out.append("\\captionof{figure}{%s}" % cap)
    out.append("\\end{center}")
    return "\n".join(out)

def wspec_for(w):
    return "width=0.95\\textwidth" if w > 470 else "width=%.0fpt" % w

def cap_tex(cap_el):
    if cap_el.kind == "figcap":
        return "图%s %s" % (cap_el.num, esc(cap_el.title))
    return "表%s %s" % (cap_el.num, esc(cap_el.title))

# ------------------------------------------------------------ list rendering
def item_plain(it):
    parts = []
    if it.get("rest"):
        parts.append(it["rest"])
    if it.get("head"):
        parts.append(it["head"]["text"])
    for L in it["lines"]:
        parts.append(L["text"])
    s = ""
    for p in parts:
        s = join_para(s, p)
    return s

def item_text(it):
    texs, plains = [], []
    if it.get("rest"):
        texs.append(esc(map_bullet(it["rest"])))
        plains.append(it["rest"])
    if it.get("head"):
        texs.append(render_line(it["head"]))
        plains.append(it["head"]["text"])
    for L in it["lines"]:
        texs.append(render_line(L))
        plains.append(L["text"])
    return join_parts(texs, plains)

def render_items(its):
    enum = its[0]["enum"]
    out = []
    def rec(items, depth):
        env = "enumerate" if enum else "itemize"
        if depth == 0:
            if enum:
                firstnum = None
                for it in its:
                    if it.get("num"):
                        firstnum = int(it["num"])
                        break
                out.append("\\begin{enumerate}[label=\\arabic*.]")
                if firstnum and firstnum > 1:
                    out.append("\\setcounter{enumi}{%d}" % (firstnum - 1))
            else:
                out.append("\\begin{itemize}[leftmargin=1.8em,itemsep=1pt,parsep=0pt]")
        else:
            out.append("\\begin{%s}" % env)
        base = min(it["level"] for it in items)
        groups = []
        for it in items:
            if it["level"] == base or not groups:
                groups.append([it, []])
            else:
                groups[-1][1].append(it)
        for it, nested in groups:
            out.append("\\item %s" % item_text(it))
            if nested:
                rec(nested, depth + 1)
        out.append("\\end{%s}" % env)
    rec(its, 0)
    return "\n".join(out)

# ------------------------------------------------------------ page rendering
def render_page(page, doc, key, pno, stats):
    is_app = key in IS_APP
    tabs = get_tables(page)
    tabrects = [pymupdf.Rect(t.bbox) for t in tabs]
    chars = page_chars(page)
    imgs = get_imgs(page, tabrects)
    draws = get_draws(page)
    tabext = [pymupdf.Rect(r.x0 - 3, r.y0 - 3, r.x1 + 3, r.y1 + 3) for r in tabrects]
    def in_tab(y0, y1, x0, x1):
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        return any(r.x0 <= cx <= r.x1 and r.y0 <= cy <= r.y1 for r in tabext)
    nodes = build_nodes(page, tabrects, tabs, imgs, is_app, draws)
    flow = group_flow(nodes)
    figcounter = [0]
    out = []
    region = []
    cur_items = []
    cur_para = None
    cur_para_y1 = None
    region_top = 55.0
    # body-text lines that must not survive inside crop images (they are
    # already emitted as text and would otherwise render twice)
    para_lines = [e.L for e in nodes
                  if e.kind in ("para", "liststart", "math") and e.L]

    def redact_lines(rect):
        return [Q for Q in para_lines
                if Q["x0"] < rect.x1 - 2 and Q["x1"] > rect.x0 + 2
                and Q["y0"] < rect.y1 - 2 and Q["y1"] > rect.y0 + 2]

    def flush_items():
        nonlocal cur_items
        if cur_items:
            out.append((cur_items[0]["y"], render_items(cur_items)))
        cur_items = []

    def flush_para():
        nonlocal cur_para, cur_para_y1
        if cur_para:
            out.append((cur_para[0]["y0"], render_paras(cur_para)))
        cur_para = None
        cur_para_y1 = None

    def flush_region(bottom_y, cap_el=None):
        nonlocal region, region_top
        top = region_top
        rnodes = sorted(region, key=lambda e: e.y)
        region = []
        region_top = bottom_y
        dsel = [d for d in draws if d[1] > top + 2 and d[0] < bottom_y - 2
                and not in_tab(d[0], d[1], d[2], d[3])]
        if os.environ.get("CUB_DBG"):
            print("REGION p%d top=%.1f bottom=%.1f nodes=%s dsel=%s" % (
                pno + 1, top, bottom_y,
                [(e.kind, round(e.y, 1)) for e in rnodes],
                [(round(d[0], 1), round(d[1], 1), round(d[2], 1), round(d[3], 1), round(d[4], 1)) for d in dsel]),
                flush=True)
        def same_grid(e, cl):
            # field labels of one bit-field diagram: cells side by side or
            # in directly adjacent rows belong to one figure
            c1 = getattr(e, "cell", None)
            if c1 is None:
                return False
            for q in cl:
                c0 = getattr(q, "cell", None)
                if c0 is None:
                    continue
                ox = min(c0.x1, c1.x1) - max(c0.x0, c1.x0)
                gap = max(c0.y0, c1.y0) - min(c0.y1, c1.y1)
                if ox >= 0.5 * min(c0.width, c1.width) and gap <= 20:
                    return True
            return False
        clusters = []
        for e in rnodes:
            if clusters and (e.y - clusters[-1][-1].y <= 35
                             or same_grid(e, clusters[-1])):
                clusters[-1].append(e)
            else:
                clusters.append([e])
        draw_clusters = []
        if not clusters and dsel:
            tot_a = sum(d[4] for d in dsel)
            if len(dsel) >= 2 and tot_a > 3000:
                draw_clusters.append((min(d[0] for d in dsel), max(d[1] for d in dsel),
                                      min(d[2] for d in dsel), max(d[3] for d in dsel)))
        last = len(clusters) - 1
        for ci, cl in enumerate(clusters):
            imgs_in = [e for e in cl if e.kind == "img"]
            mats_in = [e for e in cl if e.kind == "mat"]
            if imgs_in:
                pass
            elif mats_in and all(getattr(e, "hdr", False) for e in mats_in):
                continue  # table-header fragment; the real table repeats it
            want_cap = (cap_el is not None and ci == last)
            minx = min((e.L["x0"] if e.kind == "mat" else e.im["r"].x0) for e in cl)
            maxx = max((e.L["x1"] if e.kind == "mat" else e.im["r"].x1) for e in cl)
            miny = min((e.L["y0"] if e.kind == "mat" else e.im["r"].y0) for e in cl)
            maxy = max((e.L["y1"] if e.kind == "mat" else e.im["r"].y1) for e in cl)
            if len(imgs_in) == 1 and not mats_in and imgs_in[0].im["r"].height >= 40:
                im = imgs_in[0].im
                figcounter[0] += 1
                svg = svg_source(key, pno, figcounter[0] - 1)
                tikz = None if svg else tikz_source(key, pno, figcounter[0] - 1)
                if svg:
                    stats["fig_svg"] = stats.get("fig_svg", 0) + 1
                    body = "\\includegraphics{%s}" % svg
                elif tikz:
                    stats["fig_tikz"] = stats.get("fig_tikz", 0) + 1
                    body = "\\input{%s}" % tikz
                if svg or tikz:
                    if im["r"].width > 470:
                        body = "\\resizebox{0.95\\textwidth}{!}{%s}" % body
                    cap = cap_tex(cap_el) if want_cap else None
                    if want_cap:
                        cap_el = None
                    out.append((imgs_in[0].y, fig_wrap([body], cap)))
                    continue
                path = save_raster(doc, im, key, pno, figcounter[0] - 1, stats)
                if path is None:
                    continue
                cap = cap_tex(cap_el) if want_cap else None
                if want_cap:
                    cap_el = None
                out.append((imgs_in[0].y,
                            fig_wrap(["\\includegraphics[%s]{%s}" %
                                      (wspec_for(im["r"].width), path)], cap)))
                continue
            ov = [d for d in draws if d[1] >= miny - 5 and d[0] <= maxy + 5
                  and not in_tab(d[0], d[1], d[2], d[3])]
            wide = (maxx - minx) > 350
            if ov and (max(d[3] for d in ov) - min(d[2] for d in ov)) > 350:
                wide = True
            if wide:
                y0c, y1c = miny - 3, maxy + 3
                if ov:
                    y0c = min(y0c, min(d[0] for d in ov))
                    y1c = max(y1c, max(d[1] for d in ov))
                rect = pymupdf.Rect(50, max(55, y0c), 545, min(788, y1c))
            else:
                rect = pymupdf.Rect(max(50, minx - 5), miny - 4, min(545, maxx + 5), maxy + 4)
            cells = [e.cell for e in cl if getattr(e, "cell", None) is not None]
            if cells:
                # the frame of the diagram the field labels belong to
                rect = pymupdf.Rect(
                    max(50, min(rect.x0, min(c.x0 for c in cells) - 0.5)),
                    max(55, min(rect.y0, min(c.y0 for c in cells) - 0.5)),
                    min(545, max(rect.x1, max(c.x1 for c in cells) + 0.5)),
                    min(788, max(rect.y1, max(c.y1 for c in cells) + 0.5)))
            if rect.height < 8:
                continue
            # text that this crop would render a second time (never
            # clipped out of it): reported, it means a misclassified label
            for e in nodes:
                Q = getattr(e, "L", None)
                if e.kind in ("disp", "minicap", "code") and Q is not None:
                    if min(Q["x1"], rect.x1) - max(Q["x0"], rect.x0) > 2 and \
                            min(Q["y1"], rect.y1) - max(Q["y0"], rect.y0) > 2:
                        stats.setdefault("text_in_fig", []).append(
                            [pno + 1, e.kind, Q["text"][:24],
                             [round(v, 1) for v in rect]])
            figcounter[0] += 1
            svgf = svg_fragment_source(key, pno, figcounter[0] - 1)
            if svgf:
                path, eff_w = svgf
                stats["fig_svg"] = stats.get("fig_svg", 0) + 1
            else:
                path, eff_w = save_region(page, key, pno, figcounter[0] - 1,
                                          rect, stats, redact=redact_lines(rect))
            if path is None:
                continue        # nothing left once the body lines are clipped out
            cap = cap_tex(cap_el) if want_cap else None
            if want_cap:
                cap_el = None
            out.append((miny, fig_wrap(["\\includegraphics[%s]{%s}" %
                                        (wspec_for(eff_w or rect.width), path)],
                                       cap)))
        for (dy0, dy1, dx0, dx1) in draw_clusters:
            rect = pymupdf.Rect(max(50, dx0 - 3), max(55, dy0 - 3),
                                min(545, dx1 + 3), min(788, dy1 + 3))
            if rect.height < 25:
                continue
            figcounter[0] += 1
            svgf = svg_fragment_source(key, pno, figcounter[0] - 1)
            if svgf:
                path, eff_w = svgf
                stats["fig_svg"] = stats.get("fig_svg", 0) + 1
            else:
                path, eff_w = save_region(page, key, pno, figcounter[0] - 1,
                                          rect, stats, redact=redact_lines(rect))
            if path is None:
                continue
            cap = cap_tex(cap_el) if cap_el is not None else None
            if cap_el is not None:
                cap_el = None
            out.append((dy0, fig_wrap(["\\includegraphics[%s]{%s}" %
                                       (wspec_for(eff_w or rect.width), path)],
                                      cap)))
        if cap_el is not None:
            out.append((bottom_y - 14, "\\begin{center}\\small %s\\end{center}" % cap_tex(cap_el)))

    for (kind, payload) in flow:
        if kind in ("mat", "img"):
            flush_items()
            flush_para()
            region.append(payload)
            continue
        if kind == "list":
            flush_para()
            if cur_items and cur_items[0]["enum"] != payload["enum"]:
                flush_items()
            flush_region(payload["y"], None)
            cur_items.append(payload)
            continue
        if kind == "para":
            flush_items()
            cont = False
            if cur_para and cur_para_y1 is not None and \
                    abs(payload.y - cur_para[-1]["y0"]) < 3:
                # fragment of the same printed row: always continuation
                cont = True
            elif cur_para and cur_para_y1 is not None and 0 <= payload.y - cur_para_y1 <= 27:
                if payload.x <= 62:
                    cont = True
                elif 96 <= payload.x <= 104 and (
                        any(96 <= Q["x0"] <= 104 for Q in cur_para)
                        or 74 <= cur_para[-1]["x0"] <= 82):
                    cont = True
                elif 152 <= payload.x <= 164 and (
                        any(152 <= Q["x0"] <= 164 for Q in cur_para)
                        or 130 <= cur_para[-1]["x0"] <= 146):
                    cont = True
                elif payload.x < 170 and cur_para:
                    last = cur_para[-1]["text"].rstrip()
                    if last and last[-1] not in "\u3002\uff1b\uff1a\uff01\uff1f":
                        cont = True
            if cont:
                cur_para.append(payload.L)
                cur_para_y1 = payload.y1
                continue
            flush_para()
            flush_region(payload.y, None)
            cur_para = [payload.L]
            cur_para_y1 = payload.y1
            continue
        if kind == "math":
            flush_items()
            flush_para()
            flush_region(payload.y, None)
            stats.setdefault("math", []).append([pno + 1, payload.plain])
            body = payload.tex
            if getattr(payload, "color", 0):
                body = "\\color{%s}\n%s" % (color_name(payload.color), body)
            out.append((payload.y, "\\begin{equation*}\n%s\n\\end{equation*}" % body))
            region_top = payload.y1
            continue
        if kind == "minicap":
            flush_items()
            flush_para()
            flush_region(payload.y, None)
            out.append((payload.y, "\\begin{center}\\small %s\\end{center}"
                        % esc(payload.title)))
            continue
        if kind == "disp":
            flush_items()
            flush_para()
            flush_region(payload.y, None)
            cx0 = (payload.L["x0"] + payload.L["x1"]) / 2
            if abs(cx0 - 297.5) < 60 and len(payload.text) <= 60:
                out.append((payload.y, "\\begin{center}%s\\end{center}"
                            % esc(payload.text)))
            else:
                out.append((payload.y, esc(payload.text)))
            continue
        if kind == "code":
            flush_items()
            flush_para()
            flush_region(payload.y, None)
            # cluster the source x0 values into indent levels (>=8pt apart
            # starts a new level) so the listing keeps its structure
            xs = sorted({round(x, 1) for x, _ in payload.lines})
            lvl, cur, prev = {}, 0, None
            for v in xs:
                if prev is not None and v - prev > 8:
                    cur += 1
                lvl[v] = cur
                prev = v
            body = "\n".join("  " * lvl[round(x, 1)] + t for x, t in payload.lines)
            out.append((payload.y0, "\\begin{verbatim}\n%s\n\\end{verbatim}" % body))
            region_top = payload.y1
            continue
        # hard boundary: heading / figcap / tabcap / table
        flush_items()
        flush_para()
        cap_el = payload if kind == "figcap" else None
        flush_region(payload.y, cap_el)
        if kind == "heading":
            out.append((payload.y, "%s{%s}" % (HEADCMD[payload.level], esc(payload.title))))
        elif kind == "tabcap":
            out.append((payload.y, ("tabcap", payload)))
        elif kind == "table":
            t = payload.t
            gridcap = None
            for (yy, pp) in reversed(out):
                if isinstance(pp, tuple) and pp[0] == "tabcap":
                    if 0 <= t.bbox[1] - yy <= 16:
                        gridcap = cap_tex(pp[1])
                    break
            if gridcap:
                for i in range(len(out) - 1, -1, -1):
                    if isinstance(out[i][1], tuple) and out[i][1][0] == "tabcap":
                        out.pop(i)
                        break
            out.append((t.bbox[1], render_table(t, chars, gridcap)))
            region_top = t.bbox[3]
        # figcap boundary itself emits nothing (caption handled in flush_region)
    flush_items()
    flush_para()
    flush_region(788.0, None)
    out.sort(key=lambda z: z[0])
    res = []
    for (y, p) in out:
        if isinstance(p, tuple) and p[0] == "tabcap":
            cap = cap_tex(p[1])
            res.append("\\begin{center}\\small %s\\end{center}%%\n"
                       "\\addcontentsline{lot}{table}{%s}" % (cap, cap))
        elif isinstance(p, str):
            res.append(p)
    return "\n\n".join(res)

# --------------------------------------------------------------- chapters
doc = None

def convert_chapter(key, start, end, stats):
    pages_tex = []
    for pno in range(start - 1, end):
        page = doc[pno]
        pages_tex.append(render_page(page, doc, key, pno, stats))
    return "\n\n".join(pages_tex)

def convert_front():
    os.makedirs(os.path.join(OUT, "front"), exist_ok=True)
    cover = "\\begin{titlepage}\n\\centering\n"
    cover += "\\vspace*{110pt}\n"
    cover += "{\\fontsize{26}{32}\\selectfont\\bfseries 灵衢®基础规范}\\\\[40pt]\n"
    cover += "{\\large 文档版本：2.0.12.1}\\\\[12pt]\n"
    cover += "{\\large 发布日期：2026年9月}\n"
    cover += "\\vfill\n\\end{titlepage}\n"
    with open(os.path.join(OUT, "front", "cover.tex"), "w") as f:
        f.write(cover)
    # copyright (p2)
    page = doc[1]
    lines = page_visual_lines(page)
    out = ["% auto-generated from p2\n", "\\begingroup\\small\n"]
    for L in sorted(lines, key=lambda L: (L["y0"], L["x0"])):
        if L["y0"] < 52 or L["y0"] > 788 or not L["text"]:
            continue
        out.append("%s\n" % render_line(L))
    out.append("\\endgroup\n")
    with open(os.path.join(OUT, "front", "copyright.tex"), "w") as f:
        f.write("\n".join(out))
    # revision history (p11-12)
    page = doc[10]
    tabs = get_tables(page)
    t = tabs[0] if tabs else None
    chars = page_chars(page)
    grid, _spans = table_grid(t, chars) if t else ([], [])
    # p12 continuation
    page12 = doc[11]
    tabs12 = get_tables(page12)
    nodes12 = build_nodes(page12, [pymupdf.Rect(t2.bbox) for t2 in tabs12],
                          tabs12, get_imgs(page12, [pymupdf.Rect(t2.bbox) for t2 in tabs12]),
                          False)
    flow12 = group_flow(nodes12)
    extra = []
    for (kind, payload) in flow12:
        if kind == "list":
            extra.append(("bul", item_plain(payload)))
        elif kind == "para":
            extra.append(("runs", line_runs(payload.L)))
    if grid and grid[-1]:
        lastrow = grid[-1]
        ci = len(lastrow) - 1
        base = lastrow[ci] if ci < len(lastrow) else None
        if base is None:
            base = []
            lastrow[ci] = base
        for (k, v) in extra:
            if k == "bul":
                base.append([("\u2022 " + v, 0, False)])
            else:
                base.append(v)
    spec, _specs, _natw = colspec_for(grid) if grid else ([], [], [])
    while len(spec) < 3:
        spec.append("p{2cm}")
    def cell(r, c):
        if not grid or r >= len(grid) or c >= len(grid[r]):
            return ""
        cell_ = grid[r][c]
        pcol = spec[c].startswith(">") if c < len(spec) else True
        return render_cell(cell_, pcol)
    hdr = lambda r: " & ".join(cell(r, c) for c in range(3)) + " \\\\"
    out = ["\\chapter*{修订历史}", "", "\\begin{longtable}{|@{}%s@{}|}" % "|".join(spec),
           "\\hline", hdr(0), "\\hline", "\\endfirsthead",
           "\\multicolumn{3}{l}{\\small 续表} \\\\", "\\hline", hdr(0), "\\hline",
           "\\endhead"]
    for ri in range(1, len(grid)):
        out.append(hdr(ri))
        out.append("\\hline")
    out.append("\\end{longtable}")
    with open(os.path.join(OUT, "front", "revision.tex"), "w") as f:
        f.write("\n".join(out) + "\n")

FIG_REF = re.compile(r"(?:\\includegraphics(?:\[[^\]]*\])?|\\input)\{(figures/[^}\s]+)\}")

def clean_orphans():
    """Remove figure files that no chapter / front-matter file references any more (a figure that
    became text, or whose bitmap was replaced by figures/tikz/...).  The redrawn figures under
    figures/tikz/ themselves are kept whatever the chapters say."""
    refs = set()
    for sub in ("chapters", "front"):
        d = os.path.join(OUT, sub)
        for fn in sorted(os.listdir(d)) if os.path.isdir(d) else []:
            if fn.endswith(".tex"):
                with open(os.path.join(d, fn), encoding="utf-8") as f:
                    refs.update(FIG_REF.findall(f.read()))
    with open(os.path.join(OUT, "main.tex"), encoding="utf-8") as f:
        refs.update(FIG_REF.findall(f.read()))
    removed = []
    for ch in sorted(os.listdir(FIGDIR)):
        if ch in ("tikz", "svg", "svgpdf"):   # redrawn figures are hand-made sources: never removed automatically
            continue
        d = os.path.join(FIGDIR, ch)
        if not os.path.isdir(d):
            continue
        for root, _, files in os.walk(d):
            for fn in files:
                if fn.startswith("."):
                    continue
                p = os.path.join(root, fn)
                rel = os.path.relpath(p, OUT)
                if rel not in refs:
                    os.remove(p)
                    removed.append(rel)
    return sorted(removed)

def main():
    global doc
    doc = pymupdf.open(SRC)
    only = sys.argv[1:]
    report = {}
    for i, (key, title, start) in enumerate(CH):
        if only and key not in only:
            continue
        end = CH[i + 1][2] - 1 if i + 1 < len(CH) else LAST_PAGE - 1
        stats = dict(fig_crop=0, fig_raster=0)
        print("converting %s pages %d-%d ..." % (key, start, end), flush=True)
        tex = convert_chapter(key, start, end, stats)
        os.makedirs(os.path.join(OUT, "chapters"), exist_ok=True)
        with open(os.path.join(OUT, "chapters", key + ".tex"), "w") as f:
            f.write("% auto-generated from UB-Base-Specification-2.1.0-zh-marked.pdf\n\n")
            f.write(tex + "\n")
        report[key] = dict(title=title, pages=[start, end], chars=len(tex), **stats)
        print("  %s done: %d chars, %s" % (key, len(tex), stats), flush=True)
    if "front" in only or not only:
        convert_front()
        report["front"] = "ok"
    os.makedirs(os.path.join(OUT, "front"), exist_ok=True)
    pre = color_preamble()
    if pre:      # a single-chapter run may meet no revision colour; keep the definitions of the full run
        with open(os.path.join(OUT, "front", "colors.tex"), "w") as f:
            f.write(pre + "\n")
    orphans = clean_orphans()
    report["orphans_removed"] = orphans
    for rel in orphans:
        print("  removed orphan %s" % rel)
    json.dump(report, open("/tmp/convert_report.json", "w"), ensure_ascii=False, indent=1)
    print("DONE")

if __name__ == "__main__":
    main()
