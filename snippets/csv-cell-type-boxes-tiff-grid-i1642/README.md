# csv-cell-type-boxes-tiff-grid-i1642

Reads the boxes of **one image's CSV table** as a label on the pixel grid of that image: `yx`, each row's box
filled with the id of its class (`boxes: semantic`, `uint8`) or with its row's number (`boxes: instance`,
`uint32`). The table names no image and states no image size, so an array is one table together with the image
it belongs to, a TIFF, of which only the header is read.

It was written for the Pan-Tumor T-Lymphocyte Detection Dataset (Zenodo 7500843): 92 regions of CD3-stained
slides, each a tiled RGB BigTIFF `<TYPE>_<NN>.tif` of its own size (about 2,200 pixels a side and not all
square: `GC_16.tif` is 2243 rows by 2250 columns), and beside it the cells marked on it, `<TYPE>_<NN>.csv`, or, for the 20 regions that three pathologists
annotated, `<TYPE>_<NN>_raterA.csv`, `_raterB.csv`, `_raterC.csv` and `_consensus.csv`:

```
Cell Type,XMin,YMin,XMax,YMax
Other cell,65.0,0.0,103.0,9.0
Other cell,142.0,0.0,172.0,9.0
CD3+ immune cell,911.0,0.0,944.0,21.0
```

The snippets that draw table boxes on an image did not fit: `csv-filename-boxes-plane-files-i891` and
`csv-box-rows-tiff-grid` find a row's image by a file-name column, and `csv-box-columns-image-planes-i537` takes
the grid from columns that state the image size. This table has neither.

## What it reads

- **URLs.** Two: the table and the image, in either order. Which is which is told by their first bytes (the
  image starts as a TIFF does), not by their names. Each is a plain url or a zip member (a deflated member is
  staged whole). No globs: one array is one table with one image.
- **Table.** UTF-8 (a BOM is read), comma-separated, with a header; CRLF or LF line ends; empty lines are not
  rows. The columns are found by their headers, in any order, other columns ignored:
  - `XMin`, `YMin`, `XMax`, `YMax`: the edges of the row's box. The headers are compared without case, spaces,
    `_` and `-` (`xmin`, `X_Min`); each must occur once.
  - `Cell Type`, or the header given as `class_column`: the row's class as text. Read with `boxes: semantic`
    only.
- **Boxes.** A box is the pixels **[YMin, YMax) x [XMin, XMax)**: rows `YMin` to `YMax - 1` and columns `XMin`
  to `XMax - 1`, x across and y down, counted from 0 at the top left. The numbers are edges, not pixel indices:
  in every table read the smallest `XMin` and `YMin` are 0, and in the table of each region whose image header
  was read the largest `XMax` and `YMax` are exactly the image's width and height (2189 and 2189 for
  `HNSCC_08`, 2250 and 2243 for `GC_16`), so a box at the right edge ends at `XMax = width`. The edges of these
  tables are whole numbers written as `65.0`; a fractional edge takes every pixel the box reaches into
  (`floor` of the lower edge, `ceil` of the upper).
- **Every box lies within the grid.** A row with `XMin < 0`, `YMin < 0`, `XMax > width` or `YMax > height`
  raises: the table is then not of this image. Nothing else ties a table to its image, and the regions differ
  in size, so this is the one check there is on the pairing; it does not catch a table bound to a larger image.
  A row without area (`XMin >= XMax` or `YMin >= YMax`) or with a cell that is not a number raises with its line.
  No table of the deposit read here has such a row.
- **Values.** `boxes: semantic`: the 1-based position of the row's class in `classes`. `boxes: instance`: the
  1-based number of the row among the table's data rows, in table order (row `k` is line `k + 1` of a table
  without empty lines). 0 is background.
- **Overlap.** Where boxes overlap, the smaller one is on top; of two of one area, the later row. A box that
  lies wholly under smaller ones has no pixel of its own (in `HNSCC_08.csv`, where 423 of the 966 boxes
  overlap another, that happens to no row).
- **Grid.** Height and width of level 0 of series 0 of the TIFF, as tifffile lists it: the page
  `tiff-tiled-http` reads. The deposit's files hold six pages, the image and five reduced copies of it (2189,
  1094, 547, 273, 136 and 68 pixels a side in `HNSCC_08.tif`, the copies flagged as reduced), which tifffile
  lists as one series of six levels. A TIFF whose series 0 is several pages (a stack or a movie) raises with
  its axes and shape: a table of one image states no page for a box.
