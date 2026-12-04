# UB 基础规范 2.1.0（中文 marked 版）— TeX 项目

本项目是对 `UB-Base-Specification-2.1.0-zh-marked.pdf` 的逆向：这份 611 页 A4 的源文件取自
unifiedbus.com，随仓库放在根目录。仓库把它的正文还原成可编辑的 TeX（`chapters/`、`front/`，
按章节拆分），把插图还原成矢量（SVG，另有少量 TikZ 图与 LaTeX 表格），基于 **XeLaTeX** 构建。

## 目录结构

```
UB-Base-Specification-2.1.0-zh-marked.pdf
                       源文件（611 页 A4，取自 unifiedbus.com）；全部 TeX 与 SVG 都是从它逆向出来的
main.tex            主文件（ctexbook，zihao=-5）
chapters/           按章节拆分的 .tex 文件
  ch01.tex … ch11.tex    第 1–11 章
  appA.tex … appI.tex    附录 A–I（\appendix 之后）
front/              前置部分
  cover.tex           封面
  copyright.tex       版权页
  revision.tex        修订历史（longtable）
  colors.tex          标记色定义（\textcolor{ubcN}）
figures/svg/<chapter>/
  pNNN_fM.svg           SVG 图源（矢量），共三类：由位图或 TikZ 图重绘（坐标 = 源位图像素）、
                        只含一条内嵌位图的矢量片段（画布 = 片段页，位图部分以嵌套 <svg> 放回原位）、
                        矢量片段页的原样改写（画布 = 片段页，单位 bp；文字与图形取自源页面本身）。
                        文件头注释写明核对结果、验收类别，以及有多少处文字描成了矢量轮廓
figures/svgpdf/<chapter>/
  pNNN_fM.pdf           上述 SVG 的打印版（构建时由 Inkscape 从 SVG 生成，不入库；文档里嵌入的是它）
figures/tikz/<chapter>/
  pNNN_fM.tex           22 张 TikZ 图源与 3 张普通 LaTeX 表格（tabular）
figures/tikz/heading_rule.tex
                       章标题下的装饰横线（TikZ，由源 PDF 里的位图重绘；坐标 = 源位图像素）
convert_ub.py       转换脚本（PyMuPDF）：源 PDF → chapters/*.tex + figures/
tools/tikz_redraw/  位图 → TikZ/表格/SVG 的重绘与核对脚本（不参与构建，见其 README）
Makefile            make 构建（Inkscape 打印插图，xelatex ×3）
CMakeLists.txt      cmake 构建（pdf 目标）
```

重新生成章节与插图：`python convert_ub.py`（可用 `python convert_ub.py ch07` 只转一章）。
对每张图，转换时依次看 `figures/svg/<chapter>/` 里有没有同名的 `.svg`（有则用
`\includegraphics` 嵌入它的打印版 `figures/svgpdf/<chapter>/*.pdf`，打印版还没有时转换器先用
Inkscape 打印）、`figures/tikz/<chapter>/` 里有没有同名的 `.tex`（有则用 `\input`
这个图源）；过宽的图包在 `\resizebox{0.95\textwidth}{!}{…}` 里。两种情况下原来的位图或
“矢量片段”都不再写出（目前全部插图都已是 SVG 或 TikZ，转换器按需创建 `figures/<chapter>/`
目录来放尚未重绘的位图与片段，仓库里已没有这样的目录）。
`figures/svgpdf/` 是构建产物，不入库：`make` / cmake 发现 SVG 比它的打印版新，就用 Inkscape 重新
打印（`make figures` 只做这一步）。

## 构建

要求 TeX Live（ctex、tikz、longtable、colortbl、enumitem、fancyhdr、xeCJKfntef 等包）、Inkscape（把 SVG 插图打印成
PDF），以及中文 TeX 文档
所需的系统字体（macOS：Songti / PingFang）。TikZ 重绘的图内文字使用 macOS 系统字体
（Arial、Helvetica 等），字体缺失时自动回退为文档的无衬线字体。SVG 插图的字体回退栈同样是按 macOS 写的
（Arial、Helvetica Neue、Gill Sans、Heiti SC、PingFang SC 等），其中不少图（Avenir Next、Gill Sans、
Helvetica Neue、Menlo 等）用到的字体只有 macOS 才有：在 macOS 上打印与核对时一致，在 Windows 上 Inkscape
会代之以 Verdana（更宽，部分图的文字会撑出格子）和 MS Gothic / 微软雅黑。

