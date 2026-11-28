"""install_tikz.py <repo> <ch>/<name>... : copy verified TikZ figures into the repository.

Source: /tmp/svgpilot/fkwork/<name>/<name>.tex (the pipeline's output), target
<repo>/figures/tikz/<ch>/<name>.tex.  The figure gets a header with the verification numbers
taken from the pipeline's own records (fkwork/<name>/<name>_nodes.json is re-measured here)."""
import json
import os
import re
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # the tools live next to this file
import tikzbuild as T       # noqa: E402

WORK = "/tmp/svgpilot/fkwork"


def measure(png):
    """re-run the pipeline on the bitmap: (ok, ink IoU, n labels, min label IoU, font family)"""
    fig, nodes, rep, ok = T.process(png, verbose=False)
    li = [r["iou"] for r in rep["labels"]]
    fams = set()
    for n in nodes:
        m = re.search(r"IfFontExistsTF\{([^}]*)\}", n.get("setup") or "")
        fams.add(m.group(1) if m else re.sub(r"\\figfontH[a-z]+", "", n.get("famname") or "\\sffamily") or "\\sffamily")
    return ok, rep["ink"]["iou"], len(li), (min(li) if li else 1.0), sorted(fams)


def main():
    repo = sys.argv[1]
    for name in sys.argv[2:]:
        ch, base = name.split("/")
        png = os.path.join(repo, "figures", ch, base + ".png")
        if not os.path.exists(png):                        # already replaced earlier: take the committed bitmap
            raise SystemExit("bitmap missing (restore it first): %s" % png)
        ok, ink, nlab, minlab, fams = measure(png)
        if not ok:
            raise SystemExit("NOT verified, not installed: %s" % name)
        src = os.path.join(WORK, base, base + ".tex")
        head = [
            "%% 图 %s/%s 的 TikZ 重绘。坐标 = 源位图像素 (x 向右, y 经 -y 向下), 单位见 tikzpicture 选项。" % (ch, base),
            "%% 与源位图逐像素核对: 图形墨迹 IoU %.3f; 文字 %d 处, 最小 IoU %.2f; 字体 %s。" % (
                ink, nlab, minlab, ", ".join(fams) or "-"),
        ]
        dst = os.path.join(repo, "figures", "tikz", ch, base + ".tex")
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(src, encoding="utf-8") as f:
            body = f.read()
        with open(dst, "w", encoding="utf-8") as f:
            f.write("\n".join(head) + "\n" + body)
        print("installed figures/tikz/%s/%s.tex  ink IoU %.3f, labels %d (min %.2f), %s" % (
            ch, base, ink, nlab, minlab, ", ".join(fams)))


if __name__ == "__main__":
    main()
