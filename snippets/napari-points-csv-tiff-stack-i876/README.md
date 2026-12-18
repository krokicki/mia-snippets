# napari-points-csv-tiff-stack-i876

A label only. Reads the points of **one napari points table** (a CSV with a header) and marks them on the grid of
the **multi-page TIFF stack** they annotate, as a `zyx` label of the stack's shape: 0 for background and, at each
point's voxel, the point's 1-based row number. Written for issue 876 (Zenodo 19351593, nucleus centroids annotated
by hand in napari on 12 light-sheet volumes of bladder and lymph node), whose raw `tiff-zip-member-box-i733` reads
and whose tables no snippet read: the catalog's napari-table readers take their grid from a Zarr array in a zip, and
its TIFF-stack point readers want ImageJ's `X`, `Y`, `Slice` columns.

```
zenodo.org/records/19351593 (flat)
  Bladder-01..08.tif, LymphNode-01..04.tif    ImageJ stacks, 65 pages of 196 x 196 uint16, uncompressed, 5.0 MB each
  Bladder-01..08.csv, LymphNode-01..04.csv    index,axis-0,axis-1,axis-2; 372 to 1426 points each, 10,207 in all
```

A table holds positions, not voxels: it says where a nucleus' centre was annotated, not which voxels the nucleus
covers.

## Urls

