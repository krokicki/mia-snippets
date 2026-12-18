# trackmate-spots-csv-tiff-movie-frame-i1035

Reads **one frame of a single-channel TIFF movie**, and, as its label form, the **spots of a TrackMate spots
table marked on that frame**. Written for issue 1035 (Zenodo 10539720, the CellTracksColab T cell dataset), whose
movies `tiff-movie-frame-track-table-i739` reads a frame of but whose spots tables no snippet read: that snippet
wants a table of one row per track, and these have one row per detected cell per frame.

```
Tracks.zip (370.8 MB, members deflated)
  Tracks/{ICAM,VCAM}/R{1,2,3}/<stem>.tiff         10 movies, 57.8 MB each (36 MB deflated)
  Tracks/{ICAM,VCAM}/R{1,2,3}/<stem>-spots.csv    10 tables, 1.1 to 2.2 MB: one row per cell per frame
  Tracks/{ICAM,VCAM}/R{1,2,3}/<stem>-tracks.csv   10 tables: one row per track, no position per frame (refused)
```

A movie is an ImageJ hyperstack, tifffile axes `TYX` (21, 1024, 1344) `uint16`, big-endian, 21 uncompressed
pages. A spots table is what TrackMate exports: cells detected by StarDist, linked into tracks.

## Urls decide the form

- **One movie** (a name ending `.tif` or `.tiff`; a zip member `<zip url>::<member>` or a plain URL): the raw.
- **One spots table (`.csv`) and its movie**, in any order: a label on the grid of the movie's frame. Bind the
  movie that the paired raw entry reads, with the same `t`.

Anything else (two movies, two tables, another kind of file) raises with what was given. No globs.

**The table is the one named after the movie**: its file name starts with the movie's name less `.tif`/`.tiff`
(and `.ome`), followed by something that is not a letter or digit, so `Exp 1 20180126 ICAM 1-spots.csv` for
`Exp 1 20180126 ICAM 1.tiff`. Any other table is refused before a byte is read, and the error names the table
to bind. Folders do not count, and here they mislead (see "What was settled on the files"): two of the ten
movies lie in the other condition's folder, beside the table of another movie. Every movie has the same frame
size and the same 21 frames, so a wrong table would open and mark cells that are not there. The names in
`R2` have two spaces (`Exp 2 20180228 ICAM  1`), in the movie and the table alike.

## The movie

- **One frame per entry.** An `Array` has no time axis, so `t` fixes the frame and the array is `yx`. The first
  series of the file must be tifffile `TYX` with one single-sample page per frame, or one `YX` page (size-1 axes
  dropped). A z-stack (`ZYX`), a channelled or an RGB file raises an error that lists the file's series.
- **Values** as stored, in the native byte order (`uint16` here). Any integer or float page type is read.
- **Access.** A stored member or a plain file on a server that honours Range is opened by range (`plane`). A
  deflated member raises `NeedsFetch` and is staged whole with `io.fetch` (`file`): the tested movies, 36 MB over
  the network each, once per job. Either way a read takes **only the rows it is asked for** when the frame is
  uncompressed strips in one run (the tested files: 2,752,512 bytes a frame); a compressed or tiled page is
  decoded whole.
