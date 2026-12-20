# tiff-frame-stacks-csv-points-tzyx-i1222

A time series kept as **one ImageJ TIFF z-stack per time point**, read as one `tzyx` array, and the points of a
comma-separated table (detections, or the rows of tracks) marked on that array's grid. Written for Zenodo 22694247
(`1_CH00_000000.tif` … `1_CH00_000029.tif`, `1_CH01_…`, `detections.csv`, `tracks.csv`).

The urls decide what is read:

| urls | array |
| --- | --- |
| the stacks of one channel | the raw: `tzyx`, the files' dtype (`uint16`), `access: chunk` |
| one table and the stacks of the raw it pairs with | a label: `tzyx` on the raw's frames and grid, `uint16` (`uint32` when an id passes 65535), `access: plane` |

A url whose name ends in `.tif` or `.tiff` is a stack; any other url is the table (at most one). Urls are plain
file urls; a `<dir url>/::<glob>` over an HTTP directory index is expanded (Zenodo serves no index, so its files
are listed one by one). Members of an archive are refused.

## The raw

- **Frame order.** The frame number of a file is the last run of digits of its name before the extension
  (`1_CH00_000017.tif` → 17). Frame i of the array is the file with the i-th smallest number, whatever order the
  urls come in. The rest of the name must be the same in every file, so the files of two channels are never one
  array (the error lists the series); a name without a number and two files of one number are refused.
- **A file** is an ImageJ TIFF whose first IFD describes the whole stack: `images=` equal to `slices=`, no
  `frames=` or `channels=` above 1, one uncompressed strip per plane, the planes one after another behind the
  header, as ImageJ reads them (plane k at the first data offset + k × plane size). No IFD but the first is read.
  A hyperstack, a compressed stack, a BigTIFF, a TIFF that is not ImageJ's, and a file too short for its planes
  are refused with what the header says.
- **Cost.** `open` reads the first file's header (one request). Every other file's header is read when a plane of
  its frame is first asked for, and compared with the first's: a frame of another shape or dtype raises and names
  both files. The headers are not interchangeable: in this dataset the planes begin at byte 287 in most files and
  at 286 in others (the description states `max=137.0` or `max=93.0`), so each frame uses its own file's offset.
  `read` fetches, by range, the rows the region covers of the planes it covers (`io.read_many`, all planes of a
  box in one call), at full width: a 256 × 256 patch is 440 kB of a 134.8 MB file. A server that answers no range
  gets its files staged whole, one per frame read, and the array then reports `access: frame`.
- **Voxel size**: ImageJ's `unit` with X/YResolution (pixels per unit) and `spacing`; `None` where the header
  names no unit of length, as in this dataset.

## The label

The table is comma-separated text, one point at one frame per line. It is read whole at open (2.4 MB and 1.4 MB
here); of the stacks only the first file's header is read, for the grid. The stacks are those of the raw the label
pairs with, all of them, so that frame i of the label is frame i of the raw.

- **Columns.** `t`, `z`, `y`, `x` and, where the table has it, `track_id` are read by name; any other column
  (`amp`, `int`) is not read. The names come from the table's first line (`t,z,y,x,amp,int`). A table whose first
  line is numbers has no names: `params.columns` gives them.
- **`t` is the number in a stack's file name**, not a position in the urls. A row whose `t` is no stack's number
  is refused, with the frames the table has and the frames the stacks are: a table counted from 1 against files
  counted from 0, or a label given fewer stacks than its table covers, fails there. A stack whose number has no
  row is an empty frame.
- **`z`, `y`, `x` are voxel indices** of the stack (plane, row, column), a voxel's centre at its index: a point
  marks the voxel `floor(v + 0.5)` along each axis. A row outside the grid is refused, never dropped, with the
  ranges of the table and of the grid.
- **Values.** With a `track_id` column a point's voxel holds `track_id + 1` (ids count from 0, and 0 is the
  background): the same value in every frame of a track. Without one it holds the number of its row among the
  table's rows, from 1: every detection its own id. Every other voxel is 0. A mark is one voxel; the tables give
  no size.
- Two rows of one frame in one voxel, and a `track_id` on two rows of one frame, are refused.

### Choosing `columns`

Only for a table without a header line; leave it out otherwise (a table that names its own columns refuses it).
Without it the open raises with the table's first line and its number of fields. The names and their order come
from the deposit's documents — for `tracks.csv` of Zenodo 22694247 the README of the derivative record 22696913:
"a numeric file without a header, with columns in this order: `track_id,t,z,y,x`" — one name per column, in the
file's order (the error shows the first line to count them against). An order is then checked on the pixels, not
taken on trust: a wrong order puts rows outside the grid (refused) or onto dark voxels.

## What was measured on Zenodo 22694247

On frames 0, 1, 15 and 29 of CH01 and frame 0 of CH00, downloaded whole:

- **Reads**: six regions (single planes, boxes of planes, stepped and reversed, the last rows and columns, files
  with either data offset) read through the harness equal the same regions of the files read by tifffile.
- **`t` = file number**: mean CH01 at the detections of t 0, 15, 29 is 960, 1227, 1230 on the file of that number
  and 47 to 709 on a file of another number (t 0 on file 1: 709; t 15 on files 0 and 1: 183, 220).
- **Order and origin of z, y, x**: mean CH00 at the marks of frame 0 is 465 as (z, y, x) against 6 to 21 in the
  five other orders, and 361 to 453 one voxel off along any axis; the intensity centroid in a 7 × 7 × 7 box around
  each mark is (+0.03, −0.01, +0.02) voxels from the table's position. So indices count from 0, centre at index.
- **Which channel**: the same centroid in CH01 is (−0.49, −0.31, −0.37) voxels off, and `amp` correlates with the
  CH00 value at the mark at 0.85 (CH01: 0.42): the positions were fitted on CH00 (DNA).
- All 28,105 detections and all 25,076 track rows are marked (no row outside, no two in one voxel): every frame
  of both labels equals the table's rows of that `t` at their rounded voxels, with their values.

## Limits

- ImageJ stacks only, one channel and one time point per file, uncompressed. A stack of another writer or a
  compressed one needs another reader.
- Only the first file's header is checked at open; a frame of another shape is found when it is read.
- The number of frames is the number of urls: a missing file is a missing frame, not a gap (frames are ordered by
  number, and the numbers need not be consecutive).
- A table of tab-separated text, or one whose positions are not voxel indices (lengths, 1-based indices), is not
  this snippet's: nothing is scaled or shifted.
- Track edges are not drawn: a track is its points, one per frame, sharing a value.
