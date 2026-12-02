cmake_minimum_required(VERSION 3.10)
project(ub_spec2_1 NONE)

find_program(XELATEX_EXECUTABLE
  NAMES xelatex
  HINTS
    "$ENV{HOME}/texlive/bin/universal-darwin"
    "$ENV{HOME}/texlive/bin/x86_64-darwin"
    /usr/local/texlive
  REQUIRED
)
message(STATUS "Using xelatex: ${XELATEX_EXECUTABLE}")

set(TARGET ${CMAKE_SOURCE_DIR}/main.pdf)

file(GLOB CHAPTER_SOURCES ${CMAKE_SOURCE_DIR}/chapters/*.tex)
file(GLOB FRONT_SOURCES ${CMAKE_SOURCE_DIR}/front/*.tex)
# SVG redraws and the PDFs Chrome printed from them (figures/svg, figures/svgpdf), TikZ redraws and
# LaTeX tables (figures/tikz), the chapter-heading ornament (figures/tikz/heading_rule.tex), and --
# should the converter still write any -- bitmaps and vector fragments cut from the source PDF
file(GLOB_RECURSE FIGURE_SOURCES
  ${CMAKE_SOURCE_DIR}/figures/*.png
  ${CMAKE_SOURCE_DIR}/figures/*.pdf
  ${CMAKE_SOURCE_DIR}/figures/*.tex
  ${CMAKE_SOURCE_DIR}/figures/*.svg
)

add_custom_command(
  OUTPUT ${TARGET}
  COMMAND ${XELATEX_EXECUTABLE} -interaction nonstopmode main.tex
  COMMAND ${XELATEX_EXECUTABLE} -interaction nonstopmode main.tex
  COMMAND ${XELATEX_EXECUTABLE} -interaction nonstopmode main.tex
  DEPENDS ${CMAKE_SOURCE_DIR}/main.tex ${CHAPTER_SOURCES} ${FRONT_SOURCES} ${FIGURE_SOURCES}
  WORKING_DIRECTORY ${CMAKE_SOURCE_DIR}
  COMMENT "Building main.pdf with xelatex (3 passes)"
)

add_custom_target(pdf DEPENDS ${TARGET})

# The built-in `clean` target removes main.pdf (the custom-command output).
# distclean additionally removes source-directory auxiliary files.
add_custom_target(distclean
  COMMAND ${CMAKE_COMMAND} -E remove
          ${TARGET}
          ${CMAKE_SOURCE_DIR}/main.aux
          ${CMAKE_SOURCE_DIR}/main.toc
          ${CMAKE_SOURCE_DIR}/main.out
          ${CMAKE_SOURCE_DIR}/main.log
          ${CMAKE_SOURCE_DIR}/main.lof
          ${CMAKE_SOURCE_DIR}/main.lot
  VERBATIM
)
