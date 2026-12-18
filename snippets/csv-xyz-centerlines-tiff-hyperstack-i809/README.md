# csv-xyz-centerlines-tiff-hyperstack-i809

A label only. Draws **one timepoint of the 3D+t flagellum centerlines of the 3D-SpermFlagella deposit** (Zenodo
15299846, `Sperm_flagellum_centerlines_3D.zip`) as one-voxel-thin lines on the grid of the **ImageJ hyperstack
they were traced in** (a 3D-SpermVid recording, `Sperm-<n>-{NoCap,Cap}_<yymmdd>_Exp<k>.tif`, TZYX), as a `zyx`
instance label (`uint16`): the number of the cell on its centerline, 0 elsewhere.

The raw of the same recording is read by `tiff-zip-member-timepoint` at the same `t`.

## The files

A cell is a folder of the zip, named after the hyperstack's stem, with `_cell-<k>` appended where several cells
of one recording were traced:

```
traces_voxels/<condition and date>/<recording>[_cell-<k>]/
  X.csv, Y.csv, Z.csv    headerless text, CRLF lines; one line per point along the centerline, one field per
                         annotated timepoint, separated by a space, 4 decimals; `NaN` after the last point of
                         a timepoint (the centerlines of a cell differ in length from frame to frame)
  initial_tp.csv         one whole number
```

The record's note has lines and fields the other way round. The sample cell, `Sperm-1-NoCap_210730_Exp4`, has
224 lines of 70 fields and its hyperstack 70 frames; over the deposit a table has 180 to 294 lines and 65 to 499
fields, and no cell has more fields than its hyperstack has frames. Successive lines of a field lie 1.4 voxels
apart (median; 5.3 at most in the sample cell), successive fields jump.

All 135 cells of the deposit were read for what follows (their tables whole, the first 8 KB of each of the 119
hyperstacks they name, and the `z-axis-values-<yymmdd>-Exp<k>.csv` beside each hyperstack):

- the three tables of a cell have the same lines and fields and their `NaN` in the same places, always as a
  run at the end of a field; no field is empty (125 points at least in the sample cell);
- `initial_tp.csv` is 0 for 113 cells and 2 to 249 for 22;
- 15 hyperstacks have two or three cells (`_cell-1`, `_cell-2`, `_cell-3`), 104 have one; two hyperstacks of
  the image records have no cell;
- the 121 hyperstacks are 29 x 448 x 640 (49, the NCC recordings) or 29, 45 or 46 x 480 x 640 (6, 55 and 11),
  all `uint8`, uncompressed, without calibration, 70 to 499 frames.