- **Voxel size.** OME `PhysicalSizeY/X` with their unit, else ImageJ's `unit` with `Y/XResolution`, else `None`.
  The tested movies say `unit` µm and `XResolution` 1550387/1000000 pixels per unit (their `ResolutionUnit` tag
  is NONE, which ImageJ's own unit replaces): y 645.0002, x 645.0002 nm, the record's 645. The frame interval
  (1 min) is not read.

## The table

Text, comma-separated; UTF-8, or a single-byte charset where the micro sign of `(µm)` is not UTF-8 (a BOM, CRLF
and blank lines are accepted; a line with another number of cells raises, naming the line).

**Header lines.** The first line holds the column ids. TrackMate writes three more before the spots: long names,
short names and units (`,,,(quality),(µm),(µm),(µm),(sec),,(µm),…`). The record's note says three in all; the
files have four. They are not counted but recognised: the lines between the column ids and the first line whose
`FRAME` is a whole number are header lines (at most three), and the one that gives `POSITION_X` a unit in
brackets is the units line. A table with the column ids alone is read too, but then needs `pixel_size`.

The columns read, by name:

| column | read as |
|---|---|
| `FRAME` | the 0-based frame of the movie the spot is on |
| `POSITION_X`, `POSITION_Y` | the spot's position, a length in the unit of the units line: column `floor(x / pixel size + 0.5)`, row `floor(y / pixel size + 0.5)` |
| `TRACK_ID` | the track the spot belongs to, from 0; the label's value is `TRACK_ID + 1` |
| `RADIUS` | with `mark: disc` only: the radius of the spot's disc, in the same unit |

`POSITION_T` is not read: its unit says `(sec)` and its values equal `FRAME` on all 38,852 rows, while the
movies say 1 min a frame. A table without one of the first four columns raises with its columns; for TrackMate's
per-track table (`-tracks.csv`: `TRACK_START`, `TRACK_STOP`, mean positions) the error says to bind the spots
table.

**Pixel size.** The units line gives the positions' unit. A length unit (µm, um, micron, nm, mm) is divided by
the movie's own pixel size in that unit, y and x each by its own; `pixel` means the positions are pixels
already. No units line, another unit, or a movie that states no pixel size raises, asking for `pixel_size` and
giving what the table and the movie say.

Every row is checked at open, whatever its frame, and the open raises when:

- a `FRAME` is not a whole number in `0..frames - 1` (a table of another movie): the error counts the rows and
  shows the first;
- a position rounds to a pixel outside the frame: the error gives the rows and columns the table spans beside
  the frame's. Positions are never shifted or clipped;
- a `TRACK_ID` is neither a whole number from 0 nor empty, or a position is not a finite number;
- a `TRACK_ID` is empty (a spot in no track) and `untracked` is not set: the error counts those rows and gives
  their frames.

### What was settled on the files

All ten spots tables and four movies of experiment 1 were read (the three in the bindings below and
`VCAM/R1/Exp 1 20180126 VCAM 1.tiff`).

**The tables.** 38,852 rows in the ten tables (2668 to 5178 each, 122 to 253 spots a frame, 153 to 305 tracks a
movie). Each has four header lines, UTF-8, LF, 31 cells on every line. `FRAME` is a whole number 0..20 on every
row and all 21 frames of each table have spots. No `TRACK_ID` is empty; no track has two spots on one frame
(the `-tracks.csv` tables count no split or merge, and 8 to 24 gaps a movie: a track with a gap has no spot,
and so no mark, on that frame). No two spots of a frame round to one pixel. `RADIUS` is 2.7 to 8.8 µm, median
6.3 (9.8 pixels), and equals `sqrt(AREA / π)` on every row: the radius of the circle of the cell outline's area.

**Frames are 0-based and positions are µm from the top left, x along the columns.** On
`ICAM/R1/Exp 1 20180126 ICAM 1`, the standard deviation of the 13 x 13 pixels around each spot's pixel on its
frame, averaged over the 3306 spots that far from the edge:

| read as | mean local s.d. |
|---|---|
| as the snippet reads it | 192.9 |
| the spots of frame t on frame t + 1 / t − 1 | 164.7 / 155.5 |
| rows flipped / columns flipped / x and y exchanged | 40.1 / 36.4 / 33.7 |
| positions taken as pixels (no division by 0.645) | 32.7 |
| random places | 34.0 |

The background is flat (s.d. about 33) and a cell is not, so every other reading is at chance, and a frame off
by one is lower: the cells move between frames. All positions lie inside the
frame: columns 2..1341 of 0..1343 and rows 3..1021 of 0..1023 over the ten tables.

**Half a pixel is not settled by the pixels.** The rule is TrackMate's: a whole coordinate is a pixel's centre,
so the pixel is `floor(position / pixel size + 0.5)`. On the same movie the centroid of `|value − median|`
within 12 pixels of each spot, less the spot's position, averages +0.07 rows and +0.67 columns (3130 spots,
s.e.m. 0.015). A rule half a pixel away would shift both by 0.5; the rows agree with the rule used, the columns
show an offset that phase contrast's one-sided halo also makes, so this does not decide it. A mark is at most one
pixel from the other reading, on cells about 20 pixels across (median `RADIUS` 9.8 pixels).

