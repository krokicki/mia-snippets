# napari-points-csv-where-i1262

A label only. Reads **one napari points table** (a CSV with a header), keeps the rows that `params.where` chooses
by the value of a column, and marks them on the grid of the volume they annotate, as a `zyx` label: 0 for
background and, at each kept row's voxel, the row's 1-based number among the kept rows.

Written for issue 1262 (Zenodo 23500811, the CochleaNet evaluation data). Its consensus tables for inner hair
cells and synapses hold two kinds of row, told apart by a column:

```
IHC_evaluation.zip        consensus/<name>.csv   annotator,axis-0,axis-1,axis-2    12 tables, 320 rows
synapses_evaluation.zip   consensus/<name>.csv   annotator,axis-0,axis-1,axis-2     6 tables
SGN_evaluation.zip        consensus/<name>.csv   axis-0,axis-1,axis-2              12 tables, consensus points only

annotator,axis-0,axis-1,axis-2
consensus,10.0,1354.8049996529608,1100.4423713756478      a point at least 2 of the 3 annotators marked
03,10.0,1888.79...,1101.26...                              an unmatched point: only annotator 03 marked it
```

The label of record is the consensus rows. `napari-points-csv-tiff-stack-i876` and
`zarr2-zip-array-points-csv-i755` read such tables without error and mark every row: 34 of the 320 IHC rows are
unmatched points. This snippet reads the same tables on the same two kinds of grid, with the row filter, and it
does not let a table of several kinds of row through unfiltered.

## Urls

**Exactly two, in either order: the table and the grid** its points are marked on. Each is a plain URL or a zip
member `<zip url>::<member>`. No globs: one table annotates one volume. The grid is the file the paired raw entry
reads, so the label has the raw's shape:

| grid | told by | label | axis-0, axis-1, axis-2 |
|---|---|---|---|
| a multi-page grey TIFF stack | its first bytes (the TIFF magic) | `(pages, height, width)` | page, row, column |
| `<array dir>/.zarray` of a Zarr v2 array of three dimensions | its name | the array's z, y, x sizes | dimension 0, 1, 2 as stored (`params.axes`, default `zyx`) |

The other url is the table and must be text. Anything else (one url, two tables, two grids) raises an error that
says how each url starts. A zip member that does not exist raises with the members of its folder, or, for a
`.zarray`, with the zip's arrays.

**Only the grid's header is read, never a pixel, and a deflated zip member is not staged.** The zip is read by
range and the member inflated from its start: a table or a `.zarray` whole (checked against the zip's CRC), a
TIFF for its first 1 MiB. That is enough for an ImageJ stack, whose first IFD and ImageJ description
(`images=20`, `slices=20`) lie at the start of the file and say how many pages follow: the tested slabs are
deflated members of 472 to 887 MB (138 to 436 MB stored) with every later IFD behind the pixels, and their label
opens for 1 MiB of the zip, bytes the raw of the same binding reads anyway. A TIFF that is not an ImageJ stack is
read through `tifffile` from its own IFDs: by range where the file can be (a plain URL, a stored member), staged
whole where it is a deflated member.

The TIFF must be **one grey stack with a page per plane**: ImageJ `slices` or `frames` (the pages are z either
way: a table with three axis columns counts the pages along `axis-0`), or `tifffile` axes `ZYX`, `QYX`, `IYX`,
`TYX`. A single page, channels, RGB samples and a stack with both slices and frames are refused with what the
header says. ImageJ's `images=` is trusted for the page count, as `tifffile` trusts it.

## The table

Comma-separated text whose first line names the columns, one point per line after it. **Columns are placed by
name**: `axis-0`, `axis-1`, `axis-2` are the coordinates; a BOM, CRLF line ends, quoted cells and blank lines are
accepted. Every line must have as many cells as the header and three finite coordinates, or the open raises with
the line. A header without the three axis columns raises with the columns it has; an `axis-3` is refused. A table
with a header and no rows is an all-background label.

### Which rows: `params.where`

`{column: value}` or `{column: [values]}`: only the rows whose cell in each named column is the value (one of the
values) are marked. Values are compared as text, so `'01'` must be quoted in YAML (unquoted it is the number 1,
which no row has). `{}` marks every row.

- **A table that has a column besides the axes and napari's `index` is not read without `where`.** Such a column
  says what kind of row a row is. The open raises and lists each such column's values with their row counts,
  which is what to choose from:
  `…/M_01L_VGlut3_z485_1row_full.csv: besides its coordinates the table has the column(s) 'annotator': 'consensus'
  in 32 row(s), '01' in 1 row(s), '02' in 1 row(s), '03' in 1 row(s). … set params.where`.
- A column the table lacks raises with the table's columns; a value its column does not hold raises with the
  column's values and row counts.
- A table with only axis columns (and `index`) needs no `where`: every row is marked.

### Which voxel: `params.voxel`

`round` or `floor`, on every axis. It must be given: no table states it, and a wrong choice moves about half the
marks by one voxel per axis without any error.

- `round`: voxel `floor(c + 0.5)`. A whole number is a voxel's centre (napari's data coordinates; .5 goes up).
- `floor`: voxel `floor(c)`. Voxel i spans i to i + 1 and its centre is at i + 0.5.

