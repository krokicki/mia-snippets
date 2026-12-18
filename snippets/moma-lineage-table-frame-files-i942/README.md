# moma-lineage-table-frame-files-i942

A label only. Reads the cells of a **MoMA lineage table** and marks them on the grid of the **frame files of its
growth lane**, as a `zyx` instance label with one plane per frame. Written for issue 942 (IDR idr0091, *E. coli*
in a mother machine through glucose/lactose switches), whose growth-lane frames `tiff-zip-channel-files-krokicki-104`
reads as the raw and whose lineage tables no snippet read:

```
ftp.ebi.ac.uk/pub/databases/IDR/idr0091-julou-lacinduction/20200622-ftp/
  Julou_2020_lacInduction_GL_Preproc/<date>/<lane>_frames.txt        the lineage table of a lane (250-300 KB)
  Julou_2020_lacInduction_GL_Images/<date>/<lane>/
    <lane>_t<NNNN>_c<NNNN>.tif         one float32 page per frame and channel (432 x 101 in pos0_GL01, 600 x 3)
    ExportedCellStats_<lane>.csv       MoMA's own export (98 MB); its header states the tracked region
    <lane>.timm                        MoMA's saved tracking: 'TIME, 600, -1, -1' (600 frames loaded, all)
```

MoMA (the Mother Machine Analyzer) tracks the cells of one growth lane, a dead-end channel one cell wide, through
a time-lapse. A lane is a column of cells, so MoMA describes a cell at a frame by a span of rows.

## Urls

In any order:

- **the table**, `<lane>_frames.txt`: one, read whole at open (254 KB for pos0_GL01). Told by how it starts.
- **the frame files** of the lane, as plain urls or globs (`<dir>/::<glob>`, or `<zip>::<glob>`): **bind the urls
  of the paired raw**, so that the label has the raw's frames. Told by their names,
  `<lane>_t<frame>_c<channel>.tif` (or `<lane>_t<frame>.tif`). Only the names are used, and the header of the
  first file, which gives the rows and columns; no pixel is read. The planes are the distinct frame numbers in
  ascending order, however many channel files a frame has.
- **`ExportedCellStats_<lane>.csv`**, at most one, optional: MoMA's export of the same lane, in the folder of the
  frame files. Its first block is read (1 MiB of 98 MB) for two lines of its header, `imageHeight` and
  `trackRegionInterval`. Told by that header.

A url that is none of the three (a glob `*` also matches the `.timm` files) raises, naming it.

## The table

Tab-separated text. Two comment lines name the fields; then each cell is a `>CELL` line and one row per frame:

```
#CELL lane_ID   cell_ID   parent_ID  daughter-type  first-frame  last-frame  type_of_end  genealogy
#frame  vertical_top  vertical_botom  cell_num_in_lane  total_cell_in_lane  length(pixel)  fluo_background  fluo_amplitude  touch_bottom
>CELL pos_0_GL_01   0   -1   UNKNOWN   0   2   div   0:
0   314   358   8   8   43.1   4179.71013953981   1285.90173653388   0
1   313   357   8   8   20.1   4118.60828435555   1487.61094205461   0
```

