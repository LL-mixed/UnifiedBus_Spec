# Prefer PATH, then look in standard macOS installation locations.
XELATEX ?= $(or $(shell command -v xelatex || \
  command -v /Library/TeX/texbin/xelatex || \
  command -v "$(HOME)/texlive/bin/universal-darwin/xelatex" || \
  command -v "$(HOME)/texlive/bin/x86_64-darwin/xelatex"),xelatex)
INKSCAPE ?= $(or $(shell command -v inkscape || \
  command -v /Applications/Inkscape.app/Contents/MacOS/inkscape),inkscape)
TEXFLAGS  = -interaction nonstopmode

.PHONY: all pdf figures check-longtable clean distclean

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

check-longtable:
	@mkdir -p build
	"$(XELATEX)" $(TEXFLAGS) -halt-on-error -output-directory=build tools/test_longtable_compat.tex

figures/svgpdf/%.pdf: figures/svg/%.svg
	@command -v "$(INKSCAPE)" >/dev/null || { \
	  echo "Inkscape not found. Install Inkscape or set INKSCAPE to its executable path." >&2; \
	  exit 127; \
	}
	@mkdir -p $(@D)
	"$(INKSCAPE)" --export-area-page --export-type=pdf --export-filename="$@" "$<" && test -s "$@"

main.pdf: main.tex $(wildcard chapters/*.tex) $(wildcard front/*.tex) $(FIGURES)
	@command -v "$(XELATEX)" >/dev/null || { \
	  echo "XeLaTeX not found. Install TeX Live or set XELATEX to its executable path." >&2; \
	  exit 127; \
	}
	"$(XELATEX)" $(TEXFLAGS) main.tex
	"$(XELATEX)" $(TEXFLAGS) main.tex
	"$(XELATEX)" $(TEXFLAGS) main.tex

clean:
	rm -f main.aux main.toc main.out main.log main.lof main.lot

distclean: clean
	rm -f main.pdf
