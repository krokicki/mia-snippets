# tiff-time-series-npy-frame-points-i1224

A TIFF time series as **one array with a `t` axis**, and the per-frame point tables made on it as a **points
label with the same `t`**. Written for issue 1224 (Zenodo 21644564, DARE2d: cell divisions marked by hand in
SiR-actin movies of chick neuroepithelium), whose movies the catalog read one time point at a time and whose
point files it read as images:

```
data.zip::data/demo/neuroepithelium/
  set_1/  MAX_Image_2_pos1_1_celldivisionlevel.tiff   33 x  768 x  768 uint8   + division_position0..32.npy
  set_2/  Image_3_t1-100-Z9_contrast_bis.tiff        100 x  768 x  768         + 0..99
  set_3/  Image_1-Z9_contrast.tiff                    84 x 1024 x 1024         + 0..83
  set_4/  Image_2_3_4-pos2-1.tiff                    100 x  768 x  768         + 0..99
  set_5/  Image_6_pos1-ant-z8.tiff                   186 x 1024 x 1024         + 0..185
  set_6/  Image_6_pos2-post-z8.tiff                  186 x 1024 x 1024         + 0..185
  set_7/  siractinE2_..._ant_z9-celldivisionlevel.tiff   56 x 1024 x 1024      + 0..55
  set_8/  siractinE2_..._post_z9-celldivisionlevel.tiff  56 x 1024 x 1024      + 1..55 (no file for frame 0)
  set_test/  movie_M-z5.tif                           11 x 1024 x 1024         + 0..10
```

It supersedes `tiff-zip-member-timepoint-dtype-i1147`, which presents one time point of such a TIFF per bound
array (`t` as a param): what that snippet reads, this one reads whole, with `t` an axis.

The urls say which of the two it is:

- **one TIFF**: a raw (or a label stored as a TIFF movie);
- **`.npy` files and one TIFF**: the point files of that movie's frames, a label.

Files are told apart by their names: a url that ends in `.npy` (any case) is a point file, anything else is the
movie. Globs are taken (`<zip>::<glob>`, `<dir>/::<glob>`) and expanded with `io.expand`; the urls may come in
any order. Any other mix (two TIFFs, point files without a movie) raises with what was given.

## Raw: one TIFF, frames along `t`

The first series of the file as tifffile reads it, without its axes of length 1 (other than y and x), each axis
by the letter the file gives it: `T` is t, `Z` is z, `C` and `S` are c. An ImageJ stack with `frames` or an
OME-TIFF with `SizeT` (tifffile `TYX`) opens as `tyx`, `TCYX` as `tcyx`, `TZCYX` as `tzcyx`.

- **The order of the frames is the file's**: the index along its time axis, which for a stack of pages is the
  page order. Nothing is sorted and no name is read.
- **A plain multi-page TIFF names no axis for its pages** (tifffile `QYX` or `IYX`; set_1..set_8 are written by
  tifffile with the description `{"shape": [33, 768, 768]}`). Whether they are frames or the planes of a stack
  the file does not say, and the snippet does not guess: open raises with the file's axes and shape until
  `axes` says it (`tyx`). This is where it differs from the snippet it supersedes, which read such pages as z.
- **A read names one frame** (`t` an index, SPEC §2) and reads the pages of that frame only: of an uncompressed
  page the rows the box covers, of a page compressed in strips the strips that hold them, of any other page the
  page. `z` and `c` may be indices or slices. A read without `t`, or with a range of it, raises.
- **`access`** is `plane` where the file is read by range (a stored zip member, a plain URL) and `file` where
  it had to be fetched whole (a deflated zip member, a server without Range). All nine movies of the tested
  deposit are deflated members: `file`.
- **Values** are the file's, in its dtype, unless `dtype` is set. **Voxel size** is from OME `PhysicalSize*`, else
  ImageJ's `unit` with `X/YResolution` (and `spacing`), else `None`; time has no entry. The tested files state
  none.

## Label: a point file per frame

```
division_position10.npy    int64 (24, 3)     [[988 670 10] [992 704 10] [913 635 10] ...]
division_position0.npy     float64 (0,)      a frame without points (set_1..set_7)
```

Opens as `tyx`, `uint16`, on the grid of the movie (its frames, rows and columns, and its voxel size, from the
header; the movie is opened as the raw opens it, with the same `axes`, and must have t, y and x and no z; a
channel axis is ignored). `access` is `plane`: a frame is a file. At open nothing but the zip's directory and
the movie's header is read (a deflated movie is fetched whole for it, the fetch its raw makes anyway); **the
file of a frame is fetched when that frame is first read**, one small request, and its points are kept.

- **The frame of a file is the number its name ends in** (`division_position<N>.npy`, N the 0-based frame), never
  its place among the names: a glob's matches sort `0, 1, 10, 11, ..., 2`. The deposit's `convertomask3.m` takes
  the same number. Every name must end in a number, no two files may have the same one, and a number beyond the
  movie's last frame raises with the numbers and the frame count. The file's **third column must repeat N** in
  every row, or the read of that frame raises: name and column have to agree. In the tested deposit they do in
  all 811 files, and the pixels agree with them (below).