The columns are found **by the names in the comment lines**: `cell_ID` (and `lane_ID`) of a cell line, `frame`,
`vertical_top`, `vertical_botom` (MoMA's spelling; `vertical_bottom` is taken too) and `total_cell_in_lane` of a
row. The later tables of the deposit (2017 on) carry more columns (`length_moma`, a background and an amplitude
per channel) and parse the same. Every row has as many fields as the `#frame` line names. Refused, with the line:
a table without the two comment lines, a row before the first cell, a `cell_ID` with two blocks, a cell with two
rows at one frame, cells of two lanes, and **two cells on one row of the lane at one frame** (one would be lost).
None of these occurs in the 39 tables read whole (all 30 of 20151204 and 9 of five other dates).

## Where a cell goes

- **Rows.** `vertical_top` and `vertical_botom` are the first and last row of the cell, both inside it (two
  neighbours are `0..52` and `54..89`: one row between them), **counted from the top of the region MoMA tracked
  in, not of the image**. The csv states that region, `trackRegionInterval = [35,406]` for pos0_GL01, so
  **image row = table position + 35**. In all 30 lanes of 20151204 the largest `vertical_botom` of the table is
  exactly last − first of its csv's interval, and the first number is not one constant: 35 in pos0 and pos1, 70 in
  pos5, 50 to 85 in lanes of other dates. So the snippet reads it from the csv when the csv is bound, and
  `row_offset` gives it otherwise; with neither, open raises and names the csv files of the folder.
- **Frames.** The table counts the frames MoMA loaded from 0 and MoMA names its files from `_t0001`, so the rows
  of frame f lie on the files `_t<f + 1>` (`first_file`, default 1). The lane's `.timm` says all 600 frames were
  loaded.
- **Columns.** The table has none. A cell is marked over the **whole width** of the image by default, or over
  `width` columns about its centre column (MoMA cuts a lane's images with the lane in the middle). The mark is a
  rectangle of the cell's rows, not its outline.

Measured on the pixels of pos0_GL01 (64 phase-contrast frames between t0001 and t0505, 437 septa; in phase contrast the
septa between neighbouring cells are bright). Mean phase at the one row between two neighbours minus at the
cells' middle rows, the label moved by some rows or frames:

| label moved by | −35 rows (offset 0) | −4 | −2 | −1 | **0** | +1 | +2 | +4 | −2 frames | −1 | +1 | +2 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| septum − middle | 0.049 | 0.030 | 0.077 | 0.095 | **0.103** | 0.093 | 0.070 | 0.019 | 0.003 | 0.040 | 0.040 | −0.001 |

The offset 35 and the file number f + 1 are the best of their neighbours on both axes. On the GFP channel (c0003,
background subtracted) the label with `width` 11 holds 16.4, 51.2 and 73.9 at t0100, t0300 and t0505, and the
same rows 10 to 20 columns beside the lane 4.5, 10.9 and 12.0.

## Frames the table does not cover

- **A frame without rows** was not tracked (pos0_GL01: the table ends at frame 531, the files go on to t0600).
  It is refused; the error lists the frames the table has rows at and the files they are.
- **A frame at which the table lists fewer cells than the lane holds.** Every row carries `total_cell_in_lane`,
  the cells MoMA counted in the lane at that frame, and at some frames the table has fewer rows than that: it
  leaves out cells (those still alive when the tracking ends, among others). In pos0_GL01 these are the frames
  505..531 (158 cells missing in all, down to one cell listed in a full lane); in other lanes also runs in the
  middle (pos0_GL03: 30..36, 215..229, …). Such a frame is refused too, since an unlisted cell would be
  background on a raw that shows it; the error lists the frames at which every cell is listed. Narrow the urls of
  the label **and of its raw** to those (the example: t0001..t0505), or set `unlisted_cells: true`.

## The array

- **Axes** `zyx`; z counts the frames bound, in the order of their file numbers (the order
  `tiff-zip-channel-files-krokicki-104` gives the raw with the frame as its plane key). Access `plane`: once the
  table is read a plane costs no bytes. `read` paints the region it is asked for and keeps nothing.
- **Values.** 0 background, **`cell_ID + 1`** on a cell's rows: the tables number their cells from 0. A `cell_ID`
  is one cell from its birth to its division or exit, so it keeps its value through the frames; its daughters
  are new ids (`parent_ID` + 1 is the mother's value). Background means "no cell listed here": the row between
  two neighbours, the lane's walls, and everything outside the band.
- **dtype** `uint16`, `uint32` when the table's largest `cell_ID` + 1 passes 65,535.
- **Voxel size**: what the first frame file states for y and x (ImageJ `unit` with X/YResolution), else `None`
  (these files state none; the record gives 65 nm). z has none.

## Params, and how each is chosen

None needs `harness describe`.

- **`row_offset`**: leave it out and bind the lane's `ExportedCellStats_<lane>.csv`; the snippet reads the
  offset there and checks the csv's `imageHeight` against the frame files and the table's lowest row against the
  interval. Without the csv, the error names the csv files of the frame files' folder. Set `row_offset` only for
  a lane without that export, to the first row of the region MoMA tracked in.
- **`width`** (default: the whole width): the band a cell is marked over, centred, odd for an odd image width.
  Measure it on the raw: the width at half height of the cells' column profile. For pos0_GL01 the GFP profile over
  the cells' rows peaks at column 50 of 101 and is above half its height on columns 45..55 (the lane in phase
  contrast on 44..55), so the example sets 11.
- **`first_file`** (default 1): only for a lane MoMA loaded from a later frame; the `.timm` file names the range.
  A wrong value shows as frames without rows, or as cells that sit beside the raw's.
- **`unlisted_cells`** (default false): `true` takes the frames at which the table lists fewer cells than the lane
  holds. Prefer narrowing the urls; set it for a lane whose incomplete frames are scattered, knowing that the
  unlisted cells are background there.

## Known limits

- A cell is a rectangle (its rows times the band), the same width for every cell; the table has no outline.
- A cell that touches the top of the tracked region (`vertical_top` 0, a cell leaving the lane) is cut there.
- One lane per label. The lanes of the later dates (2017 on) are one TIFF stack per lane, not a file per frame:
  their tables parse, their stack is refused by this snippet.
- `ExportedCellStats_<lane>.csv` is read for its header only; the per-cell records below it are not.
- `parent_ID`, `genealogy`, `type_of_end`, the lengths and the fluorescence columns are not painted.
- The completeness of a frame is judged by `total_cell_in_lane`; a table without that column is taken as it is.
- The table is parsed whole at every open; one over 64 MiB is refused.

## Tested on

`idr0091-ecoli-mother-machine-lac-induction`: `harness smoke` on the example binding is ok (raw `zcyx`
505 x 3 x 432 x 101, label `zyx` 505 x 432 x 101 `uint16`; 1,477,306 bytes). The label holds 160 cells on 4,298
rows of the table, 6 to 11 cells a plane, and equals a painting made independently of the snippet; 200 random
regions equal the same slices of the whole. `harness crop --n 4` wrote four crops with their labels. The refusals,
zip members (stored and deflated), the later tables' columns, `uint32` ids and regions with steps were run on
synthetic lanes over the harness's local range server.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
