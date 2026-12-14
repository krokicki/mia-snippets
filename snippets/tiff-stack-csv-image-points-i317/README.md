# tiff-stack-csv-image-points-i317

Reads **one multi-page grey TIFF z-stack** (one page per z plane) and, as its label form, **the points that one
CSV manifest shared by many stacks holds for that stack**. Written for the Allen `cardio-classifier-brightfield`
files: 18 fields of view, each a GFP and a bright-field stack (`<ImageName>_gfp.tif`, `<ImageName>_brf.tif`;
tifffile "shaped" files, 50 uncompressed uint16 pages of 1736 x 1776), and one `manifest.csv` for all of them:

```
,Xcoord,Ycoord,Label,Zcoord,ImageName
0,1023,1418,C0_diffuse_other,11,5500000118_63x_20190618_Capture1-Capture2-C2[144]Montage-6
```

The label is a points table, not a mask: it says where an annotator put a point and which class it has, not
which pixels the structure covers.

Urls are plain URLs or zip members (`<zip url>::<member>`). No globs: one array is one stack.

## Image form: `urls: [<the TIFF>]`, no params

- **Array.** `zyx`, z the page, also for a single page (`(1, Y, X)`). Values and dtype are the file's own.
- **What is read.** `open_array` reads the tags only. A page stored raw in one run (uncompressed, not tiled) is
  read by range, only the rows a region needs, and `access` is `chunk`; this is every page of the Allen files,
  where a 256 x 256 crop costs one or two 1 MiB blocks instead of a 6 MiB page. A file with a compressed, tiled
  or scattered page is decoded page by page with tifffile and `access` is `plane`.
- **What is refused.** More than one series, colour samples, or axes other than tifffile's `YX`, `ZYX`, `IYX`
  or `QYX` (a time series, a multi-channel hyperstack): the error names the pages, series, axes and shape found.
- **Voxel size** is `None`: a plain TIFF's resolution tags are a print size (the Allen files say 1/1, no unit).

## Label form: `urls: [<the manifest>, <the TIFF>]`, `params.classes`

The two urls may come in either order; the TIFF is told by its first bytes.

- **Array.** `zyx` with the shape the TIFF's header gives, so it pairs with the image form of the same file. No
  pixel of the TIFF is read.
