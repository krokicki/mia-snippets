# track-csv-xy-time-points-tiff-movie-i1049

A **label only**: the particles that a single-particle track table places on **one frame** of the TIFF movie it
was made on, as `yx` instance points whose ids are the `TrackID`s. Written for issue 1049 (figshare 33860761, GEM
nanoparticle movies of U2OS cells with their tracks), whose movies `tiff-zip-member-timepoint` reads a frame of
but whose tables no snippet read:

```
<cell>_gem.tif                       130   ImageJ hyperstack, tifffile TYX (400, 512, 512) uint8, 105.6 MB
<cell>_gem_Position_Filtered.csv     127   x,y,TrackID,frame; one particle at one time per line, 0.1 to 6.3 MB
```

```
x,y,TrackID,frame
2.1452,1.2164,1000000081,0.3040001392364502
12.343600000000002,1.9728000000000003,1000000135,0.3040001392364502
```

Neither `x`, `y` nor `frame` is an index, and neither the files, the dataset's `README.md` nor the record says
what they are. This README says how each was settled on the pixels.

## Urls

Two: **the table and the movie**, in either order. They are told apart by their first bytes (a TIFF starts
`II*\0`, `MM\0*` or the BigTIFF forms; the other file is the table), not by their names: figshare's links
(`https://ndownloader.figshare.com/files/68735191`) carry none. Bind the movie that the paired raw entry reads.
Anything else (one url, two tables, two movies) raises with what was given. No globs. A file that ranges will not
do for (`NeedsFetch`) is staged whole.

## The movie

Only its header is read, never a pixel: tifffile's first series, without its axes of length 1, must be `TYX` (one
page per frame) or one `YX` page; another layout raises with the file's series. From it come the number of frames,
the frame's rows and columns (the label's shape), the voxel size (OME `PhysicalSizeY/X`, else ImageJ's `unit`
with `X/YResolution`, else `None`: the rule of `tiff-zip-member-timepoint`, so the label reports what its raw
reports) and ImageJ's `finterval`, when the file has one.

The tested movies were converted from CZI by ImageJ 1.54p: big-endian, uncompressed, 400 pages of 512 x 512
`uint8` with a palette (an inverted grey ramp: the particles are bright in the stored values, which the raw
snippet returns, and dark as ImageJ shows them), unit `micron` at 6.825938 pixels per unit (146.5 nm), `finterval`
0.00587. The header is 0.65 MB (a 594 kB `Info` text), which is what the label costs of the movie.

## The table

UTF-8 text, comma-separated, a header line, then one particle at one time per line (the tested files have CRLF
and no BOM; a BOM, LF and blank lines are accepted). Read by name are `x`, `y`, `TrackID` and `frame`; the header
must name each once, and any other column is not read. Every row is checked at open, and the open raises, naming
the line, on a line with another number of cells, an `x`, `y` or `frame` that is not a finite number, or a
`TrackID` that is not a whole number from 1 to 4294967295. A table over 64 MiB is refused.

### `x`, `y`: lengths in a unit the files do not state (`pixel_size`)

`pixel_size` is the size of one movie pixel in the table's unit. A position is a length from the frame's top
left corner, so pixel `i` covers `i * pixel_size` to `(i + 1) * pixel_size` and a row marks

    column floor(x / pixel_size), row floor(y / pixel_size)

For the tested dataset **`pixel_size` is 0.0586**: 0.4 of the 0.1465 that the movies' header gives as micron per
pixel. What was measured, on the sample pair (cell 08, `files/68739061` with `files/68735191`, 31,361 rows):

- **The header's unit is not the table's.** Read as micron (6.825938 pixels per unit) the positions fill only
  columns and rows 4..195 of 512, and the raw at the marks is 87.9 against a movie mean of 85.8: nothing. Scanning
  the scale, the local contrast at the marks (3 x 3 mean less 15 x 15 mean) stays within ±0.2 from 3.4 to 16
  pixels per unit, with x and y swapped and with y flipped, and rises to 14.3 at 17 (x along the columns, y down
  the rows, unflipped). The raw at the marks is then 112.3.
