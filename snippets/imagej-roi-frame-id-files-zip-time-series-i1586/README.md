# imagej-roi-frame-id-files-zip-time-series-i1586

Reads the **cell outlines of a tracked time-lapse**, kept as loose ImageJ `.roi` files in a zip, one file per cell
per frame named **`<frame>-<tracking id>.roi`** (`36-3.roi` is cell 3 in frame 36, as a Phasefocus Cell Analysis
Toolbox export writes them), as **one instance label with a t axis** (`tyx`) on the grid of the frames' TIFFs. A
pixel holds the tracking id of the cell that covers it, so a cell keeps its id from frame to frame.

It is a label reader only. Bind the frames as raw with `tiff-zip-time-series-i1198` over the same TIFF glob.
`imagej-roi-files-tiff-grid-i1108` fills the same kind of loose `.roi` files onto one `yx` plane with ids by url
order and ImageJ's fill; it stays right for one image with its ROIs, and this snippet is the one for a folder of
`<frame>-<tracking id>.roi` files over a series. No ImageJ ROI library is on the harness allowlist, so
`snippet.py` parses the `.roi` files itself (`struct`). It has no params.

## `urls: [<zip url>::<folder>/*.roi, <zip url>::<folder>/*.tif]`

Glob urls are taken (`io.expand`); every file named `*.roi` is an outline and every `*.tif`/`*.tiff` a frame.
macOS sidecars (`__MACOSX/...`, `._36-3.roi`) are passed over. Anything else, or a kind that is missing, is an
error that lists the zip's folders of `.roi` and TIFF files with their counts.

- **The TIFFs say which frames there are.** One TIFF per frame, a zip member or a plain url; a file's frame is
  the last number in its name (`25112020_D3_1_Phase-0036.tif` is frame 36), the rule `tiff-zip-time-series-i1198`
  orders a raw of the same files by. They must be a whole run (every number from the first to the last), and the
  array has one frame for each: frame `i` is the TIFF numbered `first + i`. The first TIFF's header gives the
  grid (y and x size) and the voxel size (OME `PhysicalSize`, or ImageJ `unit` with `X/YResolution`; `None`
  otherwise). No pixel of a TIFF is read, and the other TIFFs are not opened: that the frames share a size is
  the raw reader's check.
- **The `.roi` files** are members of one zip, named `<frame>-<tracking id>.roi` with two whole numbers; any
  other `.roi` name is an error that quotes it. A file belongs to the frame whose TIFF has its first number, so
  **label frame i is raw frame i** without counting or sorting anything; a `.roi` whose frame has no TIFF is an
  error that gives both runs of numbers. A frame with no `.roi` is an empty plane. Tracking id 0 and two files
  for one cell in one frame are errors.
- **The header is asked too.** A `.roi` written from a stack carries the position it was drawn on, and this
  export writes the cell's id as the ROI's name. A file whose header position (or hyperstack frame position) is
  set and is not the frame its name gives, or whose ROI name is a whole number other than the id its name gives,
  is an error: the two numbers of a name are never taken the wrong way round silently.
- **The array** is `tyx`, `uint16` (`uint32` when an id is above 65,535). Where two cells' pixels overlap, the
  higher id is kept.
- **ROI kinds.** Traced outlines only (type 8, subtype 0, int16 coordinates), the one kind the export holds.
  Polygons, freehand outlines, shapes and sub-pixel coordinates are refused with the file's type, subtype,
  options and version: how their vertices lie on the pixels was not established here (below).
- **Wrong image guard.** An outline wholly outside the TIFF's grid is an error; one partly outside is clipped.

## How an outline is filled

The vertices of these outlines are **the cell's own boundary pixels**, not pixel corners: consecutive vertices
are a pixel apart, diagonals included. So a pixel belongs to a cell when it is a vertex of its outline or lies
strictly inside the polygon through the vertices (even-odd, whole-number arithmetic). A pixel that an edge
between two vertices more than a pixel apart passes through is neither, and is left out (such edges are rare:
371 of 1.18 million in the first well).

