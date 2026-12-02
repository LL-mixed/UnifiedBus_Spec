XELATEX ?= xelatex
TEXFLAGS  = -interaction nonstopmode

.PHONY: all pdf clean distclean

all: pdf

pdf: main.pdf

# figures: SVG redraws with the PDFs Chrome printed from them (figures/svg/<chapter>/*.svg,
# figures/svgpdf/<chapter>/*.pdf), TikZ redraws and LaTeX tables (figures/tikz/<chapter>/*.tex),
# the chapter-heading ornament (figures/tikz/heading_rule.tex), and -- should the converter still
# write any -- bitmaps and vector fragments cut from the source PDF (figures/<chapter>/*.{png,pdf})
FIGURES  = $(wildcard figures/svg/*/*.svg) $(wildcard figures/svgpdf/*/*.pdf) figures/tikz/heading_rule.tex \
           $(wildcard figures/tikz/*/*.tex) $(wildcard figures/*/*.png) $(wildcard figures/*/*.pdf)

main.pdf: main.tex $(wildcard chapters/*.tex) $(wildcard front/*.tex) $(FIGURES)
	$(XELATEX) $(TEXFLAGS) main.tex
	$(XELATEX) $(TEXFLAGS) main.tex
	$(XELATEX) $(TEXFLAGS) main.tex

clean:
	rm -f main.aux main.toc main.out main.log main.lof main.lot

distclean: clean
	rm -f main.pdf
