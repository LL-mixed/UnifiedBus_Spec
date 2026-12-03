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

# prints each SVG figure (figures/svg) to the PDF page the document includes (figures/svgpdf)
find_program(INKSCAPE_EXECUTABLE
  NAMES inkscape
  HINTS /Applications/Inkscape.app/Contents/MacOS
  REQUIRED
)
message(STATUS "Using inkscape: ${INKSCAPE_EXECUTABLE}")

set(TARGET ${CMAKE_SOURCE_DIR}/main.pdf)

file(GLOB CHAPTER_SOURCES ${CMAKE_SOURCE_DIR}/chapters/*.tex)
file(GLOB FRONT_SOURCES ${CMAKE_SOURCE_DIR}/front/*.tex)
# the SVG redraws (figures/svg), each printed by Inkscape to figures/svgpdf/<chapter>/<name>.pdf -- a
# build product, not kept in git, printed again when its SVG is newer; TikZ redraws and LaTeX tables
# (figures/tikz), the chapter-heading ornament (figures/tikz/heading_rule.tex), and -- should the
# converter still write any -- bitmaps and vector fragments cut from the source PDF
file(GLOB SVG_SOURCES ${CMAKE_SOURCE_DIR}/figures/svg/*/*.svg)
set(FIGURE_SOURCES ${SVG_SOURCES})
foreach(svg ${SVG_SOURCES})
  get_filename_component(name ${svg} NAME_WE)
  get_filename_component(chapter ${svg} PATH)
  get_filename_component(chapter ${chapter} NAME)
  set(pdf ${CMAKE_SOURCE_DIR}/figures/svgpdf/${chapter}/${name}.pdf)
  add_custom_command(
    OUTPUT ${pdf}
    COMMAND ${CMAKE_COMMAND} -E make_directory ${CMAKE_SOURCE_DIR}/figures/svgpdf/${chapter}
    COMMAND ${INKSCAPE_EXECUTABLE} --export-area-page --export-type=pdf --export-filename=${pdf} ${svg}
    DEPENDS ${svg}
    COMMENT "Printing figures/svg/${chapter}/${name}.svg to PDF"
    VERBATIM
  )
  list(APPEND FIGURE_SOURCES ${pdf})
endforeach()
file(GLOB_RECURSE OTHER_FIGURE_SOURCES
  ${CMAKE_SOURCE_DIR}/figures/*.png
  ${CMAKE_SOURCE_DIR}/figures/*.pdf
  ${CMAKE_SOURCE_DIR}/figures/*.tex
)
list(FILTER OTHER_FIGURE_SOURCES EXCLUDE REGEX "/figures/svgpdf/")
list(APPEND FIGURE_SOURCES ${OTHER_FIGURE_SOURCES})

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
