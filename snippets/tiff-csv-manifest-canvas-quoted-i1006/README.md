# tiff-csv-manifest-canvas-quoted-i1006

Reads a set of single-page TIFF files whose names are the rows of a **CSV manifest**, one file per z plane, grey
(`zyx`) or colour (`czyx`), where a name may hold spaces, parentheses or any other character a url has to escape.
It is for a dataset whose folders cannot be listed (a HuggingFace dataset repo: its `tree/` page is not a
directory index and `resolve/main/images/` answers 404) but which ships a table of its files.

It is `tiff-csv-manifest-canvas-i291` with three differences: a name is **percent-encoded** into the url (that
snippet refuses every name with a character outside letters, digits and `._~-`), only the strips that hold the
rows asked for are decoded (that snippet decodes every file whole), and a param that does not fit raises with what
the manifest offers. The params and what they mean are otherwise the same, so a binding moves over unchanged.

**This snippet adds pixels the files do not hold** when the files of an array differ in size: an array has one
shape, so every plane is a canvas of `params.canvas` (height, width), with the file's pixels unchanged at its top
left and 0 beyond them. See *What the fill means*. Files of one shape, with that shape as the canvas, get no fill.

- **URL.** One plain url: the manifest, a CSV with a header line (UTF-8, comma separated, quoted cells allowed).
  No glob, no zip member.
- **`column`** (required). The header of the column that holds each file's name. The name goes into the url
  percent-encoded: every character but letters, digits and `._~-` becomes `%XX` of its UTF-8 bytes, so
  `test-A3_03_1_1_Phase Contrast_001` is asked for as `test-A3_03_1_1_Phase%20Contrast_001` and
  `Position(14)0000(1)` as `Position%2814%290000%281%29`. A `%`, `#`, `?` or `+` in a name is encoded too, so a
  name is always one path segment below the manifest's folder and cannot point the reader elsewhere. A name that
  is empty, `.` or `..`, or holds a slash, a backslash or a control character raises. A name that occurs twice
  among the selected rows raises. A column the manifest does not have raises with the manifest's columns.
- **`files`** (required). The path of a row's file relative to the manifest's folder, with `{name}` once where
  the row's name goes: `images/{name}.tif` for the raw, `masks/{name}.tif` for its labels. No `..`, no leading
  `/`, no scheme: the files are below the folder the manifest is in, on its host.
- **`where`**. `{column: value}` or `{column: [values]}`. A row is read only when its cell in every named column
  is the value, or one of the values, compared as text (`{source: deepsea_phase, image_shape: "(904, 1224, 3)"}`).
  A value that the column does not hold raises with the column's values and how many rows have each (the first
  40), which is how the values are chosen.
- **Order.** The selected rows are sorted by name as strings, whatever the manifest's row order. z index k is the
  k-th name. A raw and its labels take the same `column`, `where`, `shape_column`, `canvas`, `oversize`,
  `larger_than` and `count` and differ in `files` only, so they hold the same rows in the same order: plane k of
  the label is the mask of plane k of the raw.
- **`canvas: [height, width]`**. The shape of every plane. A file of `h x w` occupies rows `0..h-1` and columns
  `0..w-1`, so pixel (y, x) of a plane is pixel (y, x) of its file, and every other pixel is 0 (in every
  channel). A file taller or wider than the canvas raises; nothing is cropped. It may be left out with
  `shape_column` when the selected rows all have one shape, which is then the canvas. Left out otherwise, the
  error lists the sizes of the selected rows with their row counts (or, without `shape_column`, the manifest's
  columns).
- **`shape_column`**. The header of a column that holds each file's shape as text: `(h, w)`, `(h, w, samples)`,
  `[h, w]` or `hxw`; height and width are the first two numbers. With it the canvas is checked against every
  selected row when the array is opened, and each file is checked against its row when it is read: a file whose
  height or width is not the manifest's raises. The masks of a `(h, w, 3)` image are checked against `(h, w)`.
