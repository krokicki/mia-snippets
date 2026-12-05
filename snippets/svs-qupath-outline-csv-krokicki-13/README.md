# svs-qupath-outline-csv-krokicki-13

A **label** reader: the regions drawn in QuPath on a whole-slide image and exported as a vertex CSV, filled on
the full-resolution pixel grid of the **Aperio SVS** slide they were drawn on, as a `yx` `uint8` mask (1 inside
a region, 0 elsewhere). Written for "Manual tumor annotations in TCGA" (Zenodo 5320076): one CSV per TCGA
diagnostic slide, in 23 zips, the slides at GDC. It does not read the slide's pixels; bind the slide itself as
the raw with a slide reader (`wsi-czi-svs-rgb`).

## Binding: `urls: [<the slide>, <the CSV>]`, no params

Two urls, in either order: the CSV, a zip member (`<zip>::<member>`, a deflated member is fetched whole) or a
plain url, and its slide at a plain url. They are told apart by their first bytes (a TIFF starts `II*`/`MM*`),
not by their names: a GDC slide url has no extension. No globs.

- **The grid** is the slide's first page, the full-resolution level of an SVS: `shape` is its (rows, columns).
  Only that page's header is read, by range (2 to 4 MiB in the harness's 1 MiB blocks, of slides from 5 MB to 2.8 GB).
  A TIFF whose first page's description does not start with `Aperio` is refused: its first page is not known
  to be the level the coordinates are in.
- **Voxel size** is the slide's own, `MPP = <µm>` of the Aperio description times 1000 for `y` and `x` (the
  expression `wsi-czi-svs-rgb` uses, so label and raw agree); `None` when the description has no positive MPP.
- **Access `chunk`.** The CSV is read and parsed whole at open (the largest in the deposit is 2.6 MB). A read
  fills only the rows and columns of its region, and for a strided read only the rows asked for; nothing of
  the size of the slide is ever built.

## How the CSV is read

The file is CRLF or LF text. A line `X_base, Y_base` starts a **block**; every other line is `x, y`, two finite
numbers. One block is one QuPath annotation.

- **Coordinates** are level-0 pixels, x to the right and y down from the corner of the top-left pixel, so pixel
  (row r, column c) is the square [c, c+1) x [r, r+1). A pixel is 1 when its centre (c + 0.5, r + 0.5) is
  inside a region; a centre exactly on an edge counts on a region's left and top edges only. Vertices outside
  the grid are allowed (68 files of the deposit have negative ones); the region is clipped by the grid.
- **Rings.** A block holds one or more rings one after another: a ring ends where its first vertex comes
  again, which is how QuPath writes the rings of a geometry (each part of a region and each hole, closed on
  its first vertex). Vertices that follow the last such vertex, or a block without one (a polygon-tool outline),
  form a ring that is closed by the edge from its last vertex to its first. Consecutive duplicate vertices
  change nothing.
- **Filling.** The rings of one block are filled together by the even-odd rule, so a ring inside another ring
  of its block is a hole and a ring inside that is filled again. The mask is the **union** of the blocks: a
  block lying inside another block is a second annotation, not a hole.
- **Tiles are left out.** A block of exactly four rows that are the corners of an axis-aligned square with
  whole-number coordinates is a tile that QuPath cut from the annotations (squares of 200 to 1316 px, most
  1005 to 1042 px), not something drawn. Tiles are not filled: they overhang the drawn outline by
  up to a tile. A four-vertex block that is not such a square (fractional coordinates or unequal sides) is a
  drawn rectangle and is filled.
- **Refused at open**, with the reason: not exactly two urls, or not one TIFF and one text file among them; an
  empty CSV (it holds no outline, which is not a statement that the slide has no tumour); a file that does not
  start with the header line; a line that is neither the header nor two finite numbers (blank lines and a BOM
  included: the deposit has none); a block with fewer than three vertices; a file in which every block is a
  tile (none in the deposit).

## What this rests on

The deposit has no readme, so the rules above come from the files. All 23 zips were read (10,583 CSVs; the
two `__MACOSX/._*.csv` members of CRC.zip and HNSC.zip are AppleDouble files, not CSVs, and are refused as
non-text):

- 373 CSVs are empty (0 bytes). The other 10,210 are CRLF, start with the header, and hold nothing but
  header lines and number pairs: 7,026,633 blocks.
- 7,004,879 blocks are tiles, in 3,530 files. Every one is written as whole numbers (`12345.0`); no drawn
  block has whole-number coordinates throughout, tiles always come after drawn blocks, and no file has tiles
  only. On the two tile files overlaid on their slides, the tiles cover 96 % and 98 % of the drawn regions with
  7.5 % and 4.6 % of the tile area outside them, a staircase along the outline (holes included).
- 21,754 blocks are drawn. 7,287 have no repeated first vertex (one open ring), 7,419 are one closed ring, and
  6,987 are two or more closed rings (4,977 of them three or more); 28,099 pairs of rings of one block are
  nested with opposite orientation, i.e. a part and its hole. Read as one polygon each, these blocks would
  gain bridges between rings that lie tens of thousands of pixels apart.
- 93 files (PRAD) hold a single drawn rectangle with fractional coordinates, e.g. 117,658 x 20,484 px up to the
  slide's right edge in TCGA-XK-AAJP. It is what the annotator drew and is filled like any region.

## Known limits

- **Assumptions, not statements of the deposit:** that the whole-number squares are machine-made tiles; that
  blocks unite (a block inside another block's region is not a hole; holes are written inside a block); and,
  for 61 blocks in which vertices follow a closed ring (27 with one or two vertices, which enclose nothing, and
  34 with three or more), that this tail is a ring of its own. Closing the tail on the previous ring's vertex
  instead, or reading the block as one polygon, changes 0.005 % and 0.08 % of those 34 blocks' area (at most
  0.3 % and 4 % of one block).
- A self-intersecting outline is filled even-odd: a loop the outline makes over itself is not filled.
- Tested on five slides of one deposit (see the example binding); only Aperio SVS. The class is whatever the
  binding says the outlines are: the CSV names none.
- One label entry per slide: each needs the slide's own url beside its CSV.