- **Scale and origin.** The centre of the bright spot under each of 6,000 rows (an iterated Gaussian-weighted
  centroid), regressed on the table's value, on three movies with their tables:

  | movie, table | columns | rows |
  |---|---|---|
  | cell 08, 6uMRK + NaAr 30 min (`68739061`, `68735191`) | −0.484 + 17.0636 x | −0.481 + 17.0636 y |
  | cell 25, 6uMRK + NaAr 77 min (`68738941`, `68735158`) | −0.489 + 17.0642 x | −0.435 + 17.0610 y |
  | cell 25, 6uMRK 70 min (`68738560`, `68735203`) | −0.488 + 17.0641 x | −0.494 + 17.0637 y |

  1 / 0.0586 is 17.0648, and the −0.5 is a pixel's centre lying at its index + 0.5: the centre of a spot is at
  index `x / 0.0586 − 0.5`, the mean residual from that being under 0.01 pixel on all three. Hence `floor`.
- **In all 127 tables** every `x` and `y` is a multiple of 0.0004 and lies between 0.586 and 28.714, which are
  10 and 490 times 0.0586 to the last digit: the bounds of a filter 10 pixels inside the top and left edges and 22
  inside the bottom and right. With 0.0586 no row of any table lies outside its 512 x 512 frame.

What the 0.4 stands for the files do not say. If the table is in micron, a movie pixel is 58.6 nm and the header's
146.5 nm is 2.5 times too large; if the header is right, the table's unit is 2.5 micron. The label reports the
header's voxel size, as the raw does, and a person who knows the microscope should settle which is true.

`pixel_size` has no default, because a wrong one is not always refused: with the header's 0.1465 every row lies
inside the frame, on nothing. Without it the open raises with the spans of `x` and `y`, the frame's size, the
header's pixel size, and the columns and rows the positions would span as the header's unit and as 0.4 of it.
With a value that puts a row outside the frame it raises with the columns and rows spanned; positions are never
shifted or clipped.

### `frame`: a time (`first_frame`)

The column holds times (0.304 to 2.648 in the sample; they start anywhere from 0.186 to 0.457 in the other
tables), rounded to a millisecond: 5, 6 or 7 ms from one to the next where the movie's `finterval` is 5.87 ms.
The table's distinct times, in order, are frames. The step between two of them is a whole number of frame
intervals: the interval is the mean of the steps of one frame (those up to 1.5 times the smallest step), and a
step of `k` intervals skips the `k − 1` frames between, on which no particle has a row. A step further than 0.3
from a whole number of intervals raises, and so does an interval more than 5% from the header's `finterval` (times
in another unit, or a table of another movie); a movie without `finterval` is not checked against it.

- **The times span as many frames as the movie has** (126 of the 127 tables): the first is frame 0.
  124 tables have 400 distinct times; `files/68735233` has 399 and `files/68735242` has 390, with steps of up to
  five intervals, and both span 400. On the movie of the second (`files/68738647`) the raw at the marks, less the
  movie's mean, is 24.2 with the frames so assigned and 16.1 with the rank of the time taken as the frame; for
  the rows after its last gap, 22.7 against 4.8.
- **They span fewer** (`files/68735359`: 389 times spanning 397 of 400 frames): the files do not say which frame
  the first time is, and the open raises with the range (`0..3`) until `first_frame` says it. Measured on its
  movie (`files/68738746`), the raw at the marks less the movie's mean is 24.2 with `first_frame` 0 and 10.7, 9.5
  and 8.2 with 1, 2 and 3: the first time is frame 0 there too, and the last three frames have no rows.
- **They span more**: the table is not of this movie, and the open raises.

The frame is right to the frame: on the sample the raw at the marks is 112.3 on the frame assigned and 98.0 one
frame later (a particle moves on). Dividing the time since the first by `finterval` is not used: the rounding
drifts by half a frame over 400, and on one of the three movies above it puts 9 of the 400 frames one off.

A `TrackID` with two rows at one time raises (none in the 127 tables).

## The label

- **Axes** `yx`, the frame's shape (512 x 512), `uint32`, access `plane`: the table is read whole at open (1.7 MB
  for the sample), the marks of frame `t` are kept, and a read paints them and costs no bytes.
- **A row marks one pixel with its `TrackID` as it is** (1000000081..1000862015 in the sample; nothing is
  renumbered, and the same id marks the same particle on every frame of its track). Every other pixel is 0.
