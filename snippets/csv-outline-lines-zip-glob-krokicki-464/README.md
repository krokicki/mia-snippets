# csv-outline-lines-zip-glob-krokicki-464

Reads outline annotations kept as **one closed outline per line** in headerless CSV files that sit beside the
images they annotate, inside a zip. Each CSV becomes one z plane: its outlines filled on the pixel grid of its
image as instance ids (`zyx`, `uint16`, 0 = background, id = the outline's 1-based line number in its file).

Written for the MiDeSeC mitosis annotations of the Ankara University deposit (figshare 29525111). The catalog's
other contour-CSV readers (`tiff-csv-contours`, `tiff-rows-csv-contours`) need a header row, one vertex per row
and a TIFF at a plain URL for the grid; neither holds here.

## The files

```
<folder>/<stem>.csv     the outlines of one image
<folder>/<stem>.jpg     the image, with the outlines drawn on it in red   (this deposit)
<folder>/<stem>.bmp     the image, clean                                  (this deposit)
```

- **A CSV** has no header row. Every line is one outline, `x1,y1,x2,y2,...`: x to the right and y down, in
  pixels from the image's top-left corner. Lines are padded with empty fields to the longest line of their
  file; the padding is dropped. An outline's last vertex is joined to its first, so a line that repeats its
  first point at its end (every line of this deposit does) and one that does not read the same. Numbers may
  be fractions (`412.5`).
- **A CSV with no line**, or with lines that are all padding, is an all-background plane. A padding-only line
  still counts in the numbering.
- **The image** gives the plane its (Y, X), from its header alone: a JPEG's frame header or a BMP's info
  header, told apart by the first bytes. No pixel is decoded. The image is not this array's data; bind it as
  the raw with a reader of its format.

## Params

- **`glob`** (required): `fnmatch` pattern over the member names of each zip (`*` also crosses `/`) that picks
  the CSVs, e.g. `Ankara university datasets/MiDeSeC/train images/*.csv`. Take the folder from
  `harness list <zip url>`, which prints the member names. A pattern that matches nothing raises with the
  folders of the zip that hold `.csv` members and how many each holds; a pattern that also matches members
  not ending in `.csv` raises with their names.
- **`image`** (required): the extension, without the dot, of the image that goes with each CSV:
  `<folder>/<stem>.csv` goes with `<folder>/<stem>.<image>`. It decides two things: whose header gives the
  grid, and **the order of the planes**, which is the sorted order of those image names, the zips in the order
  of the urls. That is the order `jpeg-zip-glob`, `jpeg-bmp-tiles-glob` and the other glob readers stack the
  images in, so give the extension of the images the paired raw reads. (Sorting the CSV names instead would
  differ for a stem that is another stem plus a dot and more, such as `a` and `a.d`: `a.csv` < `a.d.csv` but
  `a.d.jpg` < `a.jpg`.) When a CSV has no such image the error lists the extensions found beside the CSVs with
  how many CSVs have each, e.g. `'bmp' (35), 'jpg' (35)`: choose from it.
- **`pair_glob`** (optional): the member pattern of the paired raw, as the raw's binding gives it
  (`params.glob` of `jpeg-zip-glob`, or the part after `::` of a `<zip>::<glob>` url). `open_array` then raises
  unless the members it matches in each zip are exactly the images of the CSVs, listing the members on one
  side only. Without it the only check is that each CSV has its image, and an image without a CSV shows up
  later as a plane-count mismatch between label and raw.

## URLs

Each URL names one zip: a plain `<zip url>`, or `<outer zip url>::<inner zip member>` for a zip nested in
another (an outer member glob is expanded with `io.expand`). Several zips are concatenated in binding order.
The zip is opened once with `io.open` and read by range in `io`'s cached blocks; a zip that cannot be read by
range raises `NeedsFetch` and is staged whole with `io.fetch`.

## What `read` returns

- A pixel belongs to an outline when its **centre** lies inside the closed polygon (even-odd rule), vertex
  (x, y) taken as a point of the continuous image plane in which pixel `(row, col)` spans
  `[col, col + 1) x [row, row + 1)`. A centre exactly on an edge is inside when the interior is to its right
  or below it, so two outlines that share an edge never both claim a pixel.
- Outlines are painted largest first, so where two overlap the smaller one is on top.
- `access` is `plane`: a region of a plane costs parsing and filling that plane's whole CSV (and reading its
  image's header, to check it has the array's (Y, X)); the last plane is kept.
