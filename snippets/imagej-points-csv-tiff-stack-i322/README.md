# imagej-points-csv-tiff-stack-i322

Reads a **TIFF stack** and the **ImageJ multi-point results tables** counted on it:

- **one url, the TIFF**: the stack itself, `zyx` (a page per z plane) with the file's dtype;
- **two urls, a CSV table and the TIFF it was counted on**: the table as a label on the stack's grid, `zyx` with
  the stack's shape. Row `n` of the table (1-based, the header not counted) marks one voxel with `n`; every
  other voxel is 0. It is a points table drawn on a grid, not a mask.

Written for BBBC044 (presynaptic puncta counted by two experts on confocal stacks), where the catalog's point
readers place a table on a single 2D image only.

## URLs

Each is a plain URL or a zip member `<zip url>::<member>`. No globs.

- **Stack:** exactly one url. **Label:** exactly two, in either order. The files are told apart by their first
  bytes (the TIFF magic; the other file must be text), never by name.
- A file that cannot be read by range (a deflated zip member, a server without Range) is staged whole with
  `io.fetch`. For a label only the TIFF's header is used, but a deflated stack is still staged whole once; `io`
  keeps it and the raw of the same binding uses the same copy.
- **Two annotators of one stack are two arrays.** A table is one annotator's points; the snippet takes one table
  per array and does not merge tables. Bind each table as its own label, both with `pairs_with` the same raw.
  The binding schema refuses one `label_key` twice on a raw, so the two labels need different keys; the example
  puts the annotator into the key's class word (`manual_gt-synapse_expert1-points`, `..._expert2-points`). That
  naming is the binding's choice, not something the snippet reads.

## The stack (one url)

