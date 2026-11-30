# 位图插图 → 矢量重绘工具（实验性）

源 PDF 里有一部分插图本身是内嵌的 JPEG 位图（`figures/<章>/pNNN_fM.png`，没有矢量数据可提取）。
本目录的脚本把这类位图重绘成可编辑的 LaTeX 源，并与源位图逐像素核对：

- **线条图**（波形图、框图、状态图）→ **TikZ**：线条、箭头、虚线、填充块还原为矢量路径，图内文字还原为真文本；
- **带完整格线的表格式位图**（位域表、包格式表）→ **普通的 LaTeX 表格**（`tabular` + `\cellcolor`）：
  列宽、行高、格线、底色按源位图还原，单元格内容就是可以直接修改的文字。
- **SVG**（目前是第 9 章的全部位图）：`svgbuild.py` 把同一套分解/文字标定的结果发射为 **SVG**（真文本，
  坐标 = 源位图像素），用 headless Google Chrome 打印成 PDF（`figures/svgpdf/`，字体子集嵌入）后与源位图
  逐像素核对；已入库的 TikZ 图可以用 `--from-tikz` 原样转成 SVG（不重新标定文字）。
  核对时源位图里 JPEG 振铃造成的近白像素（最暗通道 ≥ 222）不算墨迹，对应的近白笔画不写进 SVG；
  标签窗口内的浅灰“幽灵字形”填充也不输出（那里的文字已由真文本代替）。入库前检查 SVG 是良构 XML、
  打印页包含全部文字。
  “矢量片段”里可见内容只是一张内嵌位图的（位域条），用 `--fragment` 以片段页为画布重绘：位图部分
  以嵌套 `<svg>` 放回原位，入库时与原片段比对并删掉原片段。

`convert_ub.py` 只做一件事：如果 `figures/svgpdf/<章>/pNNN_fM.pdf` 存在，该位图就用 `\includegraphics`
嵌入它；否则如果 `figures/tikz/<章>/pNNN_fM.tex` 存在，就用这个图源（`\input`）；两种情况都不再写 PNG。
裁剪出的矢量片段若 `figures/svgpdf/` 里有同名的 `.pdf`，同样改用嵌入它，不再写出片段。
**本目录的脚本不参与文档构建**（SVG 的打印版随 SVG 一起入库）。

两种图源都是普通文本，可直接编辑。文件头的注释记录来源、坐标约定和核对数字；表格文件头的
`%% texts:` 行列出全部文字，供拼写审计使用。

## 流程