`traces_micrometers/` holds the same centerlines in um, resampled to other points (490 lines for the sample
cell's 224). It is not read: its coordinates are not voxels.

## The mapping

**X is the column, Y the row and Z the plane of the hyperstack as stored, counted from 0, and field j is frame
`initial_tp + j`.** A whole number is a voxel centre: a point marks the voxel `floor((Z, Y, X) + 0.5)`. Z is
fractional (22% whole values in the sample cell, 63% for X) and is rounded to the nearest plane.

No file states this, and the tracing code is not part of the deposit. It was measured, so it is fixed in the
snippet and not a param (an `origin` param could only be set wrong):

- **In the image.** Mean local contrast of the hyperstack (|pixel - mean of its 15 x 15 neighbourhood|) at the
  points of a centerline, sample cell, frames 0, 20, 45, 69: 36, 28, 29, 26 as read above, against 4 to 5 for the
  whole frame. It falls with every change of the reading: X and Y swapped 2 to 5, either mirrored 2 to 4; one
  pixel to either side 20 to 33, one plane up or down 17 to 35, two planes 11 to 21; the centerline of the frame
  before or after 4 to 10. Shown at the plane of the nearest label voxel, the line runs along the flagellum from
  the neck of the head to the tip.
- **Counted from 0, by the z tables.** `z-axis-values-*.csv` gives the height in um of each plane at each
  frame (planes x frames). The Z of `traces_micrometers` at the first point of a centerline equals that table,
  interpolated at the voxel Z read as a plane counted from 0, to the 4 decimals of the files (0.00005 um at
  most), at every timepoint of all 135 cells. Counted from 1 it is off by 0.16 to 1.33 um (median per cell). The X and Y in um are the voxel X and Y times 0.184375 (118 um / 640), with no offset.
- **Counted from 0, by the ranges.** Over 4.8 million points X spans 2 to 639, Y 0 to 479 on the 480-row
  stacks, and Z 0 to 45 on the stacks of 46 planes, 0 to 43 on those of 45 and 0 to 28.0 on those of 29: 0
  occurs (Y, Z), and 640, 480 or the number of planes never does.
- **Field j is frame `initial_tp + j`.** For the 22 cells with an `initial_tp` above 0 the z-table comparison is
  exact at frame `initial_tp + j` and off by 0.07 to 0.53 um (median per cell) at frame j or at one frame more
  or less. In the image,
  field 0 of `Sperm-7-NoCap_210702_Exp15_cell-2` (`initial_tp` 249) has contrast 19.6 at frame 249 and field 51
  has 22.6 at frame 300 (their neighbours 6 to 8); the same for `Sperm-1-Cap_170815_Exp2_cell-2` (179), a
  45 x 480 x 640 stack: 17.6 at frame 179.
- **The 448-row stacks.** The NCC recordings were cut from 480 to 448 rows (record: info labels removed). Y
  needs no offset there: the contrast peaks at a shift of 0 rows, and is 2 to 3 with Y read 32 rows less, as it
  would have to be had the first rows been cut. Two cells run past row 447 (`outside`, below).

## What is drawn

- Every cell whose tables hold frame `t` (`initial_tp <= t < initial_tp + fields`). A cell of the urls that
  was not traced at `t` is not drawn; a `t` at which none was traced is refused.
- A centerline is its points in the order of the lines, joined by straight lines: one voxel per step along the
  axis on which two successive points lie furthest apart, the other two coordinates rounded. The line is one
  voxel thin and its voxels touch at a face, an edge or a corner (26-connected). 125 points give 125 voxels in
  the sample cell at frame 0, on planes 1 to 17.
- A voxel holds the number of its cell: 1 for the first cell folder in the order of the urls sorted by name, 2
  for the second, and so on (`_cell-1`, `_cell-2`, `_cell-3` get 1, 2, 3). The number is the folder's place among
  the folders given, whether or not the cell is traced at `t`, so a cell keeps its id from frame to frame.
  Where two lines share a voxel the lower id keeps it.
- With `radius`, the voxels of the same plane within that many pixels of a line voxel hold the id too.

`access` is `plane`: the tables are read once at open and a read paints the region it is asked for at no
further cost. `voxel_size_nm` is None: the voxel tables state no unit.

## Urls

In any order:

- the `X.csv`, `Y.csv` and `Z.csv` of each cell: plain urls, zip members, or a glob over a zip's members such as
  `<zip>::traces_voxels/<condition and date>/<recording>_cell-*/*.csv`. Files are taken by their name, and the
  files of one folder are one cell. `initial_tp.csv` is read from beside `X.csv` whether a url names it or not,
  so that a binding without it cannot place a cell at the wrong frames; a folder without one is refused. The
  members are deflated and fetched whole (7 to 217 KB each as stored);
- exactly one TIFF (told by its first bytes), the hyperstack of the recording: read for its grid only, through
  tifffile's first series (the first page and its ImageJ description), never a pixel.

The cells of one label are the cells of one hyperstack. The error of a wrong set says what each url holds.

## Params, and how each is chosen

Neither `harness describe` nor any other tool is needed.

- `t` (required): the frame, counted from 0, the same `t` as the raw's. Left out, outside the hyperstack, or at a
  frame no cell of the urls was traced in, the error lists each cell with the frames it has:
  `Sperm-7-NoCap_210702_Exp15_cell-2 (id 2): frames 249 to 369`.
- `radius` (default 0): pixels, 0 to 32. A disc in y and x around each line voxel, in the line voxel's own
  plane only (the planes of the sample recording are 0.72 um apart at the median and up to 1.0, a pixel is
  0.18 um), cut at the picture's
  edge. The deposit states no width of a flagellum: a radius is the binding's choice of how thick the line is
  drawn, not an outline of the flagellum. Leave it out for the centerline as given.
- `outside` (default `refuse`): what to do with a centerline that has a voxel outside the grid at `t`.
  `refuse` raises an error with the spans of the coordinates, the grid, and the frames of the cell that have
  such points. `drop` leaves those voxels out and draws the rest; nothing is moved onto the grid. In the deposit
  this concerns 42 points of two cells, 1 to 4 rows past the last row of a 448-row stack:
  `Sperm-2-NoCap_210702_Exp6` at frame 5 and `Sperm-6-NoCap_210730_Exp10` at 23 of its 357 frames. Choose
  another `t`, or `drop` where the line just leaves the picture. An error that names most of a centerline means
  the wrong hyperstack, which `drop` does not mend.

## Refused

Each with an error that says what the files hold:

- urls that are not one TIFF and the three tables of at least one folder;
- a TIFF whose first series is not TZYX once axes of length 1 are dropped (a single timepoint, a channel axis),
  or whose Orientation tag is not 1;
- tables that are not numbers and `NaN` with the same number of fields on every line; three tables of a cell
  that differ in lines, fields or the places of their `NaN`; a `NaN` between the points of a centerline (a gap
  is not bridged);
- an `initial_tp.csv` that is missing or not one whole number from 0;
- a cell with more timepoints than the hyperstack has frames after `initial_tp`: it was traced in another
  recording;
- a `t` without a centerline, and a centerline outside the grid (above).

## Known limits

- A centerline is a line, not the flagellum's volume, and not the head. On one plane it is the few voxels where
  the flagellum crosses that plane (about 7 voxels a plane in the sample cell, 125 in a volume of 8.3 million),
  so a plane crop shows a short stroke, the part of the flagellum in focus there.
- Only the traced cells are labelled. Other sperm in the field of view, and a traced cell at frames outside its
  tables, are background.
- A hyperstack of the wrong recording with enough frames, rows, columns and planes is not noticed: the tables
  name no file. The folder name is the hyperstack's stem.
- The z planes are not evenly spaced (a piezo sweep; heights in `z-axis-values-*.csv`, per plane and frame). The
  label is on the plane index, as the raw is.
- Lines are straight between points and Z is rounded to a plane, so the line can sit one plane off where the
  tables' Z is near a half.
- The check against the image was made on four recordings (two NCC, two CC); the z tables and the ranges on
  all 135 cells.
- Plain urls and stored (uncompressed) zip members go through the same code as the deflated members of the
  deposit and were tested on local files only.
