# ltdb-track-points-tiff-planes-i735

A label only. Reads the cells of **one frame** of a Leukocyte Tracking Database (LTDB) **track table** and marks
them on the grid of that video's planes at that time point, as a `zyx` instance label. Written for issue 735
(figshare collection 3827890), whose raw is read by `tiff-zip-channel-files-krokicki-104` and whose tables no
snippet read:

```
GT_TRACKS.zip (figshare 10639546, 0.34 MB, members deflated)
  CS001_a_GT.csv ... CS018_a_GT.csv, LTDB001_a_GT.csv ... LTDB020_a_GT.csv (some with a _b)     44 tables
TIFFS_CS001_CS018.zip (figshare 10637359, 1.04 GB, members deflated)
  CS018/CS018_Z000_C000_T000.tif ...     59,430 single-page uint16 TIFFs, one per plane, channel and time point
```

A table holds positions, not voxels: it says where a tracked cell's centre was, not which voxels the cell covers.

## The table

Text separated by `;`, without column names:

```
CS018_a;0.56;0.56;3;30      line 1: <VideoID>_<population>;dx;dy;dz;dt    voxel size in um, frame interval in s
1;0;0;0;0                   line 2: five 0/1 flags, one per channel
1;42.46;11.92;2.41;1        every later line: track_id;x;y;z;t
```

- **Line 1** gives the video and the voxel size; dx, dy and dz must be positive. dt is not used.
- **Line 2** is not a channel number. It is a flag per channel, 1 where the tracked cells appear: flag n (from 0)
  is the files `_C00n`. `0;0;1;0;0` (CS001) is C002, `1;0;1;0;0` (CS004) is C000 and C002, and `0;0;0;0;0` (CS003)
  flags none. The snippet checks the line is five flags and does not use it, since a position is the same in every
  channel. Measured, the mean raw at the marked voxels against 600 random voxels: CS018 (`1;0;0;0;0`) 3196 against
  959 in C000 and no different from random in C001 to C003; CS001 (`0;0;1;0;0`) 1725 against 80 in C002 and 30, 397
  and 49 against 38, 295 and 98 in the others.
- **Rows**: `track_id` is a whole number from 1, x, y and z are decimal numbers in micrometres, and `t` is a whole
  frame number from 1. A BOM, CRLF line ends and blank lines are accepted. A line that is anything else raises an
  error that names it. A row at t 0 is refused: the frame would then not count from 1 (below).

## Urls

**Exactly one table and the plane files of its video**, in any order. A file whose name ends
`_Z<n>_C<n>_T<n>.tif` is a plane; any other is the table. Globs are taken (`io.expand`), over a zip's members or
an HTTP directory index, and so are plain urls. Bind the glob of the raw the label pairs with
(`<zip url>::CS018/CS018_Z*_C*_T000.tif`), so the label has the raw's grid.

- **The planes** cost the zip's listing, which the raw has read, and the header of one file (the lowest channel's
  Z 0 at the frame's time point; a deflated member is staged whole, about 30 kB here). No pixel is read. The files
  may be of one channel or of all, and of one time point or of many: the grid is taken from those at
  `T = frame - 1`. Their Z numbers must be each of 0 .. nz-1 once in every channel bound, because the table's z is
  measured from the first plane of the whole stack.
- **The table** is read whole at open, by range when the file allows it and staged when it does not.
- The planes must be of the table's video: their `<VideoID>` must be the one in the table's file name
  (`<VideoID>_<a|b>_GT.csv`, `<VideoID>_<a|b>_OP<n>.csv`) or the one on its line 1. Either is accepted because
  the database has one table where the two differ: `LTDB004_b_GT.csv` says `LTDB005_b` on line 1.

## Where a cell goes

```
plane  = floor(z / dz)       row = floor(y / dy)       column = floor(x / dx)       files _T(frame - 1)
```

The coordinates are micrometres from the top-left corner of the first plane, so voxel i covers i·d up to
(i + 1)·d. The division is exact (decimal fractions, not floats), so a coordinate on a voxel's edge goes to the
voxel it starts. Measured on the pixels of the tested zip, the mean raw (3 × 3 pixels) at the marked voxels:

| video, frames, cells | as read | x and y swapped | y from the bottom | z from the last plane | files `_T(frame)` | 600 random voxels |
|---|---|---|---|---|---|---|
| CS018 C000; 1, 30, 59; 32 | 3196 | 914 | 1091 | 1184 | 3087 | 959 |
| CS007 C000; 1, 15, 28; 35 | 5103 | 461 | 1029 | 777 | 4440 | 360 |