- **A row is `[row, column, frame]`**, 0-based pixel indices: a point marks pixel `(row, column)` of frame N
  with its **1-based row number in that file**. The files carry no ids, so the numbers start again on every
  frame and say nothing about which points of two frames belong together, nor which two points are the
  daughters of one division (the tested files mark each division with two points). Every other pixel is 0.
- **An empty array is a frame without points** (any shape of size 0; the tested files hold `float64` arrays of
  shape `(0,)`). Any other array that is not whole numbers of shape `(rows, 3)` raises with its dtype and shape.
  Files are read with `allow_pickle=False`.
- **Two points on one pixel**: the first row stays. It does not happen in the tested files.
- **Points, not masks.** The files give positions and no extent. `convertomask3.m` draws a disc of radius 7
  around each for the deposit's own training masks; that is not what the annotators marked and is not done here.

### Which column is the row (settled on the pixels)

The record leaves it open and the deposit's script is ambiguous on its face: `convertomask3.m` reads column 1
as `x` and column 2 as `y`, sets `BW(y, x)`, and then stores `BW'` ("Requested transpose"), which puts
**column 1 on the rows** and column 2 on the columns. The pixels say the same. A dividing cell in these movies
is a large round cell with a dark interior and a bright actin rim, and the points come in pairs, one in each
daughter cell: every one of the 10,364 points has another point of its frame within 60 pixels (median 33). Mean
of the 15 x 15 neighbourhood of every point inside its frame, on its own frame, against as many random places:

| set | points inside | column 1 = row | column 1 = column | random |
|---|---|---|---|---|
| set_1 | 1,157 | 15.8 | 34.7 | 33.8 |
| set_2 | 448 | 31.0 | 65.4 | 60.9 |
| set_3 | 1,409 | 25.4 | 92.9 | 89.8 |
| set_4 | 1,237 | 0.65 | 1.34 | 1.30 |
| set_5 | 2,505 | 11.8 | 45.4 | 45.0 |
| set_6 | 1,864 | 10.4 | 37.8 | 35.6 |
| set_7 | 881 | 7.7 | 33.6 | 32.6 |
| set_8 | 552 | 9.4 | 36.7 | 38.9 |
| set_test | 208 | 3.6 | 8.5 | 8.5 |

With column 1 as the row the points sit in the dark interiors (a half to a quarter of the movie's level, in all
nine sets); swapped, they are where random places are. Seen on set_test frame 10 and set_1 frame 20 as well:
the marks lie inside pairs of adjacent round cells one way and on nothing the other. And in set_3 and set_4 no
column 1 value falls in the first eighth of its range, where the first rows of those movies hold no tissue (a
mean of 0.0 in set_4, half that of the other rows in set_3), while column 2 fills its whole range.

**The frame** was measured the same way. The standard deviation of that neighbourhood (low inside a rounded
cell) on page N + d for the points of file N:

| set | d = −2 | −1 | 0 | +1 | +2 |
|---|---|---|---|---|---|
| set_1 | 31.2 | 27.1 | 15.4 | 26.3 | 30.4 |
| set_2 | 26.9 | 21.4 | 21.4 | 21.9 | 23.1 |
| set_3 | 46.2 | 31.6 | 15.2 | 18.2 | 24.5 |
| set_8 | 23.5 | 11.7 | 8.6 | 9.2 | 12.5 |
| set_test | 5.7 | 3.9 | 3.1 | 3.5 | 4.7 |

d = 0 is the lowest in eight of the nine sets, also in set_8, whose files start at 1: file N is page N, 0-based.
set_2 (448 points) does not tell N from N − 1 (21.42 against 21.39); its files are numbered 0..99 on 100 pages
with an empty file 0, as in the other sets, and are read the same way.

**Not settled: 0- or 1-based.** The values are taken as numpy indices (0-based), as they were saved. The script
treats them as MATLAB's (1-based, with a commented-out `+ 1` "if coordinates are 0-based"); values of 0 and of
the frame's size both occur (they are points outside the frame either way), so the files do not say. It is one
pixel on cells 30 pixels across.

## Params, and how each is chosen

None needs `harness describe`: each is asked for by an error of `harness smoke` or of a read, which names the
choices.

- **`axes`** (raw and label): only for a file whose axes are unnamed or wrong. Open raises on a plain multi-page
  TIFF with its tifffile axes and shape; `tyx` where the record or the deposit shows that the pages are frames
  (set_1..set_8: the record is 2D+t, each folder has one point file per page, and the points of file N lie on
  dividing cells of page N). One letter of `tczyx` per axis longer than 1 (and y, x). A label gets its raw's.
- **`channel`** (raw): one channel of a channelled file, 0-based; out of range raises with the range.
- **`dtype`** (raw): `uint8`, `uint16` or `uint32` for a file that holds whole, non-negative numbers in another
  type (a label movie saved as float32). Every value of the rows a read takes is compared with its converted
  value; one that would change raises with the range and the smallest type that holds it. Nothing is rounded.
