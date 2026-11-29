"""label_audit.py <repo> : spelling audit of the text labels of the installed figures (SVG, TikZ) and tables.

Every label of figures/svg/<chapter>/*.svg (the <text> elements) and of figures/tikz/<chapter>/*.tex (the nodes of
a TikZ figure, or the "%% texts:" line of a table file) is tokenized; tokens that are neither in the document's own text (chapters/*.tex, front/*.tex), nor
in the English word list, nor hex numbers are listed with their figure.  Those are the candidates for misread
glyphs: check them against the source bitmap before trusting a figure.

In tables the short field names (letters followed by one or two digits, e.g. S7, F0) are checked by the table
tools themselves (glyph templates, agreement of equal glyphs, re-reading the render) and are not listed here."""
import glob
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tikzbuild as T       # noqa: E402

repo = sys.argv[1] if len(sys.argv) > 1 else "/Volumes/repos/docs/ub_spec2.1"
NODE = re.compile(r"\\node\[[^\]]*\]\s*at\s*\([^)]*\)\s*\{((?:[^{}]|(?:\{[^{}]*\}))*)\}")
TEXT = re.compile(r"<text\b[^>]*>([^<]*)</text>")
TEXTS = "%% texts:"
FIELD = re.compile(r"[A-Za-z]+[0-9]{1,2}")
files = sorted(glob.glob(os.path.join(repo, "figures", "tikz", "*", "*.tex")) + glob.glob(os.path.join(repo, "figures", "svg", "*", "*.svg")))
unknown, total, labels, tables = {}, 0, 0, 0


def plain(text):
    return text.replace("\\_", "_").replace("\\&", "&").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"').replace("&apos;", "'")


for fn in files:
    name = "/".join(os.path.relpath(fn, repo).split(os.sep)[2:])[:-4]
    src = open(fn, encoding="utf-8").read()
    fig = []                                     # (text, is_table)
    fig += [(re.sub(r"\\textcolor\{[^}]*\}", "", m.group(1)), False) for m in NODE.finditer(src)]
    fig += [(m.group(1), False) for m in TEXT.finditer(src)]
    for ln in src.splitlines():
        if ln.startswith(TEXTS):
            fig += [(t.strip(), True) for t in ln[len(TEXTS):].split("|")]
            tables += 1
    for text, is_table in fig:
        labels += 1
        for tk in T._unknown_tokens(plain(text)):
            if is_table and (len(tk) <= 3 or FIELD.fullmatch(tk)):
                continue
            total += 1
            unknown.setdefault(tk, []).append(name)
print("LABEL_AUDIT figures=%d (svg=%d, tables=%d) labels=%d unknown_tokens=%d" % (
    len(files), sum(1 for f in files if f.endswith(".svg")), tables, labels, total))
for tk, where in sorted(unknown.items()):
    print("  %-22r %s" % (tk, " ".join(sorted(set(where)))))
