XELATEX ?= xelatex
INKSCAPE ?= inkscape
TEXFLAGS  = -interaction nonstopmode

.PHONY: all pdf figures clean distclean

all: pdf

pdf: main.pdf

# figures: the SVG redraws (figures/svg/<chapter>/*.svg), each printed to a PDF page of its natural
# size by Inkscape as figures/svgpdf/<chapter>/*.pdf -- a build product, not kept in git, printed again
# when its SVG is newer (Inkscape exits 0 even when it prints nothing, hence the check on the file);
# TikZ redraws and LaTeX tables (figures/tikz/<chapter>/*.tex), the chapter-heading ornament
# (figures/tikz/heading_rule.tex), and -- should the converter still write any -- bitmaps and vector
# fragments cut from the source PDF (figures/<chapter>/*.{png,pdf})
SVG      = $(wildcard figures/svg/*/*.svg)
SVG_PDF  = $(SVG:figures/svg/%.svg=figures/svgpdf/%.pdf)
FIGURES  = $(SVG_PDF) figures/tikz/heading_rule.tex $(wildcard figures/tikz/*/*.tex) \
           $(filter-out figures/svgpdf/%,$(wildcard figures/*/*.png figures/*/*.pdf))

figures: $(FIGURES)

figures/svgpdf/%.pdf: figures/svg/%.svg
	@mkdir -p $(@D)
	"$(INKSCAPE)" --export-area-page --export-type=pdf --export-filename="$@" "$<" && test -s "$@"

main.pdf: main.tex $(wildcard chapters/*.tex) $(wildcard front/*.tex) $(FIGURES)
	$(XELATEX) $(TEXFLAGS) main.tex
	$(XELATEX) $(TEXFLAGS) main.tex
	$(XELATEX) $(TEXFLAGS) main.tex

clean:
	rm -f main.aux main.toc main.out main.log main.lof main.lot

distclean: clean
	rm -f main.pdf