**Exactly two, in either order: the table and the TIFF it annotates** (the file the paired raw entry reads, so the
label has the raw's grid). Each is a plain URL or a zip member `<zip url>::<member>`. No globs: one table annotates
one stack. The two are told apart by their first bytes (the TIFF magic; the other file must be text), never by name.
Anything else raises an error that says how each url starts.

- **The TIFF** gives the grid and nothing else: only its header is read, never a pixel. By range that is the file's
  first and last MiB (ImageJ writes the page directory after the pixels), 1.9 MB per label here, bytes the raw of
  the same binding reads anyway. A file that cannot be read by range (a deflated zip member) is staged whole.
- **The table** is read whole at open (18 to 70 kB here; one over 64 MiB is refused).

## The grid

`(pages, height, width)` of the TIFF's first series as `tifffile` reports it, once size-1 axes other than y and x
are dropped. The series must be **one grey stack with a page per plane**:

| tifffile axes | what wrote it | taken as |
|---|---|---|
| `ZYX` | ImageJ `slices=65` (Bladder-01..06) | z, y, x |
| `TYX` | ImageJ `frames=65` (Bladder-07, -08, LymphNode-01..04) | z, y, x |
| `QYX`, `IYX` | a plain multi-page TIFF | z, y, x |

**The pages are z whether the header calls them slices or frames.** A napari table with three axis columns counts
the pages along `axis-0` either way, and here the record and the dataset's PDF describe all 12 files as
196 × 196 × 65-voxel volumes. So the snippet needs no axes param, and the raw of a `TYX` file is bound with
`axes: zyx` so that both have `zyx (65, 196, 196)`. A stack of true time points read this way has its time as z.

Refused at open, with the file's series, axes, shape, dtype and ImageJ's `images`, `channels`, `slices`, `frames`: a
single page, a file with channels or RGB samples, and a hyperstack with both slices and frames (its table would have
four axis columns).

## The table

Comma-separated text whose first line names the columns, as napari saves a points layer (`index`, then one
`axis-<n>` per dimension, then one column per feature of the layer, none here):

```
index,axis-0,axis-1,axis-2
0.0,2.0,179.9365093145741,6.7860775867350185
1.0,2.0,166.53814730732407,9.35562646483777
```

**Columns are placed by name.** Read are `axis-0`, `axis-1` and `axis-2`; `index` and any other column are not. A
BOM, CRLF line ends (the tested tables have them), quoted cells and blank lines are accepted. Every line after the
first must have as many cells as the first names columns and three finite coordinates; anything else raises an error
that names the line. A table without a header, or whose header lacks one of the three axis columns, raises an error
that **lists the columns it has**; a table with an `axis-3` (points of four dimensions) is refused. A table with a
header and no points is an all-background label.

## Where a point goes

`axis-0`, `axis-1`, `axis-2` are **z, y, x in voxels of the stack** (the record's alignment notes; z runs 0 to 64).
They are napari data coordinates, where a whole number is the centre of a voxel, so a point marks the voxel whose
centre is nearest:

```
index = floor(coordinate + 0.5)          179.936… -> 180, 6.786… -> 7, 2.0 -> 2
```

A coordinate exactly between two centres goes up. This is a stated rule, not a param. What the 12 tested pairs say
about it:

- `axis-0` is a whole number in all 10,207 rows (the plane the annotator was on); `axis-1` and `axis-2` never are.
- The brightness centroid of a 9 × 9 window on the plane around a mark lies on average **−0.07 (y) and +0.05 (x)
  voxels** from the table's coordinate (9,621 points, standard error 0.005). Centres on whole numbers predict 0;
  a lattice with pixel `k` covering `[k, k + 1)` (the `floor` rule) predicts −0.5.
- The mean percentile of the raw's 5 × 5 box mean at the marks, among random voxels of the stack:

  | table on | its own stack | any other of the 12 stacks |
  |---|---|---|
  | 11 of the 12 pairs | 0.77 to 0.95 | 0.45 to 0.56 |
  | Bladder-05 | 0.57 | 0.49 to 0.58 |

  With y and x exchanged, z reversed or an axis mirrored the marks of those 11 read as background (on Bladder-01 the
  median raw is 776 to 1084 against 3130 as read and 841 at random voxels). **Bladder-05 is not told apart this
  way**: its volume has little contrast between nuclei and background. Its score does fall off on every axis when
  the points are shifted (z by 4 planes: 0.37 to 0.39; y or x by 8 pixels: 0.40 to 0.42), so the table is on its
  stack, but its axis order rests on the other 11.

## The array

- **Axes** `zyx`, shape the stack's (65 × 196 × 196). Access `plane`: a plane costs no bytes once the table is
  read, so the harness can search a whole plane for a point. `read` paints the region it is asked for and keeps
  nothing.
- **Values.** 0 for background; a marked voxel holds the point's **1-based row number** among the table's points,
  which in all 12 tested tables is the `index` column + 1 (that column runs 0, 1, 2, … without a gap, and is not
  read). An instance label with one id per point. A point dropped by `outside: drop` uses up its number: the
  others keep theirs. Background means "no annotated centre here", not "no nucleus".
- **dtype** `uint16` (`uint32` for a table of more than 65,535 points).
- **Voxel size**: what the TIFF's header states, read as the catalog's TIFF readers read it for the raw: ImageJ's
  unit when it is a length, with the `YResolution`/`XResolution` tags for y and x and `spacing` for z; else `None`.
  See the limit below: here only one of the 12 headers states the true size.
- After open the array has `n_points` (points marked) and `n_dropped` (points left out by `outside: drop`).

## What is refused

- **A point whose voxel is outside the grid**, unless `outside: drop`. The error counts them, in all and per axis,
  shows the first ten with their lines and coordinates, and gives the range the grid covers beside the table's
  (`2 of the 1426 points … lie outside the grid … (zyx [65, 196, 196]; 0 by axis-0, 0 by axis-1, 2 by axis-2):
  line 1338 (row 1337: axis-0 58, axis-1 125.558, axis-2 308.759); line 1379 (row 1378: axis-0 45, axis-1 5.11474,
  axis-2 323.199). The grid covers axis-0 -0.5 to 64.5, …`). A coordinate from −0.5 up to (not including)
  size − 0.5 is inside.
- **Two points in one voxel**: one row number would be lost. The error names both rows and counts such pairs.
  None of the 12 tested tables has one.

## Params, and how each is chosen

None is required, and none needs `harness describe`.

- **`outside`** (default `refuse`): `refuse` or `drop`. Leave it out first: the open then either succeeds (no point
  is outside) or raises the error above, which is what to choose from. Set `drop` when that error shows a few stray
  points of a table that otherwise fits its stack, and put the count in `reasons`; napari lets a click land beside
  the image, and 7 of the 12 tested tables have such points (28 of 10,207: 25 within four voxels of the edge, 22 of
  them within one, and three far out at x 236, 309 and 323). Dropped points are not marked at all, with or without a
  radius, and every other point keeps its row number. Where most points are outside, the table is of another stack
  or its axes are not z, y, x in voxels: `drop` is the wrong answer, and a table none of whose points is inside is
  refused even with it.
- **`radius`** (default 0, rows and columns) and **`radius_z`** (default 0, planes): with both 0 a point marks one
  voxel. `radius: r` marks every voxel of the point's plane within `r` pixels of the point's voxel (a disc
  `2r + 1` across); with `radius_z: s` as well the mark is the ellipsoid
  `(dy² + dx²) / r² + dz² / s² <= 1`, and `radius_z` alone marks a column of `2s + 1` voxels. A voxel in reach of
  several points takes the nearest in that metric, the earlier row of two equally near; marks are clipped at the
  grid's edge. The table states no size, so a mark larger than a voxel is the binding's choice, not a nucleus'
  measured extent: leave both out unless the consumer needs it, and say why in `reasons`. For a ball in space take
  the two from the record's voxel size (pixel 650 nm, z step 2000 nm: `radius: 6` with `radius_z: 2` is about 4 µm
  each way); the snippet does not take the ratio from the TIFF header, because the headers of one dataset state it
  differently (below).

## Known limits

- *The voxel size is the header's, and here most headers are wrong or silent.* Only `Bladder-01.tif` states the
  record's 650 × 650 × 2000 nm (unit µm, 1.538461 pixels per µm, spacing 2.0). `Bladder-02..06` state no unit
  (`None`), and `Bladder-07`, `-08` and `LymphNode-01..04` state unit `micron` with 1 pixel per unit and no spacing,
  which reads as y, x 1000 nm and no z, although the dataset's PDF gives 128 × 128 × 130 µm for 196 × 196 × 65
  voxels. The raw reader reports the same from the same headers; a stage should take this dataset's voxel size from
  the record.
- One table and one stack per entry; no globs, no merging of tables.
- Only comma-separated tables with the napari column names `axis-0`, `axis-1`, `axis-2`; a 2-D points table
  (`axis-0`, `axis-1` alone) and a one-page TIFF are refused.
- A point is its centre's voxel. `outside: drop` drops a point whose centre is outside even by a fraction of a
  voxel; it is not moved to the edge.
- Two points in one voxel are refused, not merged; a table with such a pair needs another reader.
- Only the first series of the TIFF is looked at, and OME metadata is not consulted for the voxel size.
- Not exercised on real files: zip members (stored and deflated), a plain multi-page TIFF (`QYX`), a table with
  extra columns or more than 65,535 rows, and the refusals other than points outside the grid. These paths were run
  on synthetic files only.

## Tested on

`examples/zenodo-19351593-3dpath-lightsheet-nuclei-centroids.yaml`: the 12 volumes as raws (`axes: zyx`) and their
12 tables as labels, 7 of them with `outside: drop`. Checked on these files, through the harness loader:

- every label has the grid of its stack, `zyx (65, 196, 196)` `uint16`, for the `ZYX` and the `TYX` files alike;
- each of the 12 labels equals an independent parse of its table (voxel `floor(c + 0.5)` holds the row number),
  whole and on random regions (ints, slices, steps, reversed): 10,207 rows, 10,179 marked voxels, 28 dropped
  (Bladder-02 1, -03 5, -04 3, -08 9, LymphNode-02 2, -03 1, -04 7); without `outside: drop` each of those seven
  raises with exactly that count, and the other five read the same with and without it;
- `radius` and `radius_z` (five combinations on Bladder-05 and LymphNode-02) paint what a brute-force
  nearest-point search over the whole volume paints, whole and on random boxes;
- a read after open costs no bytes;
- `harness smoke` on the example binding, against zenodo.org, is ok: 12 raws and 12 labels, all
  `[65, 196, 196]`, no errors; the only warnings are the labels' dtype (`uint16`) against the record's `float64`,
  the dtype of the table's coordinates;
- `harness crop --n 8` on the same binding, with the files served from a local copy, writes eight whole-plane
  crops (196 × 196), each with its label, four of them placed on an annotation, and reports no error.

The checks other than smoke ran on copies of the 24 files downloaded from Zenodo and served by a local range
server, through the harness loader and `io`.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