- **Rows.** The table's columns are found by name in its header line: `Xcoord`, `Ycoord`, `Zcoord`, `Label`,
  `ImageName` (any other column, such as the unnamed running number, is ignored). The rows kept are those whose
  `ImageName` is the TIFF's file name without extension, or without a last `_part`: `...Montage-5_gfp.tif` and
  `...Montage-5_brf.tif` both take the rows of `...Montage-5`, never those of `...Montage-50`. A plain url's
  name is percent-decoded first (`%5B144%5D` is the manifest's `[144]`). A TIFF the table has no rows for
  raises, listing the table's ImageName values with their row counts.
- **Placement.** A point marks the pixel `(row, column) = (Ycoord, Xcoord)`, counted from 0 at the top-left
  corner. Coordinates must be whole numbers inside the image; anything else raises with the line, because it
  means another frame.
- **Zcoord is not a page.** In this manifest it is the same for all rows of one ImageName and numbers the
  images (0..17, the rank of the name among the 18 sorted as text): the annotation was made on a stack of 18
  two-dimensional images, one per field. A point therefore has **no depth**. The snippet checks that the rows
  of its image have one Zcoord value and raises otherwise (a table whose Zcoord varies within an image gives
  each point a page, which is another layout and must not be flattened unseen).
- **Values.** The pixel of a point holds its class id, the 1-based position of its `Label` in `params.classes`
  (`uint8`, `uint16` from 256 classes; bind as `semantic`). 0 is "no point here", not "background". Two rows on
  one pixel: the later row is kept.

## Params (label form only)

- **`classes`** (required for a label): the manifest's `Label` values in id order. Chosen from the snippet's own
  error: without it, or with a value missing, `harness smoke` fails with the table's Label values and their row
  counts, e.g. `'C0_diffuse_other' (596), 'C1_fibers' (727), ...`. Every Label of the table must be listed, also
  those that only other images use, so one list serves every stack and ids mean the same everywhere.
- **`pages`** `[first, last]`, counted from 0 (default: every page). The pages that carry the points; all
  others are 0. Since the table gives no depth, the default marks a point at its (y, x) through the whole stack.
  That is the only placement the files themselves support, but a stack that runs from below to above the cells
  then has class ids on pages that show nothing. To restrict them, look at the stack: take the pages on which
  the annotated structures are in focus (bright and sharp around the points; see "Tested on" for the measure
  used). A value outside the stack raises with the number of pages.
- **`radius`** (default 0): also marks every pixel of the same page within that many pixels of a point's pixel
  (a disc; a pixel in reach of several points takes the nearest). The table states no size, so a disc is a
  drawing aid, not the structure's extent.

## Known limits

- The depth of a point is not in the files. `pages` is a binding author's reading of the image, per stack.
- Whether the coordinates count from 0 or 1 is not stated; they are taken as 0-based (observed X 10..1762 in
  1776 columns, Y 8..1724 in 1736 rows fit both). The possible error is one pixel.
- How the annotated two-dimensional images were made from the stacks (a projection, one slice) is not stated.
- `open_array` walks every page's tags. In tifffile's contiguous stacks they sit at the end of the file (two
  1 MiB blocks for an Allen file); a file with tags between its pages costs up to one block per page at open.
- The whole manifest is read and parsed for each label array (326 kB here).
- Sub-pixel coordinates, tables with other column names, points with a depth, and time or channel axes are
  not read.
- The other 17 fields are not listed by the server (no directory index). Their urls follow from the manifest:
  `<folder>/<ImageName with [ and ] written %5B and %5D>_gfp.tif` and `..._brf.tif`; the "no rows" error lists
  the ImageName values.

## Tested on

`allen-cardio-classifier-actn2-hipsc-cm-3d-points` (examples/), field
`5500000101_63x_20190610_Capture1-Capture1-B4[144]Montage-5`, over S3 by range.

- **Images.** Both stacks open as `zyx` (50, 1736, 1776) uint16, `chunk`, from 1.1 MB each (the first block
  and the 8 kB of tags at the end). Against a copy of each file downloaded whole and read with tifffile: 12
  random 256 x 256 regions, three whole pages (0, 27, 49) and a strided three-page slab are equal, for GFP and
  bright-field.
- **Points.** The manifest has 3,489 rows for 18 ImageNames, five Label values (C0 596, C1 727, C2 688, C3 906,
  C4 572), whole-number coordinates only. This field has 126 rows, all `C4_organized_z_disks`, on 124 pixels
  (two pairs of rows share a pixel, same class): the label holds id 5 on exactly those 124 pixels of each
  marked page and 0 elsewhere, equal to a painting made independently with the csv module.
- **Frame.** Mean GFP value at the points on page 27: 1505, against 668 over the page, 609 to 798 with the
  points moved 40 px up, down, left or right, 585 with x and y exchanged, 1002 and 822 with y or x mirrored. X is
  the column and Y the row, with no flip. Drawn on page 27 the points run along the striated myofibrils.
- **Bright-field.** The manifest names the field, not a channel, so the label form takes the same 126 rows for
  `..._brf.tif` and gives the same planes; the example binds the points to both stacks.
- **Zcoord.** 0 for all 126 rows, while page 0 is empty (mean 123, 99th percentile 171, against 668 and 5532 on
  page 27). Across the manifest each ImageName has exactly one Zcoord, its rank among the sorted names.
- **`pages: [24, 32]`** in the example. For each point, the page on which its 48 x 48 px neighbourhood of the GFP
  stack is sharpest (largest variance of the 4-neighbour Laplacian) lies between 24 and 32 (most often 27); the
  brightest between 24 and 33. Over whole pages sharpness peaks on page 27 and is above half its peak on 25..30.
- **All 18 fields.** The 36 urls built from the manifest's names answer with 308,321,990 bytes each and open as
  `zyx` (50, 1736, 1776) uint16, `chunk`. The 18 labels hold 3,484 marked pixels for the 3,489 rows (five pairs
  of rows share a pixel, each pair of one class), each equal to the independent painting; per id: 1 594, 2 727,
  3 688, 4 906, 5 569.
- **Harness.** `smoke` ok (2,504,369 bytes from an empty cache; warnings only: the record gives the
  labels no dtype). `crop --n 4` made 4 crops, two of them placed on annotations (pages 26 and 32), and `preview` drew
  the points on the z-disks.
- **Synthetic files** over a local range server, through the loader: little- and big-endian, BigTIFF, ImageJ
  and plain multi-page stacks, several strips per page, deflated and tiled pages (decoded whole), a single
  page, float pixels, stored and deflated zip members, `radius`, more than 255 classes, and each error above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