- **`oversize: skip`** and **`larger_than: [height, width]`** (both need `shape_column`). They divide the rows of
  one manifest by size, so that each array's canvas is close to its files. `oversize: skip` leaves out the rows
  that do not fit the canvas instead of raising. `larger_than` leaves out the rows that fit in the given box
  (height <= its height and width <= its width). A chain of arrays, each with `larger_than` the previous one's
  canvas and all but the last with `oversize: skip`, holds every row exactly once when the canvases grow in both
  directions; when they do not (a landscape and a portrait canvas), add up the `count`s to see that no row is
  left out.
- **`count`**. The number of planes after `where`, `oversize` and `larger_than`. Open fails on another number and
  says how many rows are selected, so a manifest that changed is noticed instead of shifting z.
- **Files.** Single-series, single-page TIFF, `YX`, or `YXS`/`SYX` (colour). The first file (by name) decides the
  array: its dtype, and whether there is a `c` axis and how long it is. Every other file must have the same dtype
  and number of samples, or its `read` raises and names both files. A big-endian file is read in the machine's
  byte order.
- **Axes.** `zyx` for grey files, `czyx` for colour files, with the stored samples as c in file order (R, G, B).
  Colour is never reduced to one channel, also when the three samples are equal (as in the DeepSea images of the
  example, grey pictures stored as RGB). Always a z axis, also for one file. **Voxel size:** `None`: the
  manifest's files state none (their resolution tags are the writer's default 1).
- **What is read.** `open_array` stages the manifest and reads the first file's TIFF header (a file of up to
  1 MiB is staged whole for it, a longer one costs its first block). `read` decodes the rows it is asked for: of
  a file stored in strips (grey, or colour with the samples of a pixel together) the strips that hold those rows,
  and of an uncompressed one those rows alone; a tiled file, or one with a plane per sample (`SYX`), is decoded
  whole. The strips decoded of the last file read are kept, so the channels of one colour plane cost one decode.
  A file of at most 8 MiB is staged whole with `io.fetch` (one request; it stays in the dataset cache), a longer
  one is read by range. A region that lies wholly below a file whose height the manifest gives opens no file.
- **Access.** `plane` when the first file is staged whole or is one compressed strip (any region then costs the
  file), `chunk` when it is longer than 8 MiB and in strips (a region costs the blocks that hold its strips).

## What the fill means

- The 0 beyond a file's height and width is not data. In a raw array it is black that the image does not hold;
  in a label array it reads as background, although nothing is known there. A raw file may hold real 0 pixels
  too, so fill cannot be told from data by its value: a plane's file extent is the manifest's shape for its row.
- The harness draws crops anywhere on the canvas, so a crop near the bottom or right edge of a plane can show a
  file's edge with black beside it, and its intensity stretch then includes the fill. A crop that holds fill only
  is constant, and the harness's content filter drops it.
- Keep each canvas tight: the largest height and the largest width among the array's files, no more, and divide
  a manifest whose files differ much in size with `where` on the shape column, or `oversize` and `larger_than`.
- The planes are independent images. z is the order of the names, not depth.

## Choosing params

Nothing here needs `harness describe`: the snippet's errors say what the manifest offers.

- `column`, `files`: from the manifest's header (a wrong `column` lists the columns) and the dataset's layout;
  the record's sample urls show the path. A wrong `files` is a 404 on the array's first file at open.
- `where`: one array per group of files that share dtype and colour, and best one shape. A value that is absent
  lists the column's values with their row counts.
- `canvas`, `oversize`, `larger_than`: open with `shape_column` and no `canvas`: rows of one shape open as they
  are, and rows of several shapes raise with every size and its row count, the largest height and the largest
  width. Without a shape column the canvas has to be known from elsewhere, and a canvas that is too small is
  found only when the file that does not fit is read; `tiff-csv-manifest-sizes-i515` measures such files (grey
  ones) instead.
- `count`: the shape the array opens with (its z length), or the count the errors above give.

## Known limits

