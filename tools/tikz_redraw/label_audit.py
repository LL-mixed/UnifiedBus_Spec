"""label_audit.py <repo> : spelling audit of the text labels of the installed TikZ figures.

Every label of figures/tikz/<chapter>/*.tex is tokenized; tokens that are neither in the document's own text
(chapters/*.tex, front/*.tex), nor in the English word list, nor hex numbers are listed with their figure.
Those are the candidates for misread glyphs: check them against the source bitmap before trusting a figure."""
import glob
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import tikzbuild as T       # noqa: E402

repo = sys.argv[1] if len(sys.argv) > 1 else "/Volumes/repos/docs/ub_spec2.1"
NODE = re.compile(r"\\node\[[^\]]*\]\s*at\s*\([^)]*\)\s*\{((?:[^{}]|(?:\{[^{}]*\}))*)\}")
files = sorted(glob.glob(os.path.join(repo, "figures", "tikz", "*", "*.tex")))
unknown, total, labels = {}, 0, 0
for fn in files:
    name = "/".join(os.path.relpath(fn, repo).split(os.sep)[2:])[:-4]
    for m in NODE.finditer(open(fn, encoding="utf-8").read()):
        text = m.group(1)
        text = re.sub(r"\\textcolor\{[^}]*\}", "", text)
        labels += 1
        for tk in T._unknown_tokens(text.replace("\\_", "_").replace("\\&", "&")):
            total += 1
            unknown.setdefault(tk, []).append(name)
print("LABEL_AUDIT figures=%d labels=%d unknown_tokens=%d" % (len(files), labels, total))
for tk, where in sorted(unknown.items()):
    print("  %-22r %s" % (tk, " ".join(sorted(set(where)))))