| 步骤 | 命令 | 说明 |
|---|---|---|
| 表格：重绘并核对 | `python gridtab.py [-q] <png...>` | 检测格线与合并单元格 → 单元格取字（OCR + 字形模板匹配 + 图内同形字符共识）→ 字体标定 → 生成 `tabular` → XeLaTeX 编译 → 与源位图比较，给出 `RESULT: OK / REVIEW / UNSUPPORTED / FAILED` |
| 表格：批处理 | `python gpbatch.py <out> <进程数> <png...>` | 并行跑上一步（每图一行摘要） |
| 表格：入库 | `python gridtab.py --install <repo> <章>/<name>...` | 只在核对通过（`OK`）时把表格源写入 `figures/tikz/`（会重新跑一遍核对） |
| 线条图：重绘并核对 | `python tikzbuild.py [-q] <png...>` | 分解图形 + 文字标定（用系统字体的渲染探针做字形匹配，OCR 文本按字形和文档词汇修正错字/空格）+ XeLaTeX 编译 + 与源位图比较，给出 `RESULT: OK/REVIEW` |
| 线条图：批处理 | `python pbatch.py <out> <进程数> <png...>` | 并行跑上一步（`-q` 式每图一行摘要） |
| 线条图：入库 | `python install_tikz.py <repo> <章>/<name>...` | 只在核对通过（`OK`）时把图源写入 `figures/tikz/` |
| SVG：重绘并核对 | `python svgbuild.py [-q] <png...>` | 很宽的位域条先走条带读法（剥离规则线，按连通片聚成词逐词 OCR，位号标尺按等差序列补齐/纠错），不通过再走通用路径（分解 + 标签整理：并入被截断的字形、把贴着文字的箭头/横线交回图形、拆开被并成一行的两行文字 + 文字标定），再不通过时试寄存器路径；发射 SVG → Chrome 打印 → 与源位图比较，给出 `RESULT: OK/REVIEW` |
| SVG：片段里的位图 | `python svgbuild.py [-q] --fragment <repo> <章>/<name>...` | 把 `figures/<章>/<name>.pdf` 这类“矢量片段”（可见内容只是一张内嵌位图）重绘为以片段页为画布的 SVG（位图部分嵌套其中）并核对 |
| SVG：由 TikZ 转换 | `python svgbuild.py [-q] --from-tikz <repo> <章>/<name>...` | 把已入库的 TikZ 图原样转成 SVG（文字以 `.tex` 为准）并核对 |
| SVG：入库 | `python svgbuild.py --install <repo> <章>/<name>...` | 把工作目录里核对通过的图写入 `figures/svg/` + `figures/svgpdf/`（删除同名 TikZ 源；片段类的图与原片段比对后删除原片段） |
| SVG：重新打印 | `python svgbuild.py --pdf <svg>...` | 手工修改 SVG 后重新生成 `figures/svgpdf/` 里的打印版 |
| 线条图：离线复核 | `python rejudge.py <repo> <清单> <out>... [--dry]` | 批处理跑完后不重跑管线，按放宽判据（见下）重新判定每张图，写出接受清单（每行 `章/name`）与拒收原因 |
| 线条图：批量入库 | `python install_from_work.py <repo> (--list <清单> \| <out>...)` | 把批处理验证过的图源（`RESULT=OK` 的行，或复核清单里的图）从工作目录复制到 `figures/tikz/`，并写文件头 |
| 重新入库 | `python reinstall.py <repo> <清单> [进程数]` | 对清单（每行 `章/name`）逐张重跑 `install_tikz.py`：PNG 不在工作树时先从 git 取回；未通过的图删除其 TikZ 源（该图保留 PNG） |
| 拼写审计 | `python label_audit.py <repo>` | 汇总所有已入库图源里的文字（表格读 `%% texts:` 行，SVG 读 `<text>` 元素），列出既不是文档词汇、也不是英文词/十六进制数的词（`unusual words` 需要人工看一眼） |
| 对照册 | `python make_compare.py <repo> <out.pdf> <章>/<name>...` | 生成“源位图 vs 重绘结果”对照 PDF（同尺寸并排 + 3 倍局部；源位图从 git 取） |
| 构建后核对 | `python tikz_check.py <new main.pdf> <old main.pdf> <repo>` | 核对 main.pdf 中每张重绘图（SVG、TikZ 与表格）：位置和尺寸与原位图一致、文字可检索、渲染与独立渲染一致、字体已嵌入、SVG 源文件是良构 XML。`old main.pdf` 必须是这些图还是位图的那一版 |

## 核对判据

**表格（`gridtab.py`）**

- 格线：源图的每条格线在渲染结果中都有对应（位置差 ≤ 3.5 px、覆盖 ≥ 85%），且没有多余的格线；
- 底色：每个合并单元格的底色与源一致（色差 ≤ 24）；
- 文字：每处标签在渲染结果中的墨迹框与源比较，中心偏差 ≤ max(3 px, 宽的 6% / 高的 10%)，
  高度比在 [0.85, 1.18]、宽度比在 [0.80, 1.25]；并且把渲染结果再做一次 OCR，读出的文字与源一致；
- 拼写：长词（> 3 个字符、不是“字母 + 1–2 位数字”的字段名）须是文档词汇、英文词或十六进制数；
- 整体墨迹（1 像素容差）IoU ≥ 0.80。

**线条图（`tikzbuild.py`）**

- 图形：全色墨迹（排除文字区域）与源位图的 1 像素容差 IoU ≥ 0.98；模糊后的颜色误差面积 ≤ 6%；
  填充层（厚度 > 3.5 px）IoU ≥ 0.85。
- 文字（逐像素）：每处标签与源位图的 1 像素容差 IoU ≥ 0.80（6 pt 以下的小字 2 像素容差 IoU ≥ 0.86），
  且高度比在 [0.85, 1.18]、宽度比在 [0.80, 1.25]、墨量比在 [0.70, 1.30]。
