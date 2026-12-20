# jpeg-zip-time-series-points-csv-i1209

Reads a **time series whose frames are JPEG members of a zip** as one array with a `t` axis, and reads the
**points that per-frame CSV tables give for some of those frames** (cell centres) as a label on the same `t`
grid.

Written for `zenodo-2535675-u373-phase-contrast-tracking`: 540 grey frames `exp0001.jpg` ... `exp0540.jpg` in
`u3ct3_ULB.zip`, and the tables `cells0001.csv`, `cells0100.csv`, `cells0200.csv`, `cells0300.csv`,
`cells0540.csv` in `annotations_u3_ULB.zip`. `jpeg-zip-glob` and `jpeg-zip-glob-points-csv` read such members as
z planes, which is right for a set of pictures and wrong for a record with time (SPEC §2); they stay as they are
for records without time. No other snippet reads tables with the header `,frame,x,y`.

One snippet reads both, so a label and its raw take their frames from the same members in the same order: both
are given the same `glob`, and the label adds `tables`.

## URLs

Plain zip urls, one or several, each once. Not member urls and not globs: `glob` and `tables` pick members among
all the zips. The raw of the tested record has the frames' zip; its label has the frames' zip and the tables'
zip, in either order.

## The frames (`glob`, no `tables`)

- `glob` is an `fnmatch` pattern over the member names (`*` also crosses `/`). Every match is one frame.
- **Order.** The frames are ordered by **the number in their names**, the last run of digits of the file name
  (folders and the extension are not searched): `exp0100.jpg` is number 100. They are not ordered by the names
  as text, where `img_10.jpg` comes before `img_8.jpg`. Nothing else in a JPEG or in the zip says when a frame
  was taken, so open checks what makes the number an order and raises otherwise:
  - a match without a number in its file name;
  - matches that differ in more than the number (`exp#.jpg` and `mask#.jpg` under one glob);
  - two matches with one number (`a1.jpg`, `a01.jpg`);
  - a gap: the numbers must be every whole number from the smallest to the largest. The error lists the missing
    ones. Frame `t` is then the `t`-th number, counted from the smallest (number 1 is `t` 0 in the tested zip).
- **Array.** `tyx` `uint8` for grey JPEGs, `tcyx` (c = R, G, B) for three-sample ones; always with `t`, also for
  one match. 8-bit JPEGs decoded by libjpeg (`imagecodecs`). The shape is from the first frame's frame header;
  a frame that decodes to another shape raises at `read` and names itself.
- **`voxel_size_nm` is None.** A JPEG states no pixel size (its JFIF density is a print size), and none of the
  tested files carries a calibration; the record's 920 nm is from the Zenodo description.
- **`glob` left out, or matching nothing**: open raises with what the zips hold, each run of numbered names as a
  pattern with its numbers and the other names as they are:
  `.../u3ct3_ULB.zip holds 'exp#.jpg' x540 (# = 1..540)`. The glob is written from that.

## The points (`tables` set)

- `tables` is an `fnmatch` pattern over the member names for the CSV tables: any number of them, in the frames'
  zip or in another zip of the urls. Matching nothing, open raises with what the zips hold
  (`.../annotations_u3_ULB.zip holds 'cells#.csv' x5 (# = 1, 100, 200, 300, 540)`).
- **A table** is comma-separated UTF-8 text (a BOM is accepted, `\n` or `\r\n`, blank lines passed over) whose
  first line names the columns, read by name:

  ```
  ,frame,x,y
  0,100.0,331.0175336996967,47.8747751299934
  ```

  - the **unnamed** column is the point's index, a whole number from 0 (the row index pandas writes; it starts
    again in every table). The point's id is **index + 1**;
  - `frame` is **the number in the name of the frame's image**, written as `100` or `100.0`: a row with frame
    100 is on `exp0100.jpg`, wherever that frame is along `t`. This is what pairs a label frame with a raw
    frame: the number in the image's name and the number in the row, not the order of the tables and not the
    tables' names. (In the tested files a table's name carries the same number: every row of `cells0100.csv`
    has frame 100.0.);
  - `x` and `y` are the point in pixels, **x across (column), y down (row)**, sub-pixel.

  Other columns are not read. A header without exactly these four names once each raises and shows the header.
