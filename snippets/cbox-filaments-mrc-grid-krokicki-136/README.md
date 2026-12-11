# cbox-filaments-mrc-grid-krokicki-136

A label only. Reads the filaments of one **crYOLO CBOX file** and draws them on the grid of the **single-section
MRC micrograph** they were traced on, as a `zyx` instance label of the micrograph's shape. Written for the
CryoTracer copy of EMPIAR-10022 on Hugging Face (`cryotracer/empiar10022-filaments`): 109 micrographs of tobacco
mosaic virus, each with a table of traced filaments,

```
data/IntermediateImage_20131016_200656_stack.mrc    4096 x 4096 float16 (mode 12), one section, 33,555,456 B
data/IntermediateImage_20131016_200656_stack.cbox   24,888 B, 425 lines, 21 filaments
```

whose table is

```
data_global

_cbox_format_version   1.0

data_filament_vertices

loop_
_CoordinateX #1
_CoordinateY #2
_filamentid #3
_Width #4
_Height #5
 1959.230000   864.650000   0.000000  400.000000  400.000000
   84.890000   223.640000   0.000000  400.000000  400.000000
    0.000000  2555.110000   1.000000  400.000000  400.000000
 ...                                                            45 rows: the points of 21 traces

data_cryolo

loop_
(the same five columns)
 1759.230000   664.650000   0.000000  400.000000  400.000000
 1648.974706   626.943529   0.000000  400.000000  400.000000
 ...                                                            352 rows: boxes laid along the same 21 traces

data_cryolo_include

loop_
_slice_index #1
                                                                no rows
```

A table holds lines, not pixels: it says where a filament's axis runs, not which pixels the filament covers.

## Urls

Two, in either order, told apart by their first bytes: the CBOX file (text) and the MRC micrograph (binary: its
header has NUL bytes), normally the URL of the raw the label pairs with. Plain URLs or zip members; no globs: one
pair is one label, and a dataset of many pairs lists each (Hugging Face has no directory index to glob in any
case). Of the MRC only the 1024-byte header is read (one range request of `io`'s 1 MiB block; a server without
Range has the file staged whole), for `nx, ny, nz` and the pixel size. The table is read whole at open. The raw is
bound with `mrc-http-3`.

## The file

STAR-style text as crYOLO writes it: `data_<name>` blocks, `loop_`, one `_Name [#n]` line per column, then one row
per point, its values separated by spaces or tabs. `#` comment lines, blank lines, a BOM and CRLF line ends are
accepted; a block's single `_name value` pairs (`_cbox_format_version 1.0`) are passed over.

- **A table that can be drawn** is a loop with the columns `_CoordinateX`, `_CoordinateY` and `_filamentid`, found
  by name wherever they stand. A filament file has two, and `table` says which (below). Other loops
  (`data_cryolo_include`) and other columns are not read, except `_Width` and `_Height` for `anchor: corner`.
- **The rows of one `_filamentid` are one filament**, its points in row order. The id is a whole number from 0,
  written as a float (`0.000000`); a fraction or a negative number is refused. The rows of a filament must follow
  each other: an id that comes back after another filament's rows is refused, because row order is the only order
  the points have.
- **There is no Z.** A table whose `_CoordinateZ` column holds numbers is a tomogram's and is refused; one that
  holds a placeholder there (`<NA>`) is read. An MRC of more than one section is refused too: the snippet does
  not decide which sections of a stack the filaments are in.
- **A point outside the micrograph is refused**, with the span of the points and the micrograph's: the table is of
  another image or binning, or `anchor` is wrong. A point may lie on the edge, `0` or `nx` / `ny`: the traces of
  these files are cut at the micrograph's edge and write it so (`4096.000000`, one past the last pixel).

## The array

- **Axes** `zyx`, shape `(1, ny, nx)` of the MRC header, the shape `mrc-http-3` gives the same file. `uint16`
  (`uint32` when an id passes 65,535). Access `plane`: a plane costs no bytes once the table is read, so the
  harness can search the whole plane for a filament. `read` paints the region it is asked for and keeps nothing.
- **Values.** 0 for background; a filament holds **`_filamentid + 1`**, so the two tables of a file give a
  filament the same id. In the tested dataset the ids run on from one file to the next (0..20 in the first file,
  21..36 in the second, 2,214 filaments and ids 0..2213 over the 109 files), so an id is unique in the dataset
  and the ids of one micrograph do not start at 1.