z shows the corner origin by itself: in 6 of the 18 CS tables the largest z is exactly the centre of the last
plane, (nz − 0.5)·dz (40.5 um of 14 planes of 3 um in CS018), and in 5 the smallest is the centre of the first.

**The frame counts from 1, the file names from 0.** No table of the 45 has a row at t 0; in 16 of the 18 CS
videos the table's largest t equals the number of time points (60 for CS018, whose files are T000 .. T059) and in
none does it pass it. The cells move little between frames, so the pixels say it weakly, but the same way in
every video measured (the table above, and 1725 against 1214 in CS001).

## The array

- **Axes** `zyx`, shape (planes, rows, columns) of the video's stack: (14, 135, 143) for CS018. The plane size
  differs per video. Access `plane`: a plane costs no bytes once the table is read. `read` paints the region it is
  asked for and keeps nothing.
- **Values.** 0 for background; a cell holds its **`track_id`**, the number that names its track through the
  frames. Ids start at 1 in every table, so the `_a` and `_b` tables of one video (two cell populations) are two
  entries, not one. Background means "no tracked centre here", not "no cell": the tables hold the cells the
  operators tracked, between 1 and 63 in a frame.
- **dtype** `uint16`, or `uint32` when the table's largest `track_id` passes 65,535 (the largest in the database
  is 89): decided by the whole table, so every frame of it has the same type.
- **Voxel size**: the table's dz, dy, dx in nm (3000, 560, 560 for CS018). The TIFFs are not calibrated.

## What is refused

- **A row of the frame outside the stack** is refused, not dropped and not moved: the error counts them, names
  the first with its line, and gives what the stack covers beside the range of the rows. Of the 1538 frames with
  rows in the 18 CS tables (3785 cells) two are refused: frames 33 and 34 of CS011, where track 5 is at y 159.15
  um and the stack ends at 158.95 um (187 rows of 0.85 um). Those two frames cannot be bound; rows of other frames
  are not looked at.
- **A frame without a row**, **a `track_id` twice in the frame**, and **two cells in one voxel**. Neither of the
  last two happens in any frame of the 45 tables.

## Params, and how each is chosen

Neither needs `harness describe`.

- **`frame`** (must be set): the table's t to mark, **one more than the T of the paired raw** (frame 1 for
  `_T000`). Open without it, or with any value: the error lists the frames the table has rows at as runs
  (`1..60`; `71..220` for CS015, whose cell enters late) and the T of the plane files bound. A frame whose files
  are not among the bound planes raises the same list.
- **`radius_um`** (default 0): a cell marks one voxel. With `radius_um` R every voxel whose centre is within R um
  of the centre of the cell's voxel is marked too: a ball in space, measured with the table's dx, dy, dz, cut at
  the stack's faces. In micrometres and not in voxels because the voxels are far from cubic (0.56 × 0.56 × 3 um):
  R = 5 reaches 8 voxels in y and x and one plane in z. A voxel in reach of several cells takes the nearest, the
  lower `track_id` of two equally near. The table states no size, so a ball is the binding's choice of mark. On
  frame 1 of CS018 (10 cells) R = 0 marks 10 voxels, 0.56 marks 50, 3 marks 881 and 5 marks 5258.

## Known limits

- One frame per entry; the label has no time axis, as the raw has none.
- One table per entry.
- Read against planes: the 18 CS videos. The 26 LTDB tables and `SQUARE_GT..csv` parse (the format, one row per
  track and frame, no two cells in a voxel), but the zip of the LTDB planes was not among the urls of the issue,
  so no LTDB table was opened on its stack. The operators' tables (`OP_TRACKS/*_OP<n>.csv`) were not read; the
  record says they have the same structure.
- The table is read whole at every open (the largest is 173 kB); one over 16 MiB is refused.

## Tested on

`figshare-c-3827890-ltdb-leukocyte-tracking-intravital`: `harness smoke` on the example binding (CS018 at T000
and T059 with frames 1 and 60) is ok, both labels zyx 14 × 135 × 143 `uint16`. Every frame with rows of all 18 CS
tables was opened through the loader (1536 open, the two above refused), the marked voxels and ids of the first
and last frame of each compared with the table, and regions (indices, steps, reversed) read equal to the same
slices of the whole array, with and without a ball; the ball equals a brute-force one.