Left out, the open raises and reports, per axis of the kept rows, how many coordinates are whole, how many lie
within 0.01 of .5, their range beside the grid's size, and how many points fall outside the grid under each
choice. How the tested tables read:

- *IHC and SGN slabs: `round`.* `axis-0` is the whole number 10 in every row (README: "all points are in plane 10
  (counted from 0)"), `axis-1` and `axis-2` are never whole and do not gather at .5 (SGN `M_01L_PV_z1807_full`: 6
  and 3 of 158 within 0.01, about what chance gives). A plane named by a whole number is napari's convention:
  under a `floor` lattice the centre of plane 10 would be 10.5. Half a voxel in y or x is far below what these
  annotations resolve (README: points of two annotators count as one cell up to 16 voxels apart).
- *Synapse crops: `floor`.* The unmatched rows are single annotators' own points, and they gather at .5: of the
  52 unmatched rows of `M_01L_Vglut3Ctbp2_apex1_p50-140.csv`, 18, 18 and 11 (z, y, x) lie within 0.01 of .5, and
  the table's highest z is 64.5. That is voxel centres at i + 0.5. The consensus rows are means of such
  points (13, 6 and 7 of 199 within 0.01). `zarr2-zip-array-points-csv-i755` measured the same on the sister
  deposit's 15 synapse tables (range 0.5 to size − 0.5, stain brighter under `floor`). Not measured on this
  deposit's pixels.

## The array

- **Axes** `zyx`, the grid's shape. Access `plane`: a plane costs no bytes once the table is read. `read` paints
  the region it is asked for and keeps nothing.
- **Values.** 0 for background; a marked voxel holds the **1-based number of its row among the kept rows**, in
  the table's order: an instance label with one id per point, ids 1 to the number of kept rows without a gap.
  In all 12 IHC consensus tables the consensus rows come first, so there the number is also the row's number in
  the table. Background means "no annotated point here", not "no cell".
- **dtype** `uint16` (`uint32` for more than 65,535 kept rows).
- **Voxel size**: for a TIFF grid what its ImageJ header states (a unit of length with the resolution tags and
  `spacing`), else `None`; `None` for a Zarr grid. The tested slabs state `unit=px`, so `None` (README: 0.38 µm
  on all three axes, which is the record's to carry).
- After open the array has `n_points` (rows marked) and `n_rows` (rows of the table).

## What is refused

- **A point outside the grid**, not dropped and not clipped: the error counts them, shows the first ten with
  their lines, gives the range the grid covers beside the table's, and says how many lie outside under the other
  `voxel`. Only kept rows count.
- **Two kept points in one voxel**: one number would be lost. The error names both lines.
- `axes` with a TIFF grid, a Zarr array that does not have exactly three dimensions, Zarr v3.

## Params, and how each is chosen

None needs `harness describe`: every choice is listed by the error that asks for it.

- **`where`**: bind without it first. A table that needs it raises with its columns' values and row counts; take
  the value the dataset's documentation names as the annotation of record (here `{annotator: consensus}`; the
  READMEs define the column). Say in `reasons` which rows are kept and why.
- **`voxel`** (must be given): bind without it to get the table's signs, then choose as above: a plane coordinate
  that is a whole number means `round`; coordinates that gather at .5 or run from 0.5 to size − 0.5 mean `floor`.
- **`axes`** (Zarr grid only; default `zyx`): the letters z, y, x in the array's stored order, from the dataset's
  documentation, since a plain Zarr v2 array names no axes. The label is `zyx` either way.