This is not ImageJ's own fill (integer coordinates as pixel corners, a pixel inside when its centre is), which
loses the cell's bottom and right boundary pixels. It was chosen by the areas the record's own tables give, see
"Tested on". There is no param for another convention.

## What a read costs

- **Open** reads the zip's directory through the harness (`io.expand`, the same listing the raw's glob needs) and
  the first frame's TIFF (its header by range, or the whole file where it is a deflated member, as in the
  example: 0.4 to 0.8 MB, the file the raw reader stages too). Nothing of the `.roi` files.
- **The first read**, of any frame, takes every `.roi` of the series at once: the zip's central directory for
  the members' offsets (`zipfile` over `io.open(<zip url>)`; 20 MB for the example's 146,800 members, once per
  job and shared with the other arrays of the zip), then the run of the zip the members lie in, by range
  (`io.read_many` where the harness has it; members less than 1 MiB apart are one run, at most 64 MiB asked for
  at a time). In the example a well's `.roi` files lie in one run of 7.5 to 16.7 MB, in no order of frames, with
  their macOS sidecars between them, so the files of one frame are spread over the whole run and reading by
  frame would save nothing: one to three requests instead of 11,314 to 24,418. Each member is inflated here,
  checked against the size and CRC of the directory, and parsed; a file that is not read fails there, with its
  name.
- **Later reads** fetch nothing. A read fills the outlines of its frame that reach the box, over the box only
  (about 1 ms for a whole 615 x 615 plane of 25 cells). `access` is `plane`.

## Known limits

- The fill is the outline with its interior. On 4 to 17 % of a well's outlines the label has more pixels than
  the area in the well's table (mostly 1 or 2 more, at most 142), never fewer. An outline cannot say what the
  table left out (a hole in the cell is the likely reason; not checked, the record holds no masks).
- The zip's server must take range requests: the harness's own listing of a zip, which the glob urls need, reads
  by range.
- Only the first TIFF is opened. A frame of another size among the TIFFs is not noticed here.
- The outlines are held in memory after the first read (about 10 to 25 MB for a well of the example).
- Only `<frame>-<tracking id>.roi` names and traced outlines. A series of ROIs kept in one RoiSet zip, or named
  otherwise, is another snippet's.
- The voxel size is what the first TIFF says: 812.2824 nm in `25112020_D3_1` and `25112020_A3_4`, none in the
  other two wells of the example (label and raw agree, as both read the same file).

## Tested on

`zenodo-7675462-cellphe-phase-tracked-cancer-cells` (examples/): the four wells of `example_data.zip`, each a
raw of 481 frame TIFFs (`tiff-zip-time-series-i1198`) and a label of its `<date>_<well>_Phase/*.roi` folder.

- `harness smoke` on the example (cap 5 GB, host `zenodo.org`): ok, raw and label `[481, 615, 615]` for three
  wells and `[481, 614, 614]` for `24102019_A3_4`, 30,215,345 bytes fetched (the zip's directory, one well's
  `.roi` run and the frames read). Warnings: `raw 3: dtype uint8 is not the record's ['uint16']` (the record's own
  note on `05062019_B3_3`) and, for each label, `dtype uint16 is not the record's ['unknown']`.
- `harness crop --n 4 --seed 1`: 4 crops written (well `25112020_A3_4`, frames 22 and 150; two placed on an
  annotation), 35,593,262 bytes fetched, the same warnings; `harness preview` draws the outlines round the bright
  cells. `harness verify` finds only `crop.json has no licence` on each crop: the issue's record block, which the
  run was given as the record, carries no licence field.
