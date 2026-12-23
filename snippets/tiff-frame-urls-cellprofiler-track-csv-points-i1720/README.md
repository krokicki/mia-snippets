# tiff-frame-urls-cellprofiler-track-csv-points-i1720

A 2D time series kept as **one single-page grey TIFF per frame at plain urls**, presented as ONE array with a t
axis (`tyx`), and the **tracked cells of a CellProfiler object table** (`.csv`) of that series as points on the
same `tyx` grid.

Written for `osf-wb2cr-trackrefiner-bacillus-tracking-gt` (TrackRefiner's benchmark of bacilli growing in
microfluidic devices and under agar pads), read from the `analysis` branch of `ingallslab/TrackRefiner` on
`raw.githubusercontent.com`: `01.Raw_data/raw_images_<kind>_<n>/<Series>_T00.tif ...` and
`09.GroundTruth/ground_truth_<kind>_<n>/<Series>.GT.csv`.

**The urls decide what is read:**

| urls | array |
|---|---|
| the frame files of one series | the raw, `tyx`, the frames' dtype |
| one `.csv` and the frame files of its series | the label, `tyx` uint32, on the frames' grid |

A file whose name ends in `.csv` is the table; every other file is a frame. Bind a label with its table and the
urls and `frames` of the raw it pairs with, so both arrays have the same frames.

## Naming the frames

Frame i of the array is the file with the i-th lowest **number in its name: the last run of digits before the
extension, compared as a number** (`Constrained_4_T07.tif` is 7; the `4` is not the last run). Nothing in the
files says the order: each is one page whose ImageJ header says `frames=1`.

- **`frames: N` and the url of the first frame**, for a host that lists nothing. `raw.githubusercontent.com`
  serves files and no directory index, so a glob cannot be expanded there, and a binding that lists every frame is
  hundreds of urls. The snippet reads the url's file and the next N - 1, counting the number up at its width
  (`_T00` with `frames: 35` is `_T00` .. `_T34`; a width of 1 goes `_T9`, `_T10`). N is the record's frame count;
  a label's table says it too (its highest ImageNumber). The last file is asked for at open (its size only), so
  a count past the end raises and names the file. A count that is too low cannot be seen on a raw (it is a series
  cut short); a label raises, since its table then covers more frames.
- **Without `frames`**: the series is the files the urls name, two or more, as plain urls or as globs that
  `io.expand` resolves (`<dir url>/::*.tif` over an HTTP directory index, `<zip url>::<folder>/*.tif`). Their
  names must be one pattern around the number; several patterns raise and list them with a file of each, and so
  does one number on two files. Gaps are kept in order.
- A single url without `frames` raises and says the two ways above; a series of one frame is `frames: 1`.

## The frames

- Every file is one page of one sample per pixel, MINISBLACK, of whole or real numbers. A file of several pages,
  an RGB or a palette frame raises with what tifffile reads in it.
- All frames of one array have one height, width and dtype. Open reads the first frame's header; a frame that
  differs raises when it is read, naming both files. Series differ (1026 x 762, 1026 x 696, 2048 x 2048 in the
  tested dataset): one array per series.
- Values are as stored.
- `voxel_size_nm` is read from the first frame's XResolution and YResolution where ResolutionUnit is inch or
  centimetre and the resolution is above 0: Constrained_3 and _4 state 153846.153 pixels per centimetre, 65 nm.
  The Unconstrained frames state 0 per centimetre and give `None`.
- `access` is `chunk` where the first frame's pixels lie uncompressed in strips that follow each other (every
  tested file: one strip per row, written by Bio-Formats): a read asks for the rows of its box by range, after the
  frame's header. It is `plane` where the first frame has to be decoded (compressed or tiled) or staged whole (a
  deflated zip member, a server without Range); such a frame costs its file.

## The table

A CellProfiler object table: a header line and one row per cell and frame. Columns are found by name; the other
columns (AreaShape_*, Neighbors_*, 40 columns in the tested tables) are not read.

| column | what the snippet takes from it |
|---|---|
| `ImageNumber` | the frame, from 1: **ImageNumber k is the k-th frame of the series** (frame k - 1 of the array) |
| `ObjectNumber` | the cell's number within its frame, from 1 |
| `Location_Center_X`, `Location_Center_Y` | the cell's centre in pixels: column and row, a pixel's centre at its index |
| `TrackObjects_ParentImageNumber_<n>`, `TrackObjects_ParentObjectNumber_<n>` | the row of the cell's parent in an earlier frame; `0, 0` for none. `<n>` is a setting of CellProfiler's TrackObjects (50 in the tested tables); the table must hold one column of each |
| `Location_Center_Z` | where present, must be 0 |

- **Where a cell is marked.** Row `floor(Location_Center_Y + 0.5)`, column `floor(Location_Center_X + 0.5)` of its
  frame, one pixel per row of the table. 0 is "no centre here".
- **`ids: track`** (default). The value is the id of the cell's track: one number per cell from its birth to its
  division, the same on every frame it lives in. A row continues the track of its parent when it is that parent's
  only child; a row without a parent, and each of several children of one parent (the daughters of a division),
  starts a track. Tracks are numbered from 1 in the order of (ImageNumber, ObjectNumber). A parent that is no row
  of the table, or not in an earlier image, raises.
