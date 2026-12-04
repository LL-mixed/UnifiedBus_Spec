"""make_compare.py <repo> <out.pdf> <ch>/<name>... : side-by-side "original bitmap vs vector redraw" PDF.

The redrawn figure is figures/svg/<ch>/<name>.svg if that exists (placed in the document through its printed
figures/svgpdf/<ch>/<name>.pdf), else figures/tikz/<ch>/<name>.tex.  The original bitmap is taken from git HEAD
(the conversion deletes the PNG it replaces).  Every figure gets a page: caption + file, the two versions at the
same size, and a zoomed crop of the same region around the longest text label, so crispness and text quality can
be judged."""
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # the tools live next to this file
import common as C       # noqa: E402
import tikzbuild as T       # noqa: E402
import pymupdf       # noqa: E402

CMP = "/tmp/svgpilot/cmp"
CROP = os.path.join(CMP, "crop")      # cut-outs for the zoomed crops
GIT = ["git"]
HALF = 236.0          # pt, width of each half (minipage)
ZOOMH = 200.0         # pt, max height of the zoom crop
PAGE_HALF = 236.0
FIGURE_PREAMBLE = r"""\documentclass[oneside,a4paper]{ctexbook}
\usepackage{tikz,graphicx,array,multirow}
\usetikzlibrary{decorations.pathreplacing,patterns}
\usepackage[table]{xcolor}
"""


def plain(s):
    for _ in range(6):
        s2 = re.sub(r"\\(?:textcolor|textbf|textit|ensuremath|textrm)\{([^{}]*)\}", r"\1", s)
        if s2 == s:
            break
        s = s2
    s = re.sub(r"\\allowbreak\{\}", "", s)
    s = s.replace(r"\%", "%").replace(r"\&", "&").replace(r"\$", "$")
    s = re.sub(r"\\[a-zA-Z]+\s*", "", s)
    s = s.replace("{", "").replace("}", "")
    return " ".join(s.split())


def caption_of(repo, ch, name):
    tex = open(os.path.join(repo, "chapters", ch + ".tex"), encoding="utf-8").read()
    for m in re.finditer(r"figures/(?:tikz/|svgpdf/)?%s/%s\.(?:tex|png|pdf)" % (ch, name), tex):
        tail = tex[m.end():m.end() + 600]
        c = re.search(r"\\captionof\{figure\}\{(.*)", tail)
        if c:
            return plain(c.group(1).split("\n")[0])
    return ""


def is_svg(repo, ch, name):
    """the figure was redrawn as SVG (figures/svg), not as TikZ source"""
    return os.path.exists(os.path.join(repo, "figures", "svg", ch, name + ".svg"))


def source_of(repo, ch, name):
    """the editable source of a figure: the SVG or the TikZ/tabular source"""
    sub = "svg" if is_svg(repo, ch, name) else "tikz"
    return os.path.join(repo, "figures", sub, ch, name + (".svg" if sub == "svg" else ".tex"))


def is_table(repo, ch, name):
    """the file is a LaTeX table (gridtab.py), not a TikZ picture"""
    with open(source_of(repo, ch, name), encoding="utf-8") as f:
        return "table redrawn" in f.readline()


def header_metrics(repo, ch, name):
    with open(source_of(repo, ch, name), encoding="utf-8") as f:
        for _ in range(4):
            line = f.readline()
            m = re.search(r"IoU ([0-9.]+); 文字 (\d+) 处, 最小 IoU ([0-9.]+); 字体 (.*?)。", line)
            if m:
                return m.groups()
            m = re.search(r"整体墨迹 IoU ([0-9.]+); 文字 (\d+) 处 \((.*?)\); 字体 (.*?)。", line)
            if m:
                ink, n, how, fams = m.groups()              # tables: "位置 64/64, 重读 64/64" instead of one minimum
                return ink, n, how, fams
    return ("?", "?", "?", "?")