- **Array.** `yx`, access `chunk`: the boxes are in memory after open, and a read paints the boxes that its
  region touches. `voxel_size_nm` is what `tiff-tiled-http` states for the same file, the OME header's
  `PhysicalSizeX/Y`, and `None` for a TIFF without one, as the deposit's are (their resolution tags say 10
  pixels per centimetre, which is not the pixel size; the record states 230 nm).

## Choosing params

| param | when | chosen from |
| --- | --- | --- |
| `boxes` | always | `semantic` where the record's label is the cells' classes, `instance` where each cell is to be its own id |
| `classes` | `boxes: semantic` | the values of the class column, in the order of the record's classes; the same list for every table of a dataset |
| `class_column` | `boxes: semantic`, when the class column is not `Cell Type` | the table's header |

Nothing has to be known about the files beforehand, and no other tool is needed. What a binding lacks is said
by the error that `harness smoke` shows:

- without `boxes` (or with another word): the table's columns, each with its values and their row counts where
  they are few (`'Cell Type': 'CD3+ immune cell' (x60), 'Other cell' (x258), 'Tumor cell' (x648)`) and examples
  where they are many;
- `boxes: semantic` without `classes`, or with a list that lacks a value the table holds: the column's values
  with their row counts, the values not named and the line of the first. A listed value that the table lacks is
  allowed, so one list serves the tables of all regions;
- a `class_column` (or the default `Cell Type`) that is not the header of one column: the table's columns as
  above;
- a table without exactly one of each edge column: the same list of columns;
- `classes` or `class_column` with `boxes: instance`: refused, since they would not be read;
- urls that are not one table and one TIFF: what was given.

For Zenodo 7500843 the classes are `[CD3+ immune cell, Tumor cell, Other cell]`, the three values of the
`<TYPE>_<NN>.csv` and `_rater*.csv` tables, in the order of the record's classes. The `_consensus.csv` tables
hold a fourth value, `Diverse` (117 of the 1,062 rows of `GC_16_consensus.csv`). The deposit does not say what
it means; it occurs in the consensus tables only, so it is presumably a cell on whose class the three
pathologists did not agree. A consensus table bound with the three classes raises and lists it; bound with
`[CD3+ immune cell, Tumor cell, Other cell, Diverse]` it reads, and the ids 1 to 3 stay those of the other
tables. `Diverse` is then a class id of its own, 4, not background: the box holds a cell. What the fourth id
means is for the binding's reasons to say.

## What open and read cost

- **Open:** the table whole (25 to 100 kB in this deposit; a file over 64 MiB is refused) and of the image the
  header and the IFDs of its pages: 1 MiB blocks, the ones `tiff-tiled-http` fetches when it opens the same file
  as the raw, so a job that reads both pays for them once.
- **Read:** no bytes. A region is painted from the boxes that reach into it.

## Known limits

- The label is **filled rectangles**, not cell outlines: a box holds its cell and some of what surrounds it,
  and where cells are dense the boxes overlap (the smaller one is on top).
- **What a box is differs between the deposit's three kinds of table**, and the snippet draws each as it is
  stated. The 72 `<TYPE>_<NN>.csv` tables hold boxes around cells (6 to 143 pixels wide, median 28). The 60
  raters' tables hold a marker of 5 x 5 pixels on each cell (all 73,587 rows but one, which is 4 x 3), and the
  20 consensus tables a square of 25 x 25 pixels (all 27,918 rows): points, written as boxes of one size. A
  label of those is a small square on each cell and says nothing of the cell's extent.
- **The pairing of table and image is the binding's claim.** The table names no image. In this deposit the
  table of `<TYPE>_<NN>.tif` is `<TYPE>_<NN>.csv` or `<TYPE>_<NN>_<rater or consensus>.csv`; the snippet does
  not read names, and refuses only a table with a box outside the image.
- One table and one image per array. A set of regions is one raw and one label per region; the deposit has no
  directory index to glob, so a binding of all 92 regions needs their urls (the file list of
  `https://zenodo.org/api/records/7500843` names them).
- `boxes: instance` numbers the rows of one table. The numbers say nothing across tables: row 5 of rater A's
  table and row 5 of the consensus are not one cell.
- Rows are not filtered, and a box stated twice is drawn twice, the later row on top. With `boxes: instance`
  the earlier row then has no pixel; with `boxes: semantic` a box stated under two classes has the class of
  its later row. Both occur in the raters' tables of this deposit and in no other: 44 boxes are stated more
  than once under one class (six tables, 17 of them in `NSCLC_19_raterA.csv`), and 12 under two classes
  (`NSCLC_18_raterA.csv` 2, `NSCLC_19_raterA.csv` 7, `NSCLC_20_raterB.csv` 2, `TNBC_16_raterA.csv` 1; for
  example lines 483 and 485 of `NSCLC_18_raterA.csv`, a tumor cell and then a CD3+ immune cell at
  1216, 1238, 1221, 1243). The snippet does not report them.
