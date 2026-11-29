XELATEX ?= xelatex
TEXFLAGS  = -interaction nonstopmode

.PHONY: all pdf clean distclean

all: pdf

pdf: main.pdf

# bitmaps (figures/<chapter>/*.png), vector fragments cut from the source PDF (figures/<chapter>/*.pdf),
# SVG redraws with the PDFs Chrome printed from them (figures/svg/<chapter>/*.svg, figures/svgpdf/<chapter>/*.pdf)
# and TikZ redraws (figures/tikz/<chapter>/*.tex)
FIGURES  = $(wildcard figures/*/*.png) $(wildcard figures/*/*.pdf) $(wildcard figures/svg/*/*.svg) $(wildcard figures/tikz/*/*.tex)

main.pdf: main.tex $(wildcard chapters/*.tex) $(wildcard front/*.tex) $(FIGURES)
	$(XELATEX) $(TEXFLAGS) main.tex
	$(XELATEX) $(TEXFLAGS) main.tex
	$(XELATEX) $(TEXFLAGS) main.tex

clean:
	rm -f main.aux main.toc main.out main.log main.lof main.lot

distclean: clean
	rm -f main.pdf