**A movie belongs to the table of its own name, not to the one in its folder.** `Tracks/ICAM/R1` holds
`Exp 1 20180126 VCAM 2.tiff` beside `Exp 1 20180126 ICAM 2-spots.csv`, and `Tracks/VCAM/R1` holds
`Exp 1 20180126 ICAM 2.tiff` beside `Exp 1 20180126 VCAM 2-spots.csv`. The same local s.d., each movie against
each table of experiment 1 (random places: 33 to 34):

| movie \ spots table | ICAM 1 | ICAM 2 | VCAM 1 | VCAM 2 |
|---|---|---|---|---|
| `ICAM/R1/… ICAM 1.tiff` | **192.9** | 32.6 | 32.3 | 35.6 |
| `ICAM/R1/… VCAM 2.tiff` | 34.5 | 32.0 | 31.1 | **162.4** |
| `VCAM/R1/… ICAM 2.tiff` | 32.7 | **184.5** | 34.6 | 32.9 |
| `VCAM/R1/… VCAM 1.tiff` | 33.1 | 34.5 | **139.7** | 32.3 |

So the two movies were put in the wrong folders and their names are right: `VCAM 2.tiff` goes with
`VCAM/R1/Exp 1 20180126 VCAM 2-spots.csv`, `ICAM 2.tiff` with `ICAM/R1/Exp 1 20180126 ICAM 2-spots.csv`. (The
movies' SlideBook timestamps agree: 13:12 for the two ICAM movies, 13:31 for the two VCAM ones.) Hence the name
rule above. The six movies of experiments 2 and 3 were not downloaded; their tables lie beside movies of the
same name.

## The label

- **Axes** `yx`, the shape of the movie's frame; access `plane` (a read costs no bytes: the table is read at
  open, and the region asked for is painted from the frame's rows). Voxel size as the movie's.
- **Values**: `TRACK_ID + 1` (`TRACK_ID` starts at 0, which is the background's value), `uint16`, or `uint32`
  when a `TRACK_ID` of the table reaches 65,535. An instance label whose ids are tracks: the same cell has the
  same id on every frame of the movie. Where a track has two spots on one frame (after a split; none here) both
  carry the id.
- **`mark: point`** (the default): a spot marks the one pixel its position rounds to. The table gives a position
  and no outline, so this is a points label: background means "not a spot's centre", not "no cell". Of two spots
  on one pixel the lower id stays.
- **`mark: disc`**: a spot marks every pixel whose centre is within `RADIUS` of its position, and always its own
  pixel; discs are cut at the frame's edges. A pixel in reach of several spots takes the one whose position is
  nearest, the lower id of two as near, whatever region is read. On the tested movie the discs of frames 0, 7 and 20 cover 3.7 to
  3.9 % of the frame, median 327 to 332 pixels each. A disc has the cell's area but not its shape (the cells
  are elongated: `ELLIPSE_ASPECTRATIO` is given, and not used).
- **A frame without a tracked spot is refused**: it would be an empty label. The error lists the frames that
  have spots, as runs.

## Params, and how each is chosen

None needs `harness describe`: every choice is listed by an error of `harness smoke`.

- **`t`** (int): the 0-based frame. Required for a movie of more than one frame; without it the open raises and
  names the range (`0..20`). A label takes the `t` of its raw. Cells move little in a minute, so spread the
  frames of one movie over the recording, and give the reason in the binding.
- **`mark`** (`point` | `disc`): leave it out for a points label. Choose `disc` where the binding wants the
  cells' extent approximated; the label is then no longer a points table, which the `label_key` should say.
- **`pixel_size`** (float): leave it out when the table has a units line and the movie a calibration (the tested
  files). Otherwise the open error says what is missing and what each file states; give the length of one pixel
  in the unit of the positions (1 when they are pixels). A wrong size shows as spots outside the frame (an error
  that gives the rows and columns the table then spans) or as marks off the cells.
- **`untracked`** (`skip`): only when the open error says the table has spots with an empty `TRACK_ID`; they are
  then left out, and the label marks tracked cells only.

## Known limits

- One frame per bound array; a movie is listed once per frame. A deflated member is downloaded once per job, but
  each entry opens it again, and the harness re-checks the staged file's CRC on each open.
- The label form opens the movie for its header (frames, frame size, pixel size); for a deflated member that
  stages the movie, which its raw entry needs anyway.
- A table named otherwise than after its movie is not read, whatever it holds.
- Only x and y: `POSITION_Z` (0 on every row here) is not read, and only the first series of the TIFF, with no
  z, channel or sample axis.
- Discs, not outlines: the table has an ellipse fit and an area per spot, no contour.
- A table is read whole at each open; one over 64 MiB is refused.

## Tested on

`zenodo-10539720-celltrackscolab-tcell-migration`. The example binds `Tracks/ICAM/R1/Exp 1 20180126 ICAM 1` at
three frames (`t` 0, 10, 20), each with the spots of its table as points.

- `harness smoke`: ok, three raws and three labels of shape [1024, 1344], no errors, 37,405,952 bytes fetched
  from an empty cache (the deflated movie once and the table). Its only warnings are the labels' dtype: the
  record gives the tables' dtype as `unknown`, the painted ids are `uint16`.
- `harness crop --n 4`, `harness verify` and `harness preview`: 4 of 4 crops made, none rejected, 4 of 4
  verified. The crops' label PNGs hold 6, 8, 12 and 6 marked pixels; set against the raw PNGs, the 8 of one crop
  are on its 8 cells, one each (a one-pixel mark is faint in the overlay, and some ids' colours hardly show).
  Verify ran with a placeholder licence added to a
  copy of the record (the record block in the issue carries none, and without one its only error is "crop.json
  has no licence").
- Against the files read another way: frames 0, 7 and 20 through the snippet equal tifffile's pages, whole and
  as a 256 x 256 patch; the labels at those frames equal the marks computed from the table with `csv` (154, 157
  and 163 spots), and each point lies inside its own disc with `mark: disc`.
- The two movies in the wrong folders, through `harness smoke` and `harness describe --binding`:
  `ICAM/R1/… VCAM 2.tiff` with `VCAM/R1/… VCAM 2-spots.csv` (`t` 5, points: 159 ids, each one pixel) and
  `VCAM/R1/… ICAM 2.tiff` with `ICAM/R1/… ICAM 2-spots.csv` (`t` 15, discs: 131 ids, one component each, 4.0 %
  of the frame), and `VCAM/R1/… VCAM 1` (`t` 20, discs: 192 ids, 5.3 %). Binding `… VCAM 2.tiff` with the table
  in its own folder is refused with the name of the right one; `… ICAM 1-tracks.csv` is refused as a per-track
  table.
- The measurements above.

Checked on files written by tifffile, through the loader with a local `io`: every frame of a big-endian ImageJ
hyperstack, an OME-TIFF, a zlib-compressed and a float32 movie, staged and by range, against the source data
(whole frames, patches, single rows, columns and pixels, stepped and reversed slices, an empty slice); two rows
of an uncompressed frame cost exactly those rows' bytes; a single-page file with and without `t`; voxel sizes
from OME and from ImageJ tags; point labels against hand-placed marks (rounding at .5, urls in either order, one
to four header lines, a BOM, CRLF, Latin-1, units µm, um, micron, nm and pixel, `pixel_size`, a movie without a
calibration, `untracked`, two spots on one pixel, a track twice on a frame, `uint32` ids); disc labels against
a brute-force painting of the whole frame, for whole frames and regions (overlapping discs, discs at the edges,
a radius below half a pixel); and every error named above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