- A comma-separated table only; the header names of the edges are fixed (up to case, spaces, `_` and `-`).
- That the numbers are pixel edges of the full-resolution page is read from the data (above, and the checks
  below), not stated by the deposit.

## Example

`examples/zenodo-7500843-pan-tumor-cd3-lymphocyte-detection.yaml`: the region `HNSCC_08`, the image as the raw
(`tiff-tiled-http`, `cyx` 3 x 2189 x 2189 `uint8`) and the 966 rows of `HNSCC_08.csv` as a semantic label
(1 = CD3+ immune cell, 60 boxes; 2 = tumor cell, 648; 3 = other cell, 258).

What was checked, through the harness's `io` and loader:

- `harness smoke`: ok, raw `[3, 2189, 2189]` and label `[2189, 2189]`, 3,413,485 bytes fetched from an empty
  cache for both; the one warning is that the record gives no dtype for a table (`label 0: dtype uint8 is not
  the record's ['unknown']`).
- Pixels of `HNSCC_08`, the whole image read through `tiff-tiled-http` and the label through this snippet. CD3
  is stained brown and the other nuclei blue; with brown measured as red minus blue, the pixels under the
  CD3+ boxes are at +21.8, those under the tumor and other boxes at -30.7 and -27.7, the background at -4.5;
  and the boxes are darker than the background (255 minus the mean of the channels: 133.5, 85.2 and 84.3 against
  57.0). With x and y exchanged, with either axis flipped, or with the edges halved, all four are alike (brown
  -9 to -14, dark 61 to 70): the boxes then lie on nothing. Shifted by 8 pixels the contrast is lower, by 40
  pixels it is gone. With `boxes: instance` all 966 rows are present in the label, and a third of the pixels
  (33.2 %) are in a box.
- Edges against image sizes. The headers of seven images were read (`HNSCC_08`, `GC_01`, `GC_02`, `GC_03`,
  `GC_16`, `GC_17`, `GC_18`): in each region's table (the consensus table where there are raters) the largest
  `YMax` and `XMax` are the image's height and width, also where the two differ (`GC_16` 2243 x 2250, `GC_17`
  2245 x 2237, `GC_18` 2215 x 2212), which also says that x is the columns. The raters' own tables stay inside
  (`GC_16_raterA.csv`: 2215 and 2218). For the images whose header was not read, the tables agree with that
  among themselves: in each of the 72 `<TYPE>_<NN>.csv` tables the largest `XMax` and `YMax` are one number
  (2157 to 2263), and in all 20 regions with raters no rater's edge passes the largest of the consensus table.
- Tables. All 152 tables of the deposit were fetched (72 `<TYPE>_<NN>.csv`, 60 of raters and 20 consensus
  tables; 203,072 rows, 647 to 2,624 a table: 98,445 tumor, 69,713 other, 32,656 CD3+ and 2,258 `Diverse`). On
  each, over a local range server with a TIFF of the image's size (where its header was read, else of the
  table's largest edges), the whole label equals an independent rasterisation in both modes, and a consensus
  table bound without `Diverse` raises and lists it. Every one has the header `Cell Type,XMin,YMin,XMax,YMax`
  and CRLF line ends; every edge is a whole number, none negative, and no row is without area. The class
  values are the three named above, and `Diverse` in the consensus tables only.
- Regions of the label on `HNSCC_08.csv`: 60 random boxes with steps, single indices, negative indices, a
  reversed axis and empty slices equal the same part of the whole label; an index outside raises `IndexError`.
- Variants and refusals on made-up tables: the urls in either order, a BOM, LF line ends, an empty line, other
  spellings of the edge headers, another class column, fractional edges, two boxes of one area, a table without
  rows (a label of zeros), table and image as zip members (stored and deflated), a grey image, an OME-TIFF with
  a pixel size, and every error named above (a missing or wrong `boxes`, `classes` and `class_column`, a box
  outside the grid or without area, a cell that is not a number, a table of another form, two tables or two
  images, a TIFF of several pages).
- `harness crop --n 4`, `preview`: four crops of 256 x 256, each holding boxes (ids 1, 2 and 3 in the first,
  2 and 3 or 2 alone in the others); in the overlays the boxes frame the stained cells. `harness verify` found
  the PNGs and boxes in order; its one complaint, `crop.json has no licence`, comes from the record excerpt of
  the issue, which carries no licence field.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