- 文字（按证据）：替代字体与源字体不像时，逐像素 IoU 天然偏低。标签的位置在容差内
  （中心偏差 ≤ max(8 px, 宽的 25% / 高的 35%)），且具备以下**文字证据**之一即通过，并在报告里记为
  `imperfect`（局部字形与源不同）：
  - 源位图上该标签的放大裁切再做一次 OCR（`reread`），与渲染结果的 OCR（`render`）在同一位置读出同样的字；
  - `reread` 加上文档词汇（`vocab`）或逐字形模板匹配（`glyph`）中的至少一项；
  - IoU ≥ 0.35 且具备任意两种证据；或 `glyph`、`vocab`、`render` 三者齐全。
  若某次源重读读出另一个“干净”的拼写，记为 `negative`，一律不通过。
- 拼写：标签文字由文档自身的词汇（`chapters/*.tex`，含带下划线的标识符）、英文词、十六进制数或
  “已知词 + 1–2 位索引数字”构成；出现其它词且存在词汇修正时判 `REVIEW`（`misspelled`），
  没有候选修正的列为 `unusual words`；若源图本身就把词印错（重读又读到同样拼法、字形逐一吻合），
  保留源图拼写并记为 `spellings of the original kept`。

`tikzbuild.py` 给出 `OK` 的图直接入库。`REVIEW` 的图由 `rejudge.py` 再按下面放宽一档的判据复核
（图形墨迹 IoU ≥ 0.95、颜色误差 ≤ 10%；文字须在位置容差内、IoU ≥ 0.10、高度比在 [0.55, 2.0]，
并具备 `reread` 加任一项证据，或 IoU ≥ 0.35 加两种证据），通过的入库，其余保留 PNG。

## 表格源文件的写法

由 `gridtab.py` 生成（坐标 = 源位图像素，1 px = N pt，N = 该图在源 PDF 中的放置尺寸 ÷ 像素宽），人工修改时：

- 每行前面的 `\gridrow{h}{d}`：文字基线在行顶下方 h pt，行高 h + d；
- 列是固定宽度、居中的 `p{..}` 列；跨列单元格是 `\multicolumn{k}{|…p{Wpt}|}{..}`，底色用 `\cellcolor{gtN}`；
- 格线不占行内空间：`\gridcline{x}{l}` 是从网格左缘 x pt 开始、长 l pt 的横线，竖线是导言里的 `|`；
- 与基准字号不同的标签包在 `\gtsizea{..}` 这类宏里（宏在文件头定义）；
- 整张表包在一个与源位图同宽的盒子里，所以它在正文里的占位与原位图相同。

文件里只使用局部定义，可以在同一文档里多次 `\input`，不影响文档里其它表格的格式。

## 依赖与已知限制

- Python 3：PyMuPDF、numpy、opencv-python-headless、scipy、fontTools；XeLaTeX + `tikz`、`array`、`colortbl`；
  macOS（Vision OCR，`swiftc ocr.swift -o ocr` 编译；图内文字使用系统字体 Arial / Helvetica 等，
  字体缺失时图源会回退到文档的无衬线字体族）。
- 脚本中的工作目录（`/tmp/svgpilot/...`）与 OCR 可执行文件路径是写死的常量，移植时需要修改。
- 源位图里字体与可用系统字体不一致时，线条图文字的逐像素 IoU 天然偏低（常见 0.3–0.8），
  这类图按“文字证据”入库，字形与源略有出入，需人工过目文字；源图文字本身已退化（被拉伸/阈值化的
  低分辨率点阵，OCR 读数只有乱拼）或文字无法定位的图保留 PNG。
- 时序图里沿斜线书写的标签会按最近邻步角估计方向、转正后识别，并作为旋转文字放置
  （`rotate=`）；一个 OCR 框里两条斜线文字靠得很近时仍可能分不开，这类图保留 PNG。
- 表格工具目前只处理**有完整格线、文字都在格内或在网格左右两侧**的位图。以下类别会判 `UNSUPPORTED`
  而保留 PNG：多个寄存器各自的位域段拼成的大图（格线只跨自己那一段、带竖排字段名）、分层图/架构图
  （网格上下方有文字）、非矩形的合并单元格、字高只有 9 px 左右的低分辨率小表（OCR 不可靠，文字无法保证正确）。
- 每张图的工作文件在共享的 `/tmp/svgpilot/fkwork/<name>/` 里：**不要同时对同一张图跑两个管线进程**；
  从 git 取回 PNG 用一次 `git checkout`（并行取回会撞 `.git/index.lock`）。
