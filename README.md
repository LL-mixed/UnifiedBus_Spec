# UB 基础规范 2.1.0（中文 marked 版）— TeX 项目

本项目由 `UB-Base-Specification-2.1.0-zh-marked.pdf`（611 页 A4）自动转换而来，
按章节拆分为独立的 `.tex` 文件，基于 **XeLaTeX** 构建为 PDF。

## 目录结构

```
main.tex            主文件（ctexbook，zihao=-5）
chapters/           按章节拆分的 .tex 文件
  ch01.tex … ch11.tex    第 1–11 章
  appA.tex … appI.tex    附录 A–I（\appendix 之后）
front/              前置部分
  cover.tex           封面
  copyright.tex       版权页
  revision.tex        修订历史（longtable）
  colors.tex          标记色定义（\textcolor{ubcN}）
figures/<chapter>/  从 PDF 裁剪/提取的图片
  pNNN_fM.pdf           矢量片段（源第 NNN 页的区域，缩放不失真）
  pNNN_fM.png           源 PDF 内嵌的位图（原始分辨率）
figures/tikz/<chapter>/
  pNNN_fM.tex           由上述位图重绘的图源，可直接编辑：TikZ 线条图（矢量，文字为真文本）
                        或普通 LaTeX 表格（tabular，网格类的位域/寄存器表）
figures/svg/<chapter>/
  pNNN_fM.svg           由上述位图重绘的 SVG（矢量，文字为真文本；坐标 = 源位图像素，目前为第 9 章）。
                        个别图的画布是“矢量片段”的页（单位 bp），位图部分以嵌套 <svg> 放回原位
figures/svgpdf/<chapter>/
  pNNN_fM.pdf           上述 SVG 的打印版（headless Chrome 生成，随 SVG 一起入库；文档里嵌入的是它）
convert_ub.py       转换脚本（PyMuPDF）：源 PDF → chapters/*.tex + figures/
tools/tikz_redraw/  位图 → TikZ/表格/SVG 的重绘与核对脚本（不参与构建，见其 README）
Makefile            make 构建（xelatex ×3）
CMakeLists.txt      cmake 构建（pdf 目标）
```

重新生成章节与插图：`python convert_ub.py`（可用 `python convert_ub.py ch07` 只转一章）。
若 `figures/svgpdf/<chapter>/` 里有与某张位图同名的 `.pdf`，转换时该图改用 `\includegraphics`
嵌入它；否则若 `figures/tikz/<chapter>/` 里有同名的 `.tex`，改用 `\input` 这个图源
（过宽的图包在 `\resizebox{0.95\textwidth}{!}{…}` 里）。两种情况下原位图都不再写出。
裁剪出的“矢量片段”若可见内容只是一张内嵌位图、且 `figures/svgpdf/` 里有同名的 `.pdf`，
同样改用嵌入它，而不再写出片段。
修改了 `figures/svg/` 里的 SVG 后，运行 `python tools/tikz_redraw/svgbuild.py --pdf <svg>` 重新生成
对应的 `figures/svgpdf/` 打印版（需要安装 Google Chrome；只构建文档不需要）。

## 构建

要求 TeX Live（ctex、tikz、longtable、colortbl、enumitem、fancyhdr 等包），以及中文 TeX 文档
所需的系统字体（macOS：Songti / PingFang）。TikZ 重绘的图内文字使用 macOS 系统字体
（Arial、Helvetica 等），字体缺失时自动回退为文档的无衬线字体。

### 方式一：make

```sh
make            # 等价于 make pdf
make clean
```

### 方式二：cmake

```sh
cmake -B build
cmake --build build --target pdf
```

### 方式三：手动

```sh
xelatex -interaction nonstopmode main.tex   # 运行 3 遍以稳定目录/交叉引用
```

输出为 `main.pdf`。

## 与原始 PDF 的差异说明

- **版式**：转换基于 PDF 的版面结构还原文本与结构（章节标题、列表、表格、
  图注、标记色）。转换后的 PDF 为自然排版，**页码、分页位置、个别行断行
  与原始 PDF 不完全一致**，章节/附录内部无强制分页。
- **表格**：还原为 `tabular`/`longtable`，单元格内换行以 `\\` 表示。
- **插图**：共三种来源。
  1. 源 PDF 里的矢量图（信号框图、寄存器位段图、PDU 格式图等）裁剪为**矢量 PDF 片段**
     嵌入 `figures/`（缩放不失真）。
  2. 源 PDF 本身以位图存储的图（JPEG）共 216 张，其中 114 张已重绘为可编辑的矢量图：**SVG**
     （第 9 章全部 26 张：线条图、框图、位域图；矢量，文字可搜索可编辑，在 `figures/svg/`，
     文档里嵌入其打印版 `figures/svgpdf/`）、**TikZ 图**（85 张，在 `figures/tikz/`）或**普通 LaTeX
     表格**（有完整格线的位域/寄存器表；3 张）。第 9 章另有 2 个“矢量片段”的可见内容只是一条
     内嵌位图（位域条），也已重绘为 SVG（`p313_f0`、`p316_f1`：画布 = 片段页，位图部分嵌套其中）。
     每张都与源位图核对后才入库：图形墨迹逐像素比对；
     文字按字形相似度或文字证据（把源图该处放大重读、把渲染结果重读、文档词汇、逐字形模板匹配、
     对照源像素逐字确认）确认内容，数字与依据记在文件头注释里。图内字体取最接近源图的系统字体，
     字形与原图有差异；靠文字证据入库的图，个别标签的位置/宽度与原图略有出入，需要人工过目。
  3. 其余 102 张位图以 PNG 嵌入（原始分辨率），暂未重绘。主要是：时序图里沿斜线书写的长标签
     （约 32 张，工具目前只能部分还原）；个别标签位置/字形对不上或有重复（约 48 张）；
     低分辨率小字被 OCR 读错又没有其它依据（约 15 张）；图形本身无法矢量还原（约 19 张）。
     这些图可以逐张人工重打字后入库（工具见 `tools/tikz_redraw/`）。
- **标记色**：原 PDF 中的彩色修订标记（青色系）保留为
  `\textcolor{ubcN}{...}`，颜色定义见 `front/colors.tex`。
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
