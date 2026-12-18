# tiff-axis-points-csv-path-manifest-i1080

A raw and its label. Reads grey TIFF pictures and the spot table of each, paired by the rows of a CSV manifest
whose cells are **paths with folders**, on a host whose folders cannot be listed (a HuggingFace dataset repo:
`harness list .../2d/image/` is a 404). Written for the U-FISH `FISH_spots` set.

One snippet reads both, because the manifest is what pairs them: a raw and a label bound with the same urls,
`where` and `count` hold the same rows in the same planes.

The earlier manifest readers (`tiff-csv-manifest-sizes-i515`, `tiff-csv-manifest-pattern-krokicki-21`) take a
cell that is a bare file name and refuse one with a slash. The earlier readers of per-picture point tables
want another line format (`tiff-sem-numbered-points-csv-glob-i490`: `number,x,y`, no header) or a single
three-axis table on a stack and refuse two points in one voxel (`napari-points-csv-tiff-stack-i876`).

## The format

```
2d/meta.csv                 image_path,coordinate_path,simulated,source,num_spots
                            image/RCA_1108.tif,csv/RCA_1108.csv,FALSE,RCA,21
2d/image/RCA_1108.tif       the picture: one grey page
2d/csv/RCA_1108.csv         axis-0,axis-1
                            177.2,317.8
3d/image/rsfish_1.tif       a stack: 32 grey pages
3d/csv/rsfish_1.csv         axis-0,axis-1,axis-2
                            23.828482,61.525057,201.68044
```

- **Manifest.** Comma-separated text. The first line names the columns, each once; `image_path` and
  `coordinate_path` must be among them. Every further line is one picture: both cells are paths below the
  manifest's own folder, with `/` between folders. A cell is percent-encoded into the url segment by segment
  (every character but letters, digits and `._~-`); an empty cell, a leading or trailing `/`, a `.` or `..`
  folder, a backslash or a control character raises. Other columns are read only by `where`. **`num_spots` is
  not read**: it does not always agree with the table (`seqFISH_148`: 0 against 6 rows; `seqFISH_232`: 19
  against 14).
- **Picture.** A TIFF with one series of one sample per pixel, of whole or real numbers, photometric
  MINISBLACK or PALETTE: a single page (tifffile axes `YX`), or a stack with a page per plane (`ZYX`, `QYX`,
  `IYX` or `TYX`; the files do not name the page axis). The samples are returned as stored. Of a PALETTE page
  (ImageJ saved an 8-bit picture with a lookup table: `RCA_1229`, `RCA_580`) that is the grey sample, not the
  table's colour. Any compression tifffile decodes is read (the set has plain strips of either byte order and
  deflate). RGB, channels, several series, or slices and frames together raise and say what the file holds.
- **Spot table.** Comma-separated text. The first line names the columns; `axis-0` and `axis-1` must each be
  there once for a single page (row, column), `axis-0`, `axis-1`, `axis-2` for a stack (page, row, column).
  They are placed by name; other columns (napari's `index`) are not read. A table with an `axis-` column beyond
  the picture's axes raises. Blank lines are skipped. Every further line is one spot; a line with another
  number of cells, or a coordinate that is not a finite number, raises with its line. A table with the first
  line alone is a picture without spots: an all-0 plane.

## What it returns

- **URLs**, one of two forms, told apart by content (a TIFF by its first bytes, a text by its first line):
  - the manifests: one or more plain urls. Their rows are concatenated in the order of the urls and of each
    manifest's lines (not sorted). A picture that two selected rows name raises (`noise/meta.csv` already holds
    the rows of `noise/meta_test.csv`);
  - one picture that no manifest names (`3d/image/rsfish_1.tif`): its TIFF and its table, in either order. The
    table may be left out for `read: image`.
- **Planes.** The array is always `zyx`, `access: plane`.
  - Single-page pictures: one picture per z plane, in row order; shape (rows, height, width) of the **first**
    selected picture. A later picture of another size or page count raises when its plane is read as a raw.
  - A stack: the array is that one stack, (pages, height, width). Stacks differ in size (50x128x128 and
    32x256x256 in the example) and are volumes of their own, so several are not joined along z: with more than
    one row selected the open raises, lists the rows' `image_path` cells and names the `where` that selects one.
- **`read: image`.** The stored samples in the first picture's dtype, native byte order. A picture of another
  dtype raises at read and names its row, unless `dtype` is given.
- **`read: points`.** `uint32`. A pixel holds the 1-based row number of the spot marked there (the first spot
  line of the table is 1, whatever line it stands on) and 0 elsewhere. Numbers restart in every picture.
  The grid is the first picture's.
- **`voxel_size_nm`** is `None`. The pictures come from seven sources and the files do not agree: most state
  no unit, some carry an ImageJ `unit=micron` with a resolution, some a bare resolution without a unit, and the
  stacks the 72 dpi default.

### The rules for a spot