- **`radius`** (default 0): a point marks one voxel. With radius r every voxel whose centre lies within r voxels
  of that voxel's centre is marked too (a ball 2r + 1 across, cut at the grid's faces), a voxel in reach of
  several points taking the nearest, the earlier row of two equally near. In voxels on every axis, so a ball in
  space only where voxels are cubic (they are here). The table states no size: a ball is the binding's choice of
  mark, not the object's extent.

## Known limits

- One table and one grid per entry; no globs, no merging of tables. The table is read whole at every open (0.3 to
  18 kB here); one over 64 MiB is refused.
- Points of three dimensions only, on a z, y, x grid. `where` compares text for equality: no ranges, no negation.
- A deflated TIFF member that is not an ImageJ stack, or whose first IFD and description do not lie in its first
  1 MiB, is staged whole to read its header.
- `voxel` is one choice for all three axes. The NGFF form of Zarr is not consulted (no `.zattrs` is read).
- Not exercised on real files: plain URLs, stored zip members, a non-ImageJ TIFF, `axes`, `radius`, and the
  refusals other than the two shown above. These paths were run on synthetic files only.

## Tested on

`examples/zenodo-23500811-cochleanet-sgn-ihc-synapse.yaml`: one pair per file kind of the deposit. Three labels
are this snippet's (SGN slab, IHC slab, synapse crop); the raws and the two TIFF label volumes go through
`tiff-zip-member-box-i733`, `tiff-zip-member-inflate-planes-i922` and `zarr2-zip-array-points-csv-i755`.

Against zenodo.org, through the harness loader and `io`:

| label | grid | rows kept | marked voxels, ids |
|---|---|---|---|
| SGN `M_01L_PV_z1807_full` (no `where`, `round`) | TIFF, zyx (20, 3972, 2972) | 158 of 158 | 158, 1..158 |
| IHC `M_01L_VGlut3_z485_1row_full` (`annotator: consensus`, `round`) | TIFF, zyx (20, 3972, 2972) | 32 of 35 | 32, 1..32 |
| synapses `M_01L_Vglut3Ctbp2_apex1_p50-140` (`annotator: consensus`, `floor`) | `.zarray`, zyx (129, 265, 267) | 199 of 251 | 199, 1..199 |

All `uint16`, access `plane`, voxel size `None`; reading the labels after open cost no bytes. With the zip's
directory already in the job's cache, the SGN label's open cost 1,048,576 bytes: one block of the zip. A cold open
adds the zip's directory and a block per file touched; that was not measured separately.

The kept counts are the `n_consensus` of each `crops.tsv` (158, 32, 199). With `where: {}` the IHC table marks
all 35 rows, and without `where` it raises with the four values and their counts.

`harness smoke` on the example binding, against zenodo.org, is ok: 5 raws and 5 labels, each label with its raw's
shape (24 × 128 × 128, 128 × 256 × 256, 20 × 3972 × 2972 twice, 129 × 265 × 267), no errors; the only warnings are
the three point labels' dtype (`uint16`) against the record's `float64`, the dtype of the tables' coordinates. It
fetched 6,418,278 bytes, in a workspace that already held about 11 MB of the zips' blocks from the check above
(the issue's draft, whose slab labels staged their slabs, took 384 MB). `harness crop` was not run.

On local copies of the 12 IHC consensus tables: 320 rows, 286 kept by `annotator: consensus` (the README's
totals: 286 consensus, 34 unmatched), each table's count its `n_consensus`, every kept point inside its slab's
`Shape_zyx` under `round`, and no two in one voxel. The grid parsed from the first 1 MiB of the real slab is
(20, 3972, 2972), the `Shape_zyx` of `crops.tsv`. The other 6 synapse and 11 SGN tables were not fetched (the host
answered most requests with 429 during the test).

On synthetic files (ImageJ stacks of either byte order written as slices and as frames, a plain multi-page TIFF,
`.zarray` documents; deflated members, stored members and plain files): the label equals an independent parse of
the table for `where` of one value, of several and `{}`, under `floor` and `round`, on both grids and with a
store kept as x, y, z; ImageJ stacks, tables and `.zarray` are never staged, also a stack longer than 1 MiB; regions
(indices, slices, steps, reversed) equal the same slices of the whole array; `radius` paints what a brute-force
nearest-point search paints; each refusal names what the file offers.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