精简版 TeX Live 可通过 tlmgr 安装 xecjk、l3experimental、accsupp 包以支持中文修订标记。

构建会自动修正旧版 longtable 分页时的无限收缩胶问题。可用
`make check-longtable` 在当前的 TeX 环境中单独验证跨页表格。

### 方式一：make

```sh
make            # 等价于 make pdf
make clean
```

`make` 优先从 `PATH` 查找 XeLaTeX 和 Inkscape。macOS 上也会查找 MacTeX 的
`/Library/TeX/texbin`、`~/texlive/bin/` 下的 macOS TeX Live 目录，以及
`/Applications/Inkscape.app`。自定义安装路径可用 `make XELATEX=<可执行文件路径>`
或 `make INKSCAPE=<可执行文件路径>` 指定。

### 方式二：cmake

```sh
cmake -B build
cmake --build build --target pdf
```

CMake 可用 `-DINKSCAPE_EXECUTABLE=<可执行文件路径>` 指定 Inkscape。

### 方式三：手动

以下命令使用 `PATH` 中的 `xelatex`。

```sh
xelatex -interaction nonstopmode main.tex   # 运行 3 遍以稳定目录/交叉引用
```

输出为 `main.pdf`。

## 与原始 PDF 的差异说明

- **版式**：转换基于 PDF 的版面结构还原文本与结构（章节标题、列表、表格、
  图注、标记色）。转换后的 PDF 为自然排版，**页码、分页位置、个别行断行
  与原始 PDF 不完全一致**，章节/附录内部无强制分页。
- **表格**：还原为 `tabular`/`longtable`，单元格内换行以 `\\` 表示。
- **插图**：全部为矢量（已没有以位图嵌入的图），分四类；`figures/svg/` 下共 336 张 SVG（文档里嵌入其打印版
  `figures/svgpdf/`，构建时由 Inkscape 从 SVG 生成；SVG 本身可编辑）。
  1. **位图或 TikZ 图重绘的 SVG**（191 张）：源 PDF 里以位图存储的图线条画、框图、位域图、流程图、
     时序图等，坐标 = 源位图像素。每张都与源位图逐像素核对后才入库（图形墨迹重合率、颜色、填充、
     每处文字的读法与位置；数字与依据写在文件头注释里）：160 张通过严格判据，13 张以**放宽层**入库
     （图形墨迹重合率 ≥ 0.975、每处文字的读法均已核对，只是细线的深浅或字重与原图不同），另有
     18 张是早期按同样的严格判据核对入库的（头注释里没有验收记录）。
     图形有两种画法：能按笔画分解的（线条、箭头、形状）画成矢量路径；不能按笔画忠实还原的 41 张
     （细线发虚的低分辨率图、沿斜线书写小字的时序图等）改为**逐色阶精确描摹** —— 每个颜色层按深浅
     分成嵌套的色带，每条色带按源位图的像素精确描出轮廓，与源位图逐像素一致。描摹的图文件较大
     （最大的 `ch03/p051_f0.svg` 15 MB、`ch03/p047_f0.svg` 6 MB、`ch06/p215_f0.svg` 5 MB），
     文档里嵌入的是它们的打印版（2 MB 以内）。
     文字：191 张共 5355 处，3494 处是可搜索、可编辑的真文本；**1861 处的读法无法核实**
     （原图文字过小或沿斜线书写，OCR 读法在文档词汇里找不到依据），这些按源位图逐笔描成
     矢量轮廓、不出文字，其中 23 张图的文字全部是轮廓（清单见 `tools/tikz_redraw/README.md`）。
     图内字体取最接近源图的系统字体（macOS 的 Arial、Helvetica Neue、Heiti SC 等），字形与
     原图有差异；靠文字证据入库的图，个别标签的位置/宽度与原图略有出入，需要人工过目。
  2. **矢量片段页的原样改写**（115 张）：源 PDF 里的矢量图原来裁成矢量 PDF 片段嵌入，
     现已把片段页的内容（路径、裁剪区、文字）原样改写为 SVG（画布 = 片段页，单位 bp；
     文字与图形取自源页面本身，未做 OCR，2662 段文字都是真文本），并与被替换的片段按
     4 倍渲染核对。片段里的 Arial、SimHei 等字体在打印版里由系统同名字体或黑体替代。
  3. **只含一条内嵌位图的矢量片段**（30 张）：位域条一类的“矢量片段”可见内容其实只是一张
     内嵌 JPEG，已按源位图重绘为 SVG（画布 = 片段页，位图部分在嵌套 `<svg>` 里）；其中 5 张以
     放宽层入库。图 3-4（RS FEC 编码电路，`ch03/p027_f0`）的文字是带下标的数学符号
     （g₀、g_{N-K-1}、p_{N-K-2}、m_{K-1} …），OCR 读不出来，60 处文字是**人工按字形与章节记号
     逐项排入**的（Times New Roman，主字母斜体，位置取各自字形的墨迹中心），线条按色阶描摹。
  4. **普通 LaTeX 表格**（3 张：有完整格线的位域/寄存器表，在 `figures/tikz/`）。
  **TikZ 插图**（22 张，在 `figures/tikz/`）：按源 PDF 重画。线框使用闭合路径，箭头和虚线各用一条路径，
  标签使用可搜索、可编辑的文字。对照工具见 `tools/tikz_redraw/`。
  章标题下的装饰横线也是矢量：`figures/tikz/heading_rule.tex`（TikZ，从源 PDF 第 12–30 页的
  4016×138 位图描出，按 597 dpi 与位图逐像素核对；生成脚本 `tools/tikz_redraw/heading_rule.py`）。