- `voxel_size_nm` is `None`: the CSVs carry no pixel size and the image headers read here give none.

Raised at `read`, naming file and line: a field that is not a number (a header row, an empty field between
numbers), an odd count of numbers, fewer than three vertices, a coordinate outside `[0, X] x [0, Y]` of the
image, more than 65535 lines, an image whose (Y, X) is not the first image's, an image that is neither JPEG
nor BMP.

## What was checked on the example's files

All 50 CSVs of `MiDeSeC/train images` (35) and `MiDeSeC/test images` (15) and their images were read.

- **x first, y second, origin top-left.** The deposit's `.jpg` files carry the outlines drawn in red. Read as
  (x, y), every CSV vertex lies within 2 pixels of a place where `.jpg` and `.bmp` differ by more than 60 grey
  levels (the drawn line), and 90-100% per file lie on a saturated red pixel of the `.jpg`. Read as (y, x), or
  with y counted from the bottom, 1-3% lie near such a place, as any pixel does (1.6%). The mean grey value
  inside the fills is 104 against 165 for the whole images: the outlines enclose dark mitotic figures.
- **The vertex convention.** Coordinates run from 0 to 1024 inclusive on 1024-pixel images, and the red line
  is centred between pixel `x - 1` and pixel `x`: at 99.5% of the integer vertices the `.jpg` differs from
  the `.bmp` at both, and as often at `x - 2` as at `x + 1` (48% and 50%; in y 66% and 67%). That is what
  coordinates of the continuous plane give, not pixel indices.
- **The `.jpg` are not clean images.** In every one of the 50 `.jpg`, the CSV's outlines are painted over the
  pixels in red, about 3 pixels wide (`6368.23.1a4.3.jpg` also has a yellow band along its top rows); no
  `.bmp` has a red pixel at any vertex. `.jpg` and `.bmp` are otherwise the same 1024x1024 picture (mean absolute
  difference 1.4-4.4 grey levels). A raw read from the `.jpg` shows the model the answer; the example binds
  the `.bmp`.
- 163 outlines in all, 2 to 7 per image, 27 to 216 vertices each, every one closed, none overlapping another,
  each filling 273 to 6313 pixels; even-odd and non-zero winding fills are identical on all of them. Along the
  fills' boundary pixels 96-100% touch the red line of the `.jpg` (79% in `6368.23.1a4.3`, whose outline is
  cut by the image's top edge, where no line is drawn).
- `image: bmp` and `image: jpg` give identical planes in the same order here (no stem is another stem plus a
  dot), equal to the file order of `jpeg-bmp-tiles-glob` and `jpeg-zip-glob` on the same folders.

## Known limits

- **The ids are polygon fills, not the annotator's raster.** A rasteriser that includes the outline's own
  pixels (OpenCV `fillPoly`) differs by up to a pixel along the boundary. An outline thinner than a pixel can
  enclose no pixel centre; its id is then absent from the plane.
- Ids are line numbers per file and restart in every plane.
- One class: the files carry no class column, and every outline is whatever the binding's `label_key` says.
- Whether every outline drawn in a `.jpg` has a line in its CSV was not established: a few planes have up to
  134 red pixels that the `.bmp` does not have more than 5 pixels away from every fill, fewer than one drawn
  outline has (300 or more).
- The grid comes from a JPEG or a BMP beside the CSV only (BMP with a 40-byte or later info header); PNG or
  TIFF images need another snippet. The CSV must be UTF-8 or ASCII text with `,` between fields.
- The checks of a CSV's content and of each further image's shape happen at `read`, not at `open`.

## Example

`examples/figshare-29525111-ankara-nusec-mitosec-breast-he.yaml`: the deposit's one 407 MB zip. NuSeC (RGB
TIFF images and float32 nucleus instance masks, train 75 and test 25) is bound with
`tiff-zip-staged-glob-krokicki-53` as in the issue's draft. MiDeSeC is bound as the clean `.bmp` images
through `jpeg-bmp-tiles-glob` (train 35, test 15, `zcyx`) with this snippet's planes as
`manual_gt-mitosis-instance` labels. The example binding's `snippets_commit` is the commit before this
snippet's own (a binding can't name the commit that adds it); a binding written by the worker names a commit
that contains the snippet.