- **`ids: object`**. The value is the row's ObjectNumber, which says nothing across frames.
- Where two cells of a frame round to one pixel the lower id stays (no such pair in the tested tables).
- Raised at open, with what the table holds: a table without the columns above (its header is listed), a row that
  repeats an (ImageNumber, ObjectNumber), a centre that is not a number, **ImageNumbers that are not exactly 1 to
  the number of frames** (both ranges and the frames without a row are named), and centres off the frames (the
  spans of x and y are given: the table was made on other images).
- The table is fetched whole at open (3.7 to 16 MB in the tested dataset) and a read of the label fetches
  nothing: `access` is `chunk`.

## Measured on the tested dataset

Read through the snippet: all 35 frames of Constrained_3 and of Constrained_4, and 11, 7 and 8 frames spread
through Unconstrained_1, _2 and _3 (first, last and between). Each frame equals the file decoded by tifffile, whole
and by box; each label frame, on all frames of the five series, holds the table's rows of that ImageNumber, and
the track ids agree with the parent links derived a second way.

| series | array | table rows | tracks | rows that start a track with a parent | without a parent |
|---|---|---|---|---|---|
| Constrained_3 | (35, 1026, 762) uint16 | 35,187 | 2,151 | 715 | 1,436 |
| Constrained_4 | (35, 1026, 696) uint16 | 34,571 | 2,121 | 863 | 1,258 |
| Unconstrained_1 | (71, 2048, 2048) uint16 | 43,885 | 4,791 | 4,062 | 729 |
| Unconstrained_2 | (23, 2048, 2048) uint16 | 7,910 | 1,459 | 1,056 | 403 |
| Unconstrained_3 | (36, 2048, 2048) uint16 | 20,717 | 3,698 | 2,884 | 814 |

A few parents have more than two children (3 to 30 per table, one of them 6): each child starts a track, as at a
division.

**The centres lie on the cells of the raw frames.** The cells are dark in these phase-contrast frames. Raw at
the marked pixels against the frame's mean:

| series | frame mean | at the marked pixels |
|---|---|---|
| Constrained_3, 35 frames | 12,840 to 13,770 | 5,320 to 7,030 |
| Constrained_4, 35 frames | 12,820 to 12,970 | 4,800 to 6,140 |
| Unconstrained_1, 11 frames | 24,830 to 33,600 | 6,130 to 10,010 |
| Unconstrained_2, 7 frames | 26,730 to 30,770 | 780 to 8,910 |
| Unconstrained_3, 8 frames | 32,680 to 36,410 | 10,420 to 23,590 |

Moving all centres of a frame together by up to 8 pixels along rows and columns, the darkest place is within 2
pixels of no shift on every frame tried (27 frames of the five series). x is the column and y the row: the
other way round, the marks of Unconstrained_1's first frame lie on background (32,684 against 6,288; frame mean
32,166).

**ImageNumber k is frame k - 1.** Each table's ImageNumber runs from 1 to the number of frame files (35, 35, 71,
23, 36). In the microfluidic series the cells move, and the marks of a frame are darker on that frame than the
marks of the frame before or after it: on 33 of 35 frames of Constrained_4 and 27 of 35 of Constrained_3. Under the
agar pads the cells hardly move between frames, the marks of the neighbouring frames lie on cells too (darkest
at its own frame on 12 of 26), and neither the cells' footprints nor their tips told the frames apart: there the
pairing rests on the count and the order alone.

**Two tables of the dataset are not on their raw frames**, and are not in the example binding:

| series | darkest place of the centres against no shift (rows, columns) |
|---|---|
| Constrained_1 (71 frames) | (0, -4) at T00, (-2, -5) at T05, (10, 7) at T20, (12, 8) at T40, (7, 2) at T70 |
| Constrained_2 (40 frames) | (-8, -3) at T00, (-7, -4) at T10, (-4, -3) at T20, (-2, -2) at T30, (0, 0) at T39 |

Unshifted, the marks of Constrained_1 are brighter than the frame's mean on 9 of the 10 frames tried (75 to 138
against 70): they lie beside the cells. The shift changes from frame to frame, so these tables were made on the jitter-removed copies
of the frames, which the record mentions and does not name. **The snippet cannot see this**: such a table opens,
with centres on the frame, and marks the wrong pixels. Bind a table only with the images it was made on, and look
at the overlay.

## Limits

- Read on real data: plain urls with `frames` on raw.githubusercontent.com (smoke, and four crops with their
  labels). Explicit urls out of order, a number of width 1, compressed frames, a frame that cannot be opened by
  range and the errors above (all but a Location_Center_Z other than 0 and a name without a number) were run
  against local copies of the files and small made-up ones. Globs and zip members go through `io.expand` and
  `io.fetch` and were not read on a real host: the OSF zip of this
  record (`https://osf.io/download/82pd6/`) redirects to `*.compat.objectstorage.us-ashburn-1.oraclecloud.com`,
  a host the job was not granted.
- Unconstrained_4 (131 frames) is not read: its frames were not found on GitHub under the names the other series
  have, and in the OSF zip they are RGB, which this snippet refuses.
- The label gives points: not the cells' extent (the table's AreaShape columns are not drawn), and not the
  lineage beyond the track id (which track is whose daughter is in the table only).
- The table is read whole at open, each time a label is opened.
- A table whose frames have no cells at all on some image raises; whether such a frame is empty or was not
  annotated the table does not say.