- The fill, above.
- The file urls are not binding urls: they are made from the manifest. `crop.json` and the stage's provenance name
  the manifest (with its validators), the binding's params and the plane index, not the file; the file of plane
  k is the k-th selected name in string order. `harness fetch` and the prefetch of `harness stage` stage the
  manifest alone; the files are staged when they are read. An offline job (a re-stage from the dataset cache)
  finds the manifest and every file of at most 8 MiB that an earlier job with that cache read, and raises
  `HostNotAllowed` at the first plane it has not.
- A url that names a branch (`resolve/main/`) follows the branch. `count` and `shape_column` notice a manifest
  whose rows or shapes changed; a file replaced by another of the same shape is noticed only by its validators.
  A HuggingFace url can name a commit instead (`resolve/<sha>/manifest.csv`), which pins the manifest and the
  files.
- A manifest row is trusted to have a file. A row without one (a manifest that lists more than the repo holds)
  is a 404 when its plane is read, or at open when it is the first; leave such rows out with `where`, or name a
  table that lists the published files only.
- Only the first file's header is read at open. A file of another dtype or number of samples, or (without
  `shape_column`) one larger than the canvas, raises when it is read.
- One manifest per array, one file per row, TIFF only; no multi-page files, pyramid levels, PNG or JPEG. A
  palette TIFF is read as its indices. Tiled files and files with a plane per sample are decoded whole.
- Each file costs a HEAD and a GET (on HuggingFace each is a redirect first), so an array of thousands of small
  files is thousands of requests, and the host's rate limit sets the pace.
- `where` compares text exactly: `(904, 1224, 3)` is not `(904,1224,3)`.

## Example

`examples/hf-einarolafsson-live-cell-segmentation-transmitted-light.yaml`: the HuggingFace dataset
`einarolafsson/live-cell-segmentation-dataset`, 11,007 transmitted-light images of cultured cells and yeast from
14 sources with one instance mask each (`images/<source>/<name>.tif`, `masks/<source>/<name>.tif`), named by
`manifest.csv` (columns `name`, `source`, `image_shape`, `n_objects`, ...). The binding reads all 11,007 pairs as
24 raw and 24 label arrays. Arrays 0-21 (7,854 pairs) are the issue's draft, read by
`tiff-csv-manifest-canvas-i291` and `tiff-csv-manifest-sizes-i515` as before. Arrays 22 and 23 are this
snippet's: the 2,010 DeepSea pairs of 904x1224, whose names all hold spaces
(`deepsea_phase__test-A3_03_1_1_Phase Contrast_001`), and the 1,143 of 1024x1344, 59 of which hold parentheses
(`deepsea_phase__test-Ash20141014-ESCs-2i-2nd-0001_Position(14)0000(1)`). The images are RGB uint8 (`czyx`, three
equal samples), deflate in strips of 16 or 17 rows; the masks are grey uint16 (`zyx`). Each array holds files of
one shape, so there is no fill.

Tested through the harness's loader and `io`: the three files the issue names, in its order, an ordinary name
(`deepsea_phase__test-A11_z002_c001`), one with spaces and one with parentheses, image and mask each, were read
whole and by box, channel, row and step, and compared with tifffile decodes of the same files downloaded apart:
every value is equal, and a box of 256 rows decoded 17 of an image's 64 strips. All 3,153 masks of arrays 22
and 23 were then read through the snippet (20 MB): every name resolves, every mask is uint16 with the height and
width of its manifest row, and its ids are 1..N without gaps with N the manifest's `n_objects` (1 to 50). 137 of
the images were read (all 59 with parentheses, 51 with spaces, 27 others; RGB uint8 with three equal samples).
HuggingFace answered that sweep with 429 several times; `io` waits as the host asks. `harness smoke` passes on
the whole binding and `harness crop --n 4` on arrays 22 and 23, where the mask outlines lie on the cells. The fill,
the size classes, tiled, uncompressed, big-endian and plane-per-sample files, a 9 MB file read by range, names
with `%`, `#`, `?`, `+`, quotes and non-ASCII letters, and every error were exercised on synthetic files over a
local server. The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't
name the commit that adds it); a binding written by the worker names a commit that contains the snippet.
