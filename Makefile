XELATEX ?= xelatex
TEXFLAGS  = -interaction nonstopmode

.PHONY: all pdf clean distclean

all: pdf

pdf: main.pdf

main.pdf: main.tex $(wildcard chapters/*.tex) $(wildcard front/*.tex) $(wildcard figures/*/*.png)
	$(XELATEX) $(TEXFLAGS) main.tex
	$(XELATEX) $(TEXFLAGS) main.tex
	$(XELATEX) $(TEXFLAGS) main.tex

clean:
	rm -f main.aux main.toc main.out main.log main.lof main.lot

distclean: clean
	rm -f main.pdf