1. **Which pixel.** Coordinates are array indexes with fractions, a whole number being the centre of a pixel
   (many tables hold means of pixel indexes such as `204.357...`, and whole numbers run from `0.0` to `511.0` on
   512 rows). A spot marks the pixel `floor(coordinate + 0.5)` on each axis: `511.0` and `511.4` mark row 511,
   `-0.5` marks row 0, `x.5` goes up.
2. **Outside the grid.** A coordinate below `-0.5` or from `n - 0.5` up (`511.5` on 512 rows) rounds to a
   pixel the picture does not have. Such a spot is refused: the read of that picture's plane raises, counts
   them, shows the first ten with their lines and gives the grid's range beside the table's (an array of one
   picture raises at open). `outside: drop` leaves them unmarked; the other spots keep their row numbers.
   Nothing is moved onto the edge.
3. **Several spots in one pixel.** A pixel holds one number: the **earliest row** of the spots that round to
   it. The later rows are not marked, so their numbers are absent from the label (dense pictures and the
   simulated tables, which repeat rows, have such spots). No row number changes because of it.
4. **`radius`.** With radius r every pixel within r pixels of a spot's pixel on its plane is marked too. A pixel
   in reach of several spots takes the nearest and, of two equally near, the earlier row. Each pixel is decided
   alone, so a region reads as the same pixels of the whole plane.

### What the rules rest on

Read through this snippet from the example set (34 single-page pictures over the seven sources and the noise
subset, with their tables, and two stacks; every plane equal to tifffile's own decode of its file):

- **axis-0 is the row, axis-1 the column.** The mean sample at the marked pixels is far above the picture's
  mean in every picture (ExSeq_1: 605 against 112; RCA_111, 1622 spots: 66 against 6), and at the picture's
  mean with the two axes exchanged (108; 6).
- **A stack's axis-0 is the page.** It runs 0 to 49 on the 50 pages of `simfish_43` and 6.0 to 26.0 on the 32
  of `rsfish_1`; the marked voxels average 8957 against a stack mean of 2086 (2143 with row and column
  exchanged) and 210.8 against 201.2 (201.9).
- **A whole number is a pixel's centre.** Where tables hold fractions, rounding to the nearest index lands on
  brighter pixels than cutting the fraction off (RCA_111: 66 against 36; RCA_158: 157 against 69; ExSeq_4: 1394
  against 1256), and coordinates run from -0.31 to 511.25 on 512 rows, inside [-0.5, 511.5). The dim spots of
  `rsfish_1` do not tell the two apart (210.8 against 212.6).
- **Outside the grid:** none in the 36 tables read (34 pictures, 2 stacks). **Shared pixels:** 8 to 74 spots a picture in three of
  four simulated 2D pictures (their tables repeat rows), 1 in three of four noise pictures, 3 in `rsfish_1`.

## Params

None needs `harness describe`: each error names the choices.

- `read` (must be set): `image` or `points`. Without it the error names both.
- `where`: `{column: value}` or `{column: [values]}`, compared as text against the manifest's cells; a row is
  kept when every named column matches. Use it
  - to divide a manifest whose pictures differ in dtype (in the example `source` ExSeq, MERFISH and seqFISH are
    uint16 and RCA, deepblink, deepspot and simfish uint8) or to bind one raw per source;
  - to select the one row of a stack: `{image_path: image/simfish_43.tif}`.

  A column the manifest lacks raises with the manifest's columns; a value the column lacks raises with the
  column's values and their row counts, which is how the values are found. Quote `'TRUE'`: the cells are text,
  and `2d/meta.csv` writes `TRUE`/`FALSE` where `noise/meta.csv` writes `True`.
- `count`: the number of selected rows. Take it from the open's shape once and pin it, so a changed manifest
  fails the open instead of shifting z.
- `dtype` (`read: image`): a whole-number dtype for an array whose pictures have several; each value is kept,
  and a value that does not fit raises. Left out, a picture whose dtype is not the first's raises at read with
  its row, which shows the column to divide by.
- `outside` (`read: points`): `refuse` (default) or `drop`, rule 2. Choose `drop` after the error showed a few
  spots just beyond an edge.
- `radius` (`read: points`): 0 (default) to 64 pixels, rule 4. The table gives positions and no size.

## Cost

`open_array` reads the manifests and the first picture (its header says the grid and dtype); for an array of
one picture also its table. `read` takes one file per plane: the picture's TIFF for a raw, its table for a
label (the last 8 parsed tables are kept). A file of up to 8 MiB is staged whole, in one request, and stays in
the dataset cache; a longer one is read by range, the pages asked for. A page is decoded whole.

## Limits

- The manifest's columns are `image_path` and `coordinate_path`; a manifest with other names needs another
  snippet.
- Only the first picture is looked at when the array opens. A picture of another shape or dtype further down a
  manifest is found when its plane is read, and the error names its row.
- A label plane does not open its picture: a table is marked on the first picture's grid.
- A stack's spots stay on their own page: `radius` widens a mark in y and x only.
- The stacks of `3d/image/` that no manifest names (41 of the 101) have to be bound by their urls, which the
  host does not list.