def unit_of_source(repo, ch, name):
    """TeX pt per source pixel, from the header line of the figure's source"""
    with open(source_of(repo, ch, name), encoding="utf-8") as f:
        for line in f:
            m = re.search(r"1 px = ([0-9.]+) pt", line)
            if m:
                return float(m.group(1))
    raise SystemExit("no unit header in %s" % source_of(repo, ch, name))


FRAG_ZOOM = 4.0          # pixels per bp when the source of a fragment figure is rasterised for the left column


def is_fragment(repo, ch, name):
    """the SVG is the composite canvas of a clipped fragment page (the fragment showed one embedded bitmap only)"""
    if not is_svg(repo, ch, name):
        return False
    with open(source_of(repo, ch, name), encoding="utf-8") as f:
        head = "".join(f.readline() for _ in range(3))  # <?xml …?> line first, the header comment second
        return "嵌套 <svg>" in head or "画布 = 片段页" in head


def fragment_source(repo, ch, name, orig):
    """the left column of a fragment figure: the replaced fragment page, taken from git and rasterised.  The
    canvas is the page in bp, so the pixel unit is FRAG_ZOOM pixels per bp."""
    if os.path.exists(orig) and os.path.getsize(orig) > 0:  # a failed run may leave an empty file behind
        return True
    old = os.path.join(CMP, "orig", "%s__%s_old.pdf" % (ch, name))
    if not os.path.exists(old):
        r = None
        for rev in ("HEAD", "ee0d7de", "187a197", "c061743"):   # last commits that still hold the fragments
            with open(old, "wb") as f:
                r = subprocess.run(GIT + ["-C", repo, "show", "%s:figures/%s/%s.pdf" % (rev, ch, name)], stdout=f, env=C.git_env())
            if r.returncode == 0 and os.path.getsize(old) > 0:
                break
        if r is None or r.returncode != 0:
            raise SystemExit("replaced fragment of %s/%s not found in git" % (ch, name))
    d = pymupdf.open(old)
    d[0].get_pixmap(matrix=pymupdf.Matrix(FRAG_ZOOM, FRAG_ZOOM), colorspace=pymupdf.csRGB).save(orig)
    d.close()
    return True


def render_tikz_source(path, name):
    """Compile the current TeX figure on its own canvas for the zoomed crop."""
    doc = os.path.join(CROP, name + "__current.tex")
    with open(doc, "w", encoding="utf-8") as out:
        out.write(FIGURE_PREAMBLE + r"""
\hoffset=-1in
\voffset=-1in
\begin{document}
\setbox0=\hbox{\input{%s}}
\shipout\vbox{\offinterlineskip
  \special{papersize=\the\wd0,\the\dimexpr\ht0+\dp0\relax}
  \box0}
\end{document}
""" % path)
    T.run_xelatex(doc, passes=1)
    return os.path.splitext(doc)[0] + ".pdf"