- **Points, not masks.** The table gives a position and no extent; a spot is about 4 pixels across at half
  height. Background means "no row of the filtered table here at this frame", not "no particle".
- **Two particles on one pixel**: the lower `TrackID` stays. It does not happen in the 127 tables (3,471,813
  rows).
- **A frame without a row is refused**: it would be an empty label. The error lists the frames that have rows as
  runs, e.g. for `files/68735242` at `t: 175`:
  `are on the frames 0..174, 177..196, 198, 200..278, 283, 285, 287..399 of 0..399`.

## Params, and how each is chosen

None needs `harness describe`: every choice is listed by an error of `harness smoke`.

- **`t`** (int): the 0-based frame, that of the raw the label pairs with. Required for a movie of more than one
  frame; without it the open raises with the range (`0..399`) and the frames that have rows. Frames 5.9 ms apart
  are nearly the same image, so spread the frames of one movie over it.
- **`pixel_size`** (number, always required): one movie pixel in the table's unit. 0.0586 for figshare 33860761
  (measured above on five movies; all 130 are 105.6 MB, the size of 400 frames of 512 x 512, and the bounds of
  all 127 tables agree with it). For another dataset it is measured on the pixels: the marks must lie on the particles.
- **`first_frame`** (int): the frame of the table's first time, only where the open asks for it (a table whose
  times span fewer frames than the movie) and then one of the range it names, measured on the pixels as above.
  Where the times span every frame it is left out (or 0).

## Known limits

- One frame per bound array; a movie is listed once per frame, and each label entry reads the table and the
  movie's header again (from the job's cache after the first).
- `frame` is read as times only. A table whose column holds frame numbers is not this format; whole numbers a
  step of 1 apart would be taken as times and, with a `finterval` in the header, refused.
- The frame interval is taken from the table's smallest steps. A table so sparse that no two of its times are one
  frame apart shows a multiple of the interval; with a `finterval` in the header that is refused, without one it
  is not noticed.
- Only the first series of the TIFF; no z or channel axis.
- 3 of the 130 movies have no table (cells `16_…_6uMRK_500uMNaAr_49min`, `20_…_500uMNaAr_81min`,
  `26_…_6uMRK_72min`).

## Tested on

`figshare-33860761-u2os-gem-nanoparticle-tracks`. The example binds the sample movie at four frames (`t` 0, 133,
266, 399; the raw by `tiff-zip-member-timepoint`), each with the particles of its table (40, 76, 88 and 30).

- `harness smoke`: ok, four raws and four labels of shape [512, 512], no errors, 3,461,717 bytes fetched. Its only
  warnings are the labels' dtype: the record gives the table's (`float64`), the painted ids are `uint32`.
- `harness crop --n 4`, `harness verify` and `harness preview`: 4 of 4 crops made, 6,607,445 bytes. In the
  written crops the raw PNG's 3 x 3 mean at the label's pixels is 42,400 to 43,900 against crop means of 31,100
  to 31,600, and 31,100 to 33,000 at the same pixels shifted 8 either way. Verify's one error on each crop is
  "crop.json has no licence": the record block of the issue carries none.
- Against the files read another way: the labels at `t` 0, 1, 133, 266 and 399 equal the marks computed from the
  table with `csv` and numpy (frames from steps of `round(dt / 0.005875)`, pixels as above), whole and as
  patches, single rows and columns, stepped and reversed slices and empty ones; urls in either order.
- All 127 tables of the dataset, each against a 400 x 512 x 512 header: 126 open at `t` 200 and equal the marks
  computed as above; `files/68735359` raises for `first_frame`, and with it opens and equals them.
- The measurements above, on five movies with their tables (three for the unit, two for the frames).

Checked on files written by tifffile and by hand, through the loader with a local `io`: marks at whole and
fractional positions and at the frame's corners, two particles on one pixel, the largest id, columns in another
order with an extra quoted column, a BOM and LF, files staged whole, times that skip frames (spanning the movie,
and not, with each `first_frame`), a one-page movie with and without `t`, a movie without `finterval`, voxel sizes
from ImageJ tags, from OME and absent; and every error named above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