- **`missing`** (label): `error` (default) or `empty`. A frame without a file refuses the label at open, with
  the frames that have none and the numbers the files have. `empty` presents such frames without points, where
  the deposit shows that this is what a missing file means. Set for set_8: its files are numbered 1..55 on 56
  frames; in set_1..set_7 the file of frame 0 exists and is empty (no division is marked on a first frame), and
  set_8's other empty frames (25, 36) have empty files. Refused where no frame lacks a file.
- **`outside`** (label): `error` (default) or `drop`. A point outside its frame refuses the read of that frame,
  with the count, the first ten such rows and the ranges; `drop` leaves such points unmarked (never moved to the
  edge), the others keeping their row numbers. Set for set_1..set_8, where 103 of the 10,364 points lie up to 20
  pixels past a border (13, 4, 3, 9, 39, 20, 9, 6; set_test has none): cells cut by the edge, which
  `convertomask3.m` leaves out too. Because the files are read a frame at a time, this error comes from the
  read of a frame that has such a point (a crop's label read), not from open or from smoke's one patch.

A param of the other role (`channel` or `dtype` with point files, `missing` or `outside` with one TIFF) raises.

## Known limits

- Only the first series of the TIFF. A whole frame of a page that is tiled or JPEG-compressed is decoded for
  any box in it.
- A deflated zip member is fetched whole (up to 195 MB inflated in the tested deposit, 367 MB of the zip for all
  nine movies).
- Point files are found by the `.npy` ending of their url, so a host whose links carry no names is not read.
- The files' numbers are 0-based frames. A deposit that numbers its files from 1 for the first frame is refused
  (a number beyond the last frame, or a frame 0 without a file) and needs another reader, not `missing`.
- A frame's file is checked when the frame is read: a malformed file, a third column that disagrees with the
  name or a point outside the frame (without `outside: drop`) is an error of that read. Test 3 below read every
  file of the tested deposit.
- At most 65,535 points in a frame (the ids are `uint16`).
- The top-level `test_siractinE2_14-03-23_1_post_z9-celldivisionlevel.tiff` is byte for byte set_8's movie
  (same size and CRC in the zip's directory) and has no point files of its own; it is not bound.

## Tested on

`zenodo-21644564-dare2d-cell-division-neuroepithelium`: the nine sets, each movie with its point files.

1. `harness smoke` on the example binding (from zenodo.org): ok, nine raws and nine labels, each label of its
   raw's shape ([33, 768, 768], [100, 768, 768], [84, 1024, 1024], [100, 768, 768], [186, 1024, 1024] twice,
   [56, 1024, 1024] twice, [11, 1024, 1024]), no errors, 367,897,450 bytes fetched: the nine deflated movies, the
   zip's directory and one point file. Its only warnings are the labels' dtype: the record gives the point
   files' (`int64`), the painted ids are `uint16`.
2. `harness crop --n 4`, `harness verify` and `harness preview` in the same job: 4 of 4 crops made (frames 141,
   108, 157 and 150 of set_6, two placed on an annotation), 6,124 bytes more (four point files), no errors. Each
   written label PNG equals the points of its frame's file inside the box (2, 1, 1 and 0 points) and each raw
   PNG the movie's page. Verify's one error on each crop is "crop.json has no licence": the record block of the
   issue carries none.
3. Every frame of all nine sets, from a local copy of `data.zip` behind the harness's range server, through the
   loader with the binding's params: each raw is `tyx` of its movie's shape, `file` access, and equals
   `tifffile.imread` of the member on four frames, whole and as patches; each label equals, on every one of its
   frames (812, of which 811 have a file), the points painted from the member read with `zipfile` and
   `numpy.load`: 10,364 rows, 103 of them outside their frame and unmarked. Without `outside: drop` each of
   set_1..set_8 raises on a frame with such a point; without `missing: empty` set_8 raises at open (`frame 0
   (the 55 files are numbered 1..55)`); without `axes` set_1 raises with `QYX`. set_test (ImageJ `TYX`, 11
   frames, 11 files) and set_1 (plain 33 pages, 33 files) are both among them.
4. The measurements above (column order, frame) on all nine sets.

Checked on files written by tifffile and numpy, through the loader with the harness's range server: ImageJ
`TYX`, `TZCYX` (zlib strips) and OME `TCYX` stacks, a stored member read by range (one frame of a 20 MiB movie
for under 4 MiB), a plain multi-page file with and without `axes`, `channel`, `dtype` with whole and broken
values; point files given by glob and one by one, in either order with the movie, frames taken by number where
the names sort otherwise, empty files of both shapes, two points on one pixel, one request per frame read and
none at open; and every error named above (a frame without a file, a number past the last frame, two files of
one number, a name without a number, a third column of another frame, points outside, arrays of other shapes
and types, a file that is not `.npy`, a movie without t or with z, params of the other role).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