def main():
    repo, out = os.path.abspath(sys.argv[1]), sys.argv[2]
    names = sys.argv[3:]
    os.makedirs(os.path.join(CMP, "orig"), exist_ok=True)
    parts = [FIGURE_PREAMBLE + r"""
\usepackage[a4paper,left=40pt,right=40pt,top=45pt,bottom=45pt,headheight=14pt]{geometry}
\usepackage{fancyhdr}
\pagestyle{fancy}
\fancyhf{}
\renewcommand{\headrulewidth}{0pt}
\fancyfoot[C]{\small\thepage}
\newsavebox{\figboxa}
\newcommand{\hdr}[2]{{\small\textbf{#1}\hfill {\ttfamily\footnotesize #2}\par}}
\newcommand{\sub}[1]{{\footnotesize\colorbox{black!8}{#1}\par}}
\begin{document}
\section*{原图（PNG 位图）与矢量重绘对照}
每页一张图：上排两种版本按同一尺寸并排，下排是同一区域按自然尺寸 3 倍放大（取文字最多处）。
左列是源 PDF 里的内嵌位图，右列是由 convert 流程之外的工具重绘的矢量图（\verb|figures/svg/<章>/<名>.svg|，
或早期的 \verb|figures/tikz/<章>/<名>.tex|）：线条图是 SVG 或 TikZ，网格表是普通的 LaTeX 表格（\verb|tabular|），
图内文字都是真正的文本。
有逐像素统计的图会列出对应的核对数据。
\clearpage
"""]
    os.makedirs(CROP, exist_ok=True)
    for nm in names:
        ch, name = nm.split("/")
        orig = os.path.join(CMP, "orig", "%s__%s.png" % (ch, name))
        frag = is_fragment(repo, ch, name)
        if not os.path.exists(orig) and frag:
            fragment_source(repo, ch, name, orig)
        if not os.path.exists(orig):
            # the bitmap a figure replaces is deleted from the working tree; look for it in the current commit first,
            # then in the commits that hold the earlier batches
            for rev in ("HEAD", "d10fae1", "3c925d6", "96214e9", "7d889c4", "f11dc2c", "40c855d"):
                with open(orig, "wb") as f:
                    r = subprocess.run(GIT + ["-C", repo, "show", "%s:figures/%s/%s.png" % (rev, ch, name)], stdout=f, env=C.git_env())
                if r.returncode == 0 and os.path.getsize(orig) > 0:
                    break
            if r.returncode != 0:
                raise SystemExit("source bitmap of %s/%s not found in git" % (ch, name))
        u_src = unit_of_source(repo, ch, name)
        if frag:                                                  # the header's px is a bp; the raster has 4 per bp
            u_src /= FRAG_ZOOM
        fig = T.F.Fig(orig, unit_pt=u_src)
        natw, nath = fig.W * fig.unit, fig.H * fig.unit          # pt
        u = fig.unit
        # crop region around the longest label
        lab = max(fig.labels, key=lambda L: len(L["text"])) if fig.labels else None
        z = 3.0
        cw = min(fig.W, (HALF - 6.0) / (z * u * 72 / 72.27))
        chh = min(fig.H, ZOOMH / (z * u * 72 / 72.27))
        if lab:
            cx = (lab["tight"][0] + lab["tight"][2]) / 2.0
            cy = (lab["tight"][1] + lab["tight"][3]) / 2.0
        else:
            cx, cy = fig.W / 2.0, fig.H / 2.0
        x0 = max(0.0, min(fig.W - cw, cx - cw / 2.0))
        y0 = max(0.0, min(fig.H - chh, cy - chh / 2.0))
        x1, y1 = x0 + cw, y0 + chh
        cap = caption_of(repo, ch, name)
        ink, nl, ml, fams = header_metrics(repo, ch, name)
        svg = is_svg(repo, ch, name)
        fsrc = (os.path.join(repo, "figures/svgpdf/%s/%s.pdf") if svg else os.path.join(repo, "figures/tikz/%s/%s.tex")) % (ch, name)
        relsrc = ("figures/svg/%s/%s.svg" if svg else "figures/tikz/%s/%s.tex") % (ch, name)
        scale = (HALF - 6.0) / natw
        parts.append(r"\hdr{%s}{%s}" % (cap.replace("#", r"\#"), relsrc.replace("_", r"\_")))
        if ink != "?":
            parts.append(r"\noindent 核对: 图形墨迹 IoU %s; 文字 %s 处, %s; 字体 %s\par" % (ink, nl, ml, fams))
        parts.append(r"\vspace{2pt}")
        # a table file holds \par and \noindent: it goes in a \vbox wherever a box is wanted
        table = is_table(repo, ch, name)
        kind = ("SVG 重绘 (片段页)" if frag else "SVG 重绘") if svg else ("LaTeX 表格" if table else "TikZ 重绘")

        def body(mag):
            if svg:                                   # the printed SVG: an ordinary PDF page of the figure's size
                return r"\includegraphics[width=%.2fpt]{%s}" % (natw * mag, fsrc)
            inner = r"\input{%s}" % fsrc
            if table:                                   # the table source holds \par and \noindent: it goes in a \vbox
                return r"\resizebox{%.2fpt}{!}{\vbox{\hsize=%.3fpt\relax%s\par}}" % (natw * mag, natw, inner)
            return r"\resizebox{%.2fpt}{!}{%s}" % (natw * mag, inner)
        parts.append(r"\noindent\begin{minipage}[t]{%.1fpt}\centering\sub{%s}\includegraphics[width=%.1fpt]{%s}\end{minipage}\hfill"
                     % (HALF, ("原片段 PDF 页面 (%d×%d px @4 px/bp)" % (fig.W, fig.H)) if frag else ("源位图 (PNG, %d×%d px)" % (fig.W, fig.H)), natw * scale, orig))
        parts.append(r"\begin{minipage}[t]{%.1fpt}\centering\sub{%s (矢量, 文字为真文本)}%s\end{minipage}\par" % (HALF, kind, body(scale)))
        parts.append(r"\vspace{10pt}")
        # zoomed crops (same region, 3x natural size).  The crops are made outside TeX: a cut-out of the bitmap and
        # a clipped vector copy of the standalone document, so that no TeX-level clipping of a nested picture is
        # needed (a \clip around a tikzpicture placed in a node was not honoured: paths ran past the crop).
        ubp = u * 72.0 / 72.27                       # bp per source pixel
        bw, bh = (x1 - x0) * z * u, (y1 - y0) * z * u
        ix0, iy0, ix1, iy1 = int(round(x0)), int(round(y0)), int(round(x1)), int(round(y1))
        src_png = os.path.join(CROP, "%s__%s__src.png" % (ch, name))
        tikz_pdf = os.path.join(CROP, "%s__%s__tikz.pdf" % (ch, name))
        img = C.load_png(orig)
        pymupdf.Pixmap(pymupdf.csRGB, ix1 - ix0, iy1 - iy0, img[iy0:iy1, ix0:ix1].tobytes(), False).save(src_png)
        reg = pymupdf.Rect(ix0 * ubp, iy0 * ubp, ix1 * ubp, iy1 * ubp)
        sdoc = pymupdf.open(fsrc if svg else render_tikz_source(fsrc, ch + "__" + name))
        cdoc = pymupdf.open()
        pg = cdoc.new_page(width=reg.width, height=reg.height)
        pg.show_pdf_page(pg.rect, sdoc, 0, clip=reg)
        cdoc.save(tikz_pdf, garbage=3, deflate=True)
        cdoc.close()
        sdoc.close()
        parts.append(r"\noindent\begin{minipage}[t]{%.1fpt}\centering\sub{源位图局部 3×}" % HALF)
        parts.append(r"\includegraphics[width=%.2fpt]{%s}\end{minipage}\hfill" % (bw, src_png))
        parts.append(r"\begin{minipage}[t]{%.1fpt}\centering\sub{%s 局部 3×}" % (HALF, kind))
        parts.append(r"\includegraphics[width=%.2fpt]{%s}\end{minipage}\par" % (bw, tikz_pdf))
        parts.append(r"\clearpage")
    parts.append(r"\end{document}" + "\n")
    doc = os.path.join(CMP, "compare.tex")
    open(doc, "w", encoding="utf-8").write("\n".join(parts))
    T.run_xelatex(doc, passes=1)
    pdf = os.path.join(CMP, "compare.pdf")
    subprocess.run(["cp", pdf, out], check=True)
    d = T.pymupdf.open(out)
    print("written %s: %d pages (expected %d)" % (out, len(d), len(names) + 1))


if __name__ == "__main__":
    main()