- **A filament** is the polyline through its points: the pixel at column `i`, row `j` is the point `(i, j)`, and it
  carries the id when its distance to the polyline is at most `width / 2`. With the default width 1 that is a line
  one pixel wide without gaps, whose diagonal steps touch at corners (8-connected); from width 2 on it is
  4-connected. Wider lines are round at the ends and the bends. A filament of a single row is a dot. Where the
  lines of two filaments overlap, a pixel takes the nearer line, and the lower id of two equally near, so a trace
  is cut where another crosses it. Each pixel is decided from its own column and row, so a region reads as the
  same pixels of the whole array.
- **Voxel size**: the micrograph's, from the MRC header's cell as `mrc-http-3` reads it (x, y and the header's z),
  `None` when the cell is 0. The table states none.

## Params

- **`table`**: the data block whose loop is drawn, without `data_`. Needed when more than one table of the file can
  be drawn, which is every filament file seen: without it, or with a name the file does not have, the error lists
  every table of the file with its rows, the number of filaments they are of, and its columns, e.g.
  `data_filament_vertices (loop_ on line 8: 45 rows of 21 filaments; ...); data_cryolo (loop_ on line 62: 352 rows
  of 21 filaments; ...); data_cryolo_include (loop_ on line 423: 0 rows; columns _slice_index)`. Choose from that:
  `filament_vertices` is the trace as it was drawn, 2 to 6 points a filament; `cryolo` is the same lines cut into
  boxes for a particle picker, one about every 116 px in the tested files. Read each with its own anchor and they draw the same line
  (below), except that a trace is shorter from `cryolo` where it ends between two boxes and cuts a bend that falls
  between two boxes. Prefer `filament_vertices`.
- **`anchor`** (required): `centre`, a row's X and Y are the point itself; `corner`, they are the low-x, low-y
  corner of a `_Width` x `_Height` box and the point is its centre, `X + _Width / 2`, `Y + _Height / 2` (the
  corner is taken in the table's own y, before `y_origin` turns it). The file does not say. Three ways to decide
  it, none of which needs another tool:
  1. the error of the wrong choice: read with the wrong anchor, the points of a file whose filaments reach an edge
     leave the micrograph, and the error gives their span under both anchors (`With anchor 'centre' the points
     span x -200..3896 ... Read with anchor 'corner' they span x 0..4096`);
  2. the two tables against each other: the box centres of `cryolo` lie on the lines of `filament_vertices` only
     when `cryolo` is `corner` and `filament_vertices` is `centre`;
  3. pixels, as for `y_origin`.
- **`y_origin`** (required): `first_row`, row = Y, counted from the first row the MRC stores (the order
  `mrc-http-3` returns); `last_row`, row = `ny - 1 - Y`. The file does not say, and the wrong choice gives a label
  of the right shape, mirrored. Decide it on pixels: read the raw, and for every stretch between two points take
  the mean within about a third of a filament's width of the line minus the mean of two bands well beside it.
  Drawn the right way the difference has one sign for nearly every stretch (a filament is under the line); the
  other way, or with x mirrored, or x and y swapped, the signs are mixed. The figures for the tested files are
  below.
- **`width`** (default 1): the width of the line in pixels, 1 to 4096. The table does not state a filament's
  width: `_Width` and `_Height` are the picking box, 400 px in every row of the tested files, where the filament
  measures about 150 px (below). So a width is the binding's choice of mark: 1 for the trace as it is stated, 2
  for the thinnest line that is one 4-connected piece, or a width measured on the raw for a mask of the filament.
  Such a mask is a straight band around the trace, not an outline.

## Known limits

- The label is a trace. With `width` 1 nearly every pixel of a filament is background; with a measured width it is
  a band of constant width around straight stretches, not the filament's outline.
- Pixel `(i, j)` is taken as the point `(i, j)`. Whether the tables mean the pixel's centre or its corner by a
  whole number is half a pixel and cannot be told from filaments 150 px wide; nor can `ny - 1 - Y` be told from
  `ny - Y` for `last_row`.
- Only filaments that were traced carry an id. 0 is "not traced", not "no filament".
- 2D only: one micrograph, one section. No tomogram CBOX (`_CoordinateZ`), no stacks, no `_slice_index`.
- Only tables with `_filamentid`. A CBOX file of particle boxes, EMAN `.box` files and RELION `.star` tables are
  refused with the tables the file has (`eman-helix-box-mrc-grid`, `star-points-mrc-volume-krokicki-89` and
  `csv-points-mrc-grid` read those).
- The confidence, size estimates and other columns a crYOLO prediction carries are not read: every row of the
  table is drawn.
- MRC axis order `mapc/mapr/maps` 1 2 3 and the modes `mrc-http-3` reads; no check of the MRC beyond its header.

## Example

`examples/hf-cryotracer-empiar10022-tmv-filament-centerlines.yaml`: the record's sample micrograph read by
`mrc-http-3` and its `.cbox`, `table: filament_vertices`, `anchor: centre`, `y_origin: first_row`, width 1. What
was checked while testing:

- **The whole dataset opens.** All 109 `.cbox` files were opened through the snippet against a 4096 x 4096 header,
  and the 1024-byte header of each of the 109 MRC files was read: every one is 4096 x 4096 x 1, mode 12, cell
  4341.76 Å (0.106 nm/px). Every file has the three tables above with the same columns, `_Width` and `_Height`
  400 in every row, and filament ids that follow each other. 4,618 trace points and 35,902 boxes of 2,214
  filaments (2,050 of 2 points, 147 of 3, 11 of 4, 3 of 5, 3 of 6). The record's "364 vertex rows" for the sample
  file is neither of its tables: `filament_vertices` has 45 rows and `cryolo` 352, both of 21 filaments.
- **`anchor`.** In all 109 files, `filament_vertices` read as `corner` and `cryolo` read as `centre` are both
  refused (on the sample their points span 200..4296 and -200..3896). Every one of the 35,902 box centres (`cryolo` as `corner`) lies
  within 10⁻⁶ px of its filament's polyline (`filament_vertices` as `centre`), the first box on the first point
  for every filament and the last box on the last point for all but 17. On the sample file the two tables draw
  the same width-1 label but for 222 of its 16.8 million pixels (rounding of the box centres).
- **`y_origin` and `anchor` on pixels**, three micrographs read whole (`..._20131016_200656`, `..._20131017_034808`,
  `..._20131017_080624`). For each stretch between two trace points: mean of the raw within 60 px of the line
  minus the mean 140..260 px to either side.

  | reading of `filament_vertices` | 200656 (24 stretches) | 034808 (22) | 080624 (26) |
  |---|---|---|---|
  | `centre`, `first_row` | −6.5, 24 of 24 negative | −10.7, 21 of 22 | −11.4, 26 of 26 |
  | `centre`, `last_row` | −0.3, 13 | −0.1, 12 | +0.6, 11 |
  | `corner`, `first_row` | −1.3, 16 | +1.8, 8 | +1.2, 9 |
  | `corner`, `last_row` | −0.9, 16 | −0.6, 14 | −1.4, 13 |
  | x mirrored | +0.9, 6 | +0.4, 12 | +1.0, 10 |
  | x and y swapped | −0.0, 11 | +0.1, 13 | +0.2, 14 |

  (mean difference in counts, on an image mean of about 1050, and the number of stretches where it is negative).
  The filament is darker than the ice beside it under the lines of `centre`, `first_row` and under no other
  reading. The dataset's own README says the same in words: "the `filament_vertices` block contains ordered trace
  points in original MRC pixels (x is the column, y is the row)".
- **The trace is the filament's axis.** The mean of the raw across the lines of two micrographs, by distance from
  the line, is symmetric about 0: a lighter core at 0, dark walls from 20 to 70 px on either side (8 to 18 counts
  below the ice), a bright fringe at 80 to 100 px, flat from 120 px on. That is the profile of a TMV rod with its
  central channel, about 150 px across (16 nm at 0.106 nm/px; the rod is 18 nm), centred on the trace to within the
  10 px the profile was sampled at. A binding that wants a mask of the rods rather than their traces would set
  `width: 150` on this evidence; the example does not.
- `harness smoke` passes with raw and label both `[1, 4096, 4096]`; `harness crop --n 4` wrote four crops, two
  of them aimed at a trace, and `harness describe --binding` reports `fraction_nonzero` 0.0026 on the central
  1024 x 1024 pixels. It also reports hundreds of 4-connected components per id there: that is the width-1 line,
  whose diagonal steps touch at corners, not a sign of semantic ids. With `width: 2` a trace is one component
  unless another crosses it (on the sample plane 11 of the 21 ids are one component and none has more than 5).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
