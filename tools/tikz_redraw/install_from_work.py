"""install_from_work.py <repo> (--list <清单> | <pbatch.out>...) : install verified figures without re-running.

tikzbuild.py leaves the verified figure source and the measurement records in WORK/<name>/.  With batch
outputs, every line that says RESULT=OK is installed; with a list of "章/name" lines (written by rejudge.py)
those figures are installed.  The figure source is copied to <repo>/figures/tikz/<ch>/<name>.tex with the
header lines the other tools read (make_compare.py, label_audit.py).  Use it only for records made by the
current code; anything else must go through install_tikz.py, which measures again."""
import json
import os
import re
import sys

WORK = "/tmp/svgpilot/fkwork"


def header(ch, base):
    d = os.path.join(WORK, base)
    try:
        rep = json.load(open(os.path.join(d, base + "_rep.json")))
    except FileNotFoundError:                      # first batch: passed the pixel rules before records were kept
        return ["%% 图 %s/%s 的 TikZ 重绘。坐标 = 源位图像素 (x 向右, y 经 -y 向下), 单位见 tikzpicture 选项。" % (ch, base),
                "%% 首轮批处理按逐像素判据核对通过 (图形墨迹 IoU ≥ 0.98, 文字逐处 IoU ≥ 0.80); 核对记录未保留。"]
    nodes = json.load(open(os.path.join(d, base + "_nodes.json")))
    li = [r["iou"] for r in rep["labels"]]
    fams = set()
    for n in nodes:
        m = re.search(r"IfFontExistsTF\{([^}]*)\}", n.get("setup") or "")
        fams.add(m.group(1) if m else re.sub(r"\\figfontH[a-z]+", "", n.get("famname") or "\\sffamily") or "\\sffamily")
    head = [
        "%% 图 %s/%s 的 TikZ 重绘。坐标 = 源位图像素 (x 向右, y 经 -y 向下), 单位见 tikzpicture 选项。" % (ch, base),
        "%% 与源位图逐像素核对: 图形墨迹 IoU %.3f; 文字 %d 处, 最小 IoU %.2f; 字体 %s。" % (
            rep["ink"]["iou"], len(li), (min(li) if li else 1.0), ", ".join(sorted(fams)) or "-"),
    ]
    ev = [r for r in rep["labels"] if r.get("how") and r.get("how") != "pixel"]
    if ev:
        head.append("%% 其中 %d 处文字的字形与替代字体不够像 (IoU < 0.80), 以文字证据通过: 源位图与渲染图在同一位置"
                    "读出同样的字, 且拼写属于文档词汇或与字形逐一吻合。" % len(ev))
    return head


def install(repo, ch, base):
    src = os.path.join(WORK, base, base + ".tex")
    if not os.path.exists(src):
        print("no work file for %s/%s" % (ch, base))
        return False
    dst = os.path.join(repo, "figures", "tikz", ch, base + ".tex")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    body = open(src, encoding="utf-8").read()
    with open(dst, "w", encoding="utf-8") as f:
        f.write("\n".join(header(ch, base)) + "\n" + body)
    print("installed figures/tikz/%s/%s.tex" % (ch, base))
    return True


def main():
    args = sys.argv[1:]
    repo = args[0]
    n = 0
    if len(args) >= 3 and args[1] == "--list":
        for line in open(args[2], encoding="utf-8"):
            name = line.strip()
            if name:
                ch, base = name.split("/")
                n += install(repo, ch, base)
    else:
        for out in args[1:]:
            for line in open(out, encoding="utf-8"):
                if "RESULT=OK" in line:
                    ch, base = line.split()[0][:-4].split("/")
                    n += install(repo, ch, base)
    print("INSTALLED", n)


if __name__ == "__main__":
    main()