- **Array.** `tyx` `uint16` on the grid of the frames `glob` matches (the size of the first frame's header), one
  plane per frame. A row marks **the pixel whose centre is nearest to (y, x)**, row `floor(y + 0.5)`, column
  `floor(x + 0.5)`, with its id. With `radius` it marks the disc of the pixels whose centre is at most `radius`
  pixels from that pixel, cut at the frame's border. Where discs overlap, a pixel takes the nearest point (the
  earlier row on a tie). 0 is background.
- **A frame no table has a row for is 0 throughout.** In the tested record 5 of the 540 frames have a table
  (frames 1, 100, 200, 300, 540: `t` 0, 99, 199, 299, 539). On the other 535 a 0 says *not annotated*, not *no
  cell*: the cells are there in the raw. A consumer of the label must know this.
- **Ids are per frame.** Id 5 on frame 100 and id 5 on frame 200 are two rows that happen to share an index;
  the tables do not link cells across frames, so the label is not a tracking label.
- **The disc is a marker, not the cell.** A table says where a cell's centre is, not how large the cell is.
- **Checked at open, on every row of every table**: the header; the number of fields; index a whole number from
  0, once per frame over all tables, at most 65534; frame a whole number that is the number of a matched frame
  (the error gives the range); x and y finite and their pixel inside the frame. A point outside the frame is
  refused, never shifted or clipped: it means another unit or another series.

## How the params are chosen

- `glob`: from the record's `path_pattern` for the raw, or from the error of an open without it, which lists the
  numbered names of each zip. A label takes its raw's glob.
- `tables`: from the record's `path_pattern` for the label, or from the error of an open whose `tables` matches
  nothing.
- `radius`: default 0, the one pixel a row names. A larger marker is a choice of the binding, to be given a
  reason: smaller than the annotated object and than half the smallest distance between two points of a frame,
  so that no disc reaches into another. For the tested record see the example binding.

No param needs `harness describe`.

## What a read costs

- `open_array` reads the zips' directories, the first frame's file (about 28 KB in the tested zip; only its
  frame header is parsed, nothing is decoded) and, for a label, every table. No frame is decoded.
- `read` takes one frame: `region["t"]` is an index (a slice raises; `t` may be left out only for a series of
  one frame). The frame's JPEG is read from the zip by range, inflated and checked against its CRC (`zipfile`),
  and decoded whole, because a JPEG cannot be decoded in part: `access` is `plane`. The last frame decoded is
  kept, so boxes on one frame cost one read. A label read costs no bytes: the frame is painted from the rows
  held since open.
- The ranges come in the 1 MiB blocks `io` keeps, and a block of the tested zip holds about 30 frames (28 to
  36 KB each, deflated): a frame costs at most the one or two blocks it lies in, frames near each other in the
  zip share them, and the whole series is the zip's 17 blocks (17.6 MB), never a request per frame. That
  matters on Zenodo, which answers 429 to requests that come too fast.
- A zip whose server gives no ranges is staged whole once (`io.fetch`) and read in place.

## Limits and what was not established

- **Sub-pixel convention.** The tables do not say whether a whole-number coordinate is a pixel's centre or its
  corner. They are read as centres (nearest pixel), as plotting libraries that would write such a table count
  them; the other reading moves a mark by at most one pixel, against cells tens of pixels across. On the tested
  frames the marks lie on the cell bodies (see the binding).
- **Frame numbering.** `frame` is matched with the number in the image's name. The tested series is numbered
  from 1 and so are its tables. A dataset whose images are numbered from 0 and whose tables count from 1 (or
  the reverse) is not read right by this snippet, and nothing in such files would say so.
- **Time between frames** is not in the files (the record says 4 minutes); an Array carries no time step.
- One series per array: a glob over two series (two name patterns) is refused, not concatenated.
- JPEGs that are not 8-bit with one or three samples (12-bit, CMYK) are refused. EXIF orientation is not applied.
- Nested zips (a zip inside a zip) are not read.