- The first series of the TIFF, read with `tifffile`. Its axes must be a z stack of single-sample planes: `ZYX`
  (tifffile's `Q` and `I` count as z) gives `zyx`, one page gives `yx`; size-1 axes other than y and x are
  dropped. Channels, RGB samples and time points are refused at open with the file's axes and shape.
- Plane `z` is page `z`, decoded whole when any part of it is asked for; only the planes asked for are decoded.
- `dtype` is the file's. `access` is `plane` when the file is read by range, `file` when it was staged whole.
- **Voxel size**: ImageJ's calibration, when its unit is a length (`micron`, `um`, `µm`, `nm`, `mm`): y and x
  from the `YResolution`/`XResolution` tags (pixels per unit), z from `spacing`. Otherwise `None`. OME metadata
  is not consulted.
- An ImageJ stack over 4 GB (one IFD for all planes) is refused at open; `tiff-zip-member-4` reads those.

## The table (two urls)

- **File.** Comma-separated text, UTF-8 (a BOM is skipped), `\n` or `\r\n`, blank lines skipped. The first line
  names the columns, as ImageJ's Results table is saved: the tested files start ` ,X,Y,Slice,Counter,Count`
  (expert 1) or ` ,X,Y,Slice` (expert 2), the first column being the row number. Columns are found **by name**
  (spaces around a name ignored, case kept): `X`, `Y`, and `Slice` when the grid is a stack. Every other column
  (the row number, `Count`, `Area`, `Mean`, ...) is ignored; `Counter` is read only for `params.counter`. A
  table without `X` or `Y`, or without `Slice` on a stack, raises at open with the columns it has. A table with
  no `Slice` column is accepted on a one-page TIFF (ImageJ writes `Slice` only for stacks).
- **Placement.** Row `n` marks plane `Slice - 1`, row `floor(Y)`, column `floor(X)`. `X` and `Y` are **pixels of
  the stack**, x along the width and y down the height from the top-left corner, sub-pixel (a click on a zoomed
  image), pixel `k` covering `[k, k + 1)`. `Slice` is ImageJ's 1-based stack position and must be a whole number.
- **Ids.** The row's 1-based position among the table's data rows, which in the tested files is also the value
  of the first column. `uint16`; `uint32` for a table of more than 65,535 rows.
- **Every row is checked at open** (the table is a few kB of text and is read whole, at most 64 MiB): a cell
  that is not a finite number, a fractional `Slice`, or a point outside the grid (`X` not in `[0, width)`, `Y`
  not in `[0, height)`, `Slice` not in `1..planes`) raises, with the count and the first rows for points
  outside. A table that belongs to another stack or is in other units therefore fails at open, not as a shifted
  label, as long as some point leaves the grid.
- **Rows in one voxel.** The earlier row keeps the voxel. A row that repeats an earlier one (the tested tables
  have such rows: the same X, Y and Slice listed again) therefore marks nothing new. After open the array has `n_points`
  (rows marked) and `n_hidden` (rows whose voxel an earlier row holds).
- **`access: file`.** The table is parsed at open and kept as a list of voxels per plane; `read` builds only the
  region it is asked for (the bounding rows and columns of the selection, on the planes selected) and costs no
  bytes.
- **Voxel size**: the stack's, read from its header as above; the table states none.

## Params (both for a table; refused with the stack alone)

- `radius` (int, optional, default 0): `0` marks exactly the voxel that holds a point. With `r > 0` every pixel
  **of the point's plane** whose pixel distance to the point's pixel is at most `r` is marked too (a disc
  `2r + 1` pixels across; other planes are untouched). A pixel in reach of several points takes the nearest, the
  lowest row number on a tie. Discs are clipped at the image edge. The table gives no sizes, so a disc is a
  drawing aid chosen by the binding, not the object's extent. Chosen without looking at the file: leave it out
  unless the consumer needs marks larger than a pixel, and say why in `reasons`.
- `counter` (int, optional): a value of the table's `Counter` column, the category of ImageJ's multi-point tool
  (0 for the first). Only rows with that value are marked, each still with its row number in the whole table.
  Without it every row is marked, whatever its `Counter`. How it is chosen: set it only when the points of one
  table belong to several categories that must not share a label; setting it to a value no row has (or on a
  table without the column) raises with **the values the column holds and their row counts**
  (`no row has Counter 5; the column holds 0 (2 rows), 1 (1 rows)`), which is the list to choose from.

Nothing here needs `harness describe`.

## Known limits

- *X and Y are taken as pixels.* ImageJ writes `X` and `Y` in the image's calibrated unit when the image the
  points were measured on has a spatial calibration. The tested tables are in pixels although the original
  stacks and the expert overlays are calibrated in microns; the files do not say why. A table in microns
  would land, wrongly, in the top-left corner of the grid without leaving it; the snippet cannot tell, so check
  the range of `X` and `Y` against the frame before binding (here X reaches 962 of 1024 pixels; the frame is
  58.7 µm wide).
- *Sub-pixel convention.* `floor` takes a coordinate as a position on the pixel lattice with pixel `k` covering
  `[k, k + 1)`; on the tested files this is the pixel of the point ROI stored in the expert overlay (see the
  example). A table written with integer coordinates at pixel centres would be at most one pixel off.
- *A point is one voxel on one plane.* An object that spans several planes is marked on the plane the annotator
  clicked; `radius` widens the mark in y and x only.
- The table's other columns are not used: no class per row beyond the `counter` filter, no `Ch` or `Frame`
  (hyperstacks are refused by their axes), no measurements.
- Quoted fields are read (`csv`), but separators other than a comma and tables without a header line are not.
- One table per array, one stack per table; no globs.
- The stack form decodes a page whole for any region of it, reads only the first series, and does not read
  one-IFD stacks over 4 GB, OME voxel sizes, channels or RGB (`tiff-zip-member-4` does).
- Not exercised on real files: a one-page TIFF with a table without `Slice`, a table over 65,535 rows, `counter`
  on a table with several counters, and a stack read by range (the tested members are all deflated). These
  paths were run on synthetic files only.

## Example

`examples/bbbc044-hippocampal-presynaptic-puncta.yaml`: the 12 original stacks of BBBC044 (`originals/{vgat,
vglut1}/<stack>.tif`, ImageJ `ZYX` (15, 1024, 1024) uint8, 57.299 x 57.299 x 140 nm, deflated zip members) as
raws, and the 24 expert tables `validated/csv_points/{vgat,vglut1}/<stack>_expert{1,2}.tif.csv` as labels, two
per raw. Checked on these files, through the harness loader:

- the stack form equals `tifffile`'s own read voxel for voxel on two stacks, whole and on random regions;
- each of the 24 labels equals an independent parse of its table (voxel `(Slice - 1, floor(Y), floor(X))` holds
  the row number), whole and on random regions (ints, slices, steps, reversed); discs of radius 1 and 4 equal a
  brute-force painter on four tables;
- 4,977 rows in all, 4,955 marked voxels: 22 rows repeat an earlier row exactly (10 of them in
  `vGlut1_X10_Y24_expert1`, whose 31 rows are the 21 points `experts_count.csv` states);
- the frame: the expert overlays `validated/{vgat,vglut1}/<stack>_expert<k>.tif` are the same grid (the original
  stack as the red sample) and carry the clicks as ImageJ point ROIs with their slice in the TIFF's metadata.
  For three of the four overlays compared the ROIs' `(slice, floor y, floor x)` are exactly the table's rows
  (78, 285 and 42 points); in the fourth every row has an ROI on its slice within a pixel. The raw's mean in a
  5 x 5 window at the marked voxels is 83.9 (expert 1) and 70.3 (expert 2), against 53.6 and 48.4 with z
  reversed and 40 to 50 with x and y exchanged, an axis mirrored or the points moved 15 px; as read is the
  brightest of these in all 24 tables;
- `harness smoke` passes (12 raws, 24 labels, all `[15, 1024, 1024]`; the only warnings are the labels' dtype
  against the record's `unknown`), and `harness crop --n 4` writes four crops with both labels.

The experts counted inside one rectangle per stack, so 0 outside it means "not annotated"; the binding's
`reasons` say where the rectangle is recorded. The example binding's `snippets_commit` is the commit before
this snippet's own (a binding can't name the commit that adds it); a binding written by the worker names a
commit that contains the snippet.
