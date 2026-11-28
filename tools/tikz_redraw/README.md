# 位图插图 → TikZ 重绘工具（实验性）

源 PDF 里有一部分插图本身是内嵌的 JPEG 位图（`figures/<章>/pNNN_fM.png`，没有矢量数据可提取）。
本目录的脚本把这类位图**重绘为 TikZ**：线条、箭头、虚线、填充块还原为矢量路径，图内文字还原为真文本，
并与源位图逐像素核对。`convert_ub.py` 只做一件事：如果 `figures/tikz/<章>/pNNN_fM.tex` 存在，
该位图就用这个 TikZ 图源（`\input`），不再写 PNG。**本目录的脚本不参与文档构建。**

TikZ 图源是普通文本，可直接编辑：坐标 = 源位图像素（x 向右，y 取负向下），单位在 `tikzpicture`
选项里（1 px = N pt，N = 该图在源 PDF 中的放置尺寸 ÷ 像素宽）。文件头的注释记录来源与核对数字。

## 流程

| 步骤 | 命令 | 说明 |
|---|---|---|
| 重绘并核对 | `python tikzbuild.py [-q] <png...>` | 分解图形 + 文字标定（用系统字体的渲染探针做字形匹配，OCR 文本按字形和文档词汇修正错字/空格）+ XeLaTeX 编译 + 与源位图比较，给出 `RESULT: OK/REVIEW` |
| 批处理 | `python pbatch.py <out> <进程数> <png...>` | 并行跑上一步（`-q` 式每图一行摘要） |
| 入库 | `python install_tikz.py <repo> <章>/<name>...` | 只在核对通过（`OK`）时把图源写入 `figures/tikz/` |
| 重新入库 | `python reinstall.py <repo> <清单> [进程数]` | 对清单（每行 `章/name`）逐张重跑：PNG 不在工作树时先从 git 取回；未通过的图删除其 TikZ 源（该图保留 PNG） |
| 拼写审计 | `python label_audit.py <repo>` | 汇总所有已入库图源里的文字，列出既不是文档词汇、也不是英文词/十六进制数的词（`unusual words` 需要人工看一眼） |
| 对照册 | `python make_compare.py <repo> <out.pdf> <章>/<name>...` | 生成“源位图 vs TikZ”对照 PDF（同尺寸并排 + 3 倍局部） |
| 构建后核对 | `python tikz_check.py <new main.pdf> <old main.pdf> <repo>` | 核对 main.pdf 中每张 TikZ 图：位置和尺寸与原位图一致、文字可检索、渲染与独立渲染一致、字体已嵌入 |

## 核对判据（`tikzbuild.py`）

- 图形：全色墨迹（排除文字区域）与源位图的 1 像素容差 IoU ≥ 0.98；模糊后的颜色误差面积 ≤ 2.5%；
  填充层（厚度 > 3.5 px）IoU ≥ 0.85。
- 文字：每处标签与源位图的 1 像素容差 IoU ≥ 0.80（6 pt 以下的小字 2 像素容差 IoU ≥ 0.86），
  且高度比在 [0.85, 1.18]、宽度比在 [0.80, 1.25]、墨量比在 [0.70, 1.30]。
- 拼写：标签文字由文档自身的词汇（`chapters/*.tex`）、英文词、十六进制数或“已知词 + 1–2 位索引数字”构成；
  出现其它词且存在词汇修正时判 `REVIEW`（`misspelled`），没有候选修正的列为 `unusual words`。
- 任一项不满足即 `REVIEW`，不入库（该图保留 PNG）。

## 依赖与已知限制

- Python 3：PyMuPDF、numpy、opencv-python-headless、scipy、fontTools；XeLaTeX + `tikz`；
  macOS（Vision OCR，`swiftc ocr.swift -o ocr` 编译；图内文字使用系统字体 Arial / Helvetica 等，
  字体缺失时图源会回退到文档的无衬线字体族）。
- 脚本中的工作目录（`/tmp/svgpilot/...`）与 OCR 可执行文件路径是写死的常量，移植时需要修改。
- 源位图里字体与可用系统字体不一致时，文字的逐像素 IoU 天然偏低（常见 0.6–0.8），
  这类图目前无法通过核对而保留 PNG；源图文字本身已退化（被拉伸/阈值化的低分辨率点阵）的图同样如此。
- 每张图的工作文件在共享的 `/tmp/svgpilot/fkwork/<name>/` 里：**不要同时对同一张图跑两个管线进程**；
  从 git 取回 PNG 用一次 `git checkout`（并行取回会撞 `.git/index.lock`）。