- **修订标记**：`\ubAdded{...}` 显示带下划线的新增文字，`\ubDeleted{...}` 显示带删除线的旧文字。
  其余青色文字使用 `\textcolor{ubcN}{...}`，颜色定义见 `front/colors.tex`。
- **公式**：源文档第 3 章（RS FEC / eBCH 编码）的排版公式由 `convert_ub.py`
  从字形与基线位置还原为真正的 LaTeX 数学（`amsmath`）：独立公式排为
  `equation*`，行内公式排为 `$...$`，可搜索、可复制、缩放不失真；
  修订过的公式与正文一样保持标记色。数学字体为 TeX 默认字体（Latin Modern /
  Computer Modern），与原 PDF 的 Cambria Math 外观略有不同。
- **伪代码**：文本层干净的伪代码转为 `verbatim`。

## 章节与页码对照（源 PDF 1-based 页码）

| 文件 | 章节 | 源页 |
|---|---|---|
| ch01 | 简介 | 13–17 |
| ch02 | 架构 | 18–21 |
| ch03 | 物理层 | 22–98 |
| ch04 | 数据链路层 | 99–154 |
| ch05 | 网络层 | 155–176 |
| ch06 | 传输层 | 177–226 |
| ch07 | 事务层 | 227–279 |
| ch08 | 功能层 | 280–298 |
| ch09 | 内存管理 | 299–329 |
| ch10 | 资源管理 | 330–386 |
| ch11 | 安全 | 387–405 |
| appA | 缩略语 | 406–413 |
| appB | 包格式 | 414–420 |
| appC | GUID 和 Class Code 编码 | 421–423 |
| appD | 配置空间寄存器 | 424–554 |
| appE | 以太互通 | 555 |
| appF | 基于 UB 链路的网络管理 | 556–562 |
| appG | 设备热插拔 | 563–566 |
| appH | URPC 消息格式 | 567–572 |
| appI | 应用示例 | 573–583 |

源 PDF 第 3–10 页（目录）由 `\tableofcontents` 生成；第 584 页之后的图目录、
表目录由 LaTeX 从图表题注自动生成（排在附录 I 之后）。