- `harness crop --n 8 --seed 1` on the binding the worker wrote for commit `70e594e` (this example with that
  `snippets_commit`; sha256 `7c5309e7...`), from an empty cache: 8 crops written (`25112020_A3_4` frames 22 and
  150, `05062019_B3_3` frame 302; four placed on an annotation), 48,333,453 bytes fetched, no errors, the same
  warnings and the same one `harness verify` finding. The job was served 16 requests (one HEAD of the zip and 15
  ranges: the zip's directory, the first frame of each well, three raw frames and the `.roi` runs of two wells).
  zenodo.org answered another 127 with 429: its limit for this address (133 requests a minute) was used up by
  other jobs (`x-ratelimit-remaining: 0`). `io` waits those out, so the job took 6 min 38 s for 5 s of work.
  With an empty cache the first bytes of a job are the zip's directory, which the raw reader's glob asks for
  before this snippet is called.
- First read of a well's label: 12.6 to 15.7 MB fetched in 16 to 19 s for the three larger wells (their `.roi`
  runs are 11.4 to 16.7 MB; whole 1 MiB blocks are fetched), then 2 to 5 ms and no bytes for a whole plane.

**The names, against the files and the tables.** All 71,452 `.roi` files of the four wells are version 227,
type 8 (traced), subtype 0, options 0, with int16 coordinates. In every one the header's position is the first
number of the name and the ROI's name is the second. Each well's `<date>_<well>_Phase-FullFeatureTable.csv`
(Frame, Tracking ID, ...) has exactly one row per `.roi` file and no other: the sets of (frame, tracking id)
are equal in all four wells (11,314, 16,458, 24,418 and 19,262). First numbers run 1 to 481 with none missing,
as the TIFFs `..._Phase-0001.tif` to `-0481.tif` do; second numbers go to 521, 1,170, 1,212 and 679. Read the
other way round (first number as id), only 6 to 10 % of the names have a row.

**The fill, against the tables' areas.** `Area (µm²)` divided by the squared pixel size is a whole number of
pixels. For `25112020_D3_1`, whose TIFFs state 812.2824 nm, the label of a cell has exactly that many pixels on
10,617 of 11,314 outlines (93.8 %), more on the rest (505 of them by 1 or 2) and fewer on none. ImageJ's fill of
the same vertices gives a ratio of area to pixels that spreads from 0.686 to 0.760 µm² (0.6598 expected), so it
is not what was measured. Among the 353 outlines with an edge longer than a pixel, leaving out the pixels on
such an edge matches 290 exactly, keeping them 193. For `25112020_A3_4`, which states the same pixel size, the
count is exact on 82.7 % of its outlines and never smaller. The TIFFs of the other two wells state no pixel
size; with the one that fits each table best (0.81273 and 0.81248 µm) the counts are exact on 97.3 % and 95.7 %
and never smaller.

**Frames and frame, against the raw.** Read through the harness's loader and `io` for all four wells, frames 0,
35, 240, 479 and 480: each label plane equals the fill of the `.roi` files numbered `t + 1`, holds every
tracking id the table lists for Frame `t + 1` and no other, and a box or a strided read equals the same slice
of the plane. The cells are bright on a dark field: on frames 0, 240 and 480 the raw's mean inside the label
minus outside is 10,005 to 17,391 grey levels as read in the three uint16 wells (56 to 65 in the uint8 one) and
at most 0.64 of that with the label flipped along y or x, transposed or moved 15 px. Against the raw
frames 20 before and 20 after frame 240 the same label gives 0.37 to 0.62 of what it gives on frame 240. So
the outlines lie where the files put them, on the frame their first number names.

**Reads.** On the staged bytes of all four wells with this file's `_outline` and `_fill`: a box read equals
the same slice of the whole plane on 3,500 random boxes, and no outline reaches outside its well's grid
(615 x 615; 614 x 614 for `24102019_A3_4`).

**Synthetic files** over the harness's range server, through the loader (not on real data): stored and deflated
members, TIFFs numbered from 5 with an empty frame, a cell moving between frames under one id, overlapping
cells, plain-url TIFFs, an id above 65,535 (`uint32`), a harness without `read_many`, macOS sidecars, every
refusal above, and the fill against a pixel-by-pixel reference on 60 random outlines (edges through pixel
centres included) and on discs traced by their boundary pixels, whose fill is the disc.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
