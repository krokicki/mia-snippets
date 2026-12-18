# tiff-movie-frame-track-table-i739

Reads **one frame of a single-channel TIFF movie**, and, as its label form, the **tracks of a TrackMate track
table marked on that frame**. Written for issue 739 (Zenodo 18962705, the test data of ExoFILT), whose movies
`tiff-zip-member-timepoint` reads a frame of but whose track tables no snippet read:

```
RD1.zip (1.7 GB, members deflated)      RD1/OGY1200_{0..3}_MMStack_Pos0.ome.tif   4 x 886 MB, 417 MB deflated
RD2.zip (1.7 GB, members deflated)      RD2/OGY1200_{4..7}_MMStack_Pos0.ome.tif
Annotations_FD1.csv (520 kB)            1594 tracks of the RD1 movies, classes by five annotators (Ann1..Ann5)
Annotations_FD2.csv (458 kB)            1600 tracks of the RD2 movies, classes by one (MANUAL_ID)
Sec1_case_study.zip (32.2 GB)           1_Raw/OGY1192_*_MMStack_Pos*.ome.tif      53 movies, no tracks
```

A movie is a Micro-Manager OME-TIFF, tifffile axes `TYX` (615, 700, 1023) `uint16`, 615 uncompressed pages. A
table has one row per track: one mean position, a first and a last frame, a class per annotator.

## Urls decide the form

- **One movie** (a name ending `.tif` or `.tiff`; a zip member `<zip url>::<member>` or a plain URL): the raw.
- **One table (`.csv`) and one movie**, in any order: a label on the grid of the movie's frame. Bind the movie
  that the paired raw entry reads, with the same `t` and `half`.

Anything else (two movies, two tables, another kind of file) raises with what was given. No globs.

## The movie

- **One frame per entry.** An `Array` has no time axis, so `t` fixes the frame and the array is `yx`. The first
  series of the file must be tifffile `TYX` with one single-sample page per frame, or one `YX` page (size-1 axes
  dropped). A z-stack (`ZYX`), a channelled or an RGB file raises an error that lists the file's series.
- **Values** as stored, in the native byte order (`uint16` here). Any integer or float page type is read.
- **Access.** A stored member or a plain file on a server that honours Range is opened by range (`plane`). A
  deflated member raises `NeedsFetch` and is staged whole with `io.fetch` (`file`): the tested movies, 417 MB over
  the network each, once per job. Either way a read takes **only the rows it is asked for** when the frame is
  uncompressed strips in one run (the tested files: 1,432,200 bytes a frame); a compressed or tiled page is
  decoded whole.
- **Voxel size.** OME `PhysicalSizeY/X` with their unit, else ImageJ's `unit` with `Y/XResolution`, else `None`.
  The tested movies say 0.13 µm in the OME-XML (and the same in the ImageJ tags and in Micro-Manager's
  `PixelSizeUm`, with `Binning` 2): y 130, x 130 nm. The frame interval is not read.
- **Two channels side by side (`half`).** Each frame of the tested movies holds the two views of an image
  splitter: the channel is named `488-561_Dual`, and the mean image has a dark gap at columns 508..514 of 1023.
  ExoFILT splits the frame and tracks one half. `half: left` presents the first `width // 2` columns (0..510),
  `half: right` the last `width // 2` (512..1022); without `half` the array is the whole frame. The two halves are
  not registered to each other (see below), so they are not offered as channels of one array.

## The table

UTF-8 text, comma-separated, a header line, then one track per line (a BOM, CRLF and blank lines are accepted;
a line with another number of cells raises, naming the line). The columns read, by name:

| column | read as |
|---|---|
| `EXPERIMENT`, `FILE_ID` | the movie: a row is of the movie whose file name starts with `<EXPERIMENT>_<FILE_ID>_` (`OGY1200_0_` for `OGY1200_0_MMStack_Pos0.ome.tif`) |
| `TRACK_START`, `TRACK_STOP` | the first and the last frame of the track, 0-based |
| `TRACK_X_LOCATION`, `TRACK_Y_LOCATION` | the track's mean position in pixels: column `floor(x + 0.5)`, row `floor(y + 0.5)` |
| `TRACK_ID` | the track's number, unique within a movie |
| the column `class_column` names | the track's class |

A table without one of the first seven raises with its columns. When no row is of the bound movie, the error lists
the movies the table has rows for (`OGY1200_4_* (394 rows)`, …). Every row of the movie is checked at open,
whatever its frames, and the open raises when:

- a `TRACK_START` or `TRACK_STOP` is not a whole number, or not `0 <= start <= stop <= frames - 1` (a table in
  seconds, or of another movie): the error counts the rows and shows the first;
- a position rounds to a pixel outside the array (with `half: left`, outside the left half): the error gives the
  rows and columns the table spans beside the array's. Positions are never shifted, scaled or clipped;
- with `classes`, a row's class is not listed: the error gives the column's values and their track counts;
- without `classes`, a `TRACK_ID` is 0 (the background's value) or is on two rows.

### What was settled on the files

**Frames, not seconds.** Every `TRACK_START` and `TRACK_STOP` of both tables is a whole number between 11 and
604; the movies have 615 frames over 70.9 s (Micro-Manager `ElapsedTime-ms` 156, 269, 387, … 70909), so seconds
would stop at 71 and not be whole. `TRACK_DURATION` equals `TRACK_STOP - TRACK_START` on all 3194 rows. On the
pixels of movie 0, the 3 x 3 mean at a track's position, less the median of the 13 x 13 around it and averaged
over 236 tracks, is 17.1 to 18.7 in the twelve frames before `TRACK_START`, 20.1 at it and 23 from three frames
on; it is 22 to 24 up to `TRACK_STOP - 2`, 18.8 at `TRACK_STOP` and 17 after. A track is alive on the frames
`TRACK_START..TRACK_STOP`, both included.

**Positions are pixels of the left half, unshifted.** All 3194 positions have x between 10.07 and 501.45 and y
between 10.9 and 689.3: inside the left 511 columns of the 1023, with the margin of about 10 pixels a detector
leaves at an image's edges. On movie 0, the mean image over each track's own frames, in a 17 x 17 window around
(`round(y)`, `round(x)`), less its median, averaged over the 237 tracks:

| read as | value at the mark | peak of the window | intensity centroid less the position (rows, columns) |
|---|---|---|---|
| column `x` (left half) | 39.6 | 39.6, at the mark | +0.11, −0.01 |
| column `x + 512` (right half) | 6.3 | 33.4, 2 rows down and 3 columns left | +0.54, −0.69 |
| row `699 − y` | 1.1 | 4.9 | |

So `x` is the frame's column and `y` its row, a whole number being a pixel's centre (a rule half a pixel away
would show as ±0.5 in the centroid). The right half shows the same puncta in the other channel about 2 rows and
2.5 columns off a plain shift: it has no tracks, and `half: right` is refused for a label.

The same holds for RD2 through this snippet: movie 4 (`RD2/OGY1200_4_MMStack_Pos0.ome.tif`) with
`Annotations_FD2.csv`, the raw and the label read at 15 frames (20, 60, … 580), single frames this time. The raw
in a 13 x 13 window around each of the 661 marked pixels, less its median, averages 41.9 at the mark, which is
the window's peak, and 29 to 30 at its four neighbours; with and without `half: left`.

## The label

- **Axes** `yx`, the shape of the raw with the same `half`; access `plane` (a read costs no bytes: the table is
  read at open, 0.5 MB, and a plane is painted from the rows alive at `t`). Voxel size as the movie's.
- **A track marks one pixel**, at its mean position, on every frame from `TRACK_START` to `TRACK_STOP`. The table
  states one position per track and no extent, so the label is a points table, not masks: a punctum is about 3
  pixels across at half height and moves a little around the mark (`MAX_DISTANCE_TRAVELED` is at most 4.1 pixels
  in these tables). Background means "no track of this table here at this frame", not "no punctum": the tables
  hold the tracks ExoFILT's filter kept.
- **With `class_column` and `classes`**: `uint8`, a track's pixel holds the 1-based place of its class in
  `classes` (a semantic label).
- **Without them**: the pixel holds the track's `TRACK_ID` (an instance label), `uint16`, or `uint32` when an id
  of the movie's rows passes 65,535 (the largest here is 6067).
- **Two tracks on one pixel.** Tracks that are alive together and round to the same pixel exist: 1 to 5 pairs a
  movie, 21 in the eight movies, one pair of them given different classes by an annotator. The class listed first
  in `classes` stays, or the lower `TRACK_ID`.
- **A frame without a track is refused**: it would be an empty label. The error lists the frames the movie's
  tracks cover as runs, and with `class_column` those of each class, e.g. for movie 0 at `t: 0`:
  `Its 237 tracks cover the frames 11..603 of 0..614; 'bona fide' at 30..319, 449..556; 'ambiguous' at 11..603`.

## Params, and how each is chosen

None needs `harness describe`: every choice is listed by an error of `harness smoke`.

- **`t`** (int): the 0-based frame. Required for a movie of more than one frame; without it the open raises and
  names the range (`0..614`). For a label, the `t` of its raw; open the label at any frame and, if no track is
  alive there, the error lists the frames that have tracks. Frames 115 ms apart are nearly the same image, so
  spread the frames of one movie over the recording, and give the reason in the binding.
- **`half`** (`left` | `right`): one channel half of a frame that holds two side by side; leave it out for a
  frame that is one image. The file does not say that it is split: it shows as a dark column
  band in the middle of a crop of the whole frame. For the tested movies the tracked half is the left (measured
  above). A label takes its raw's `half`.
- **`class_column`** and **`classes`** (label only, together): the column that holds the class and its values in
  the order of their ids. Give any column name and the error lists the table's columns; give any `classes` and
  the error lists the column's values with their counts. FD1 has `Ann1`..`Ann5`, FD2 `MANUAL_ID`, each with the
  values `bona fide` and `ambiguous`. Leave both out for `TRACK_ID`s.

## Known limits

- One frame per bound array; a movie is listed once per frame. A deflated member is downloaded once per job, but
  each entry opens it again, and the harness re-checks the staged file's CRC on each open.
- The label form opens the movie for its header (frames, frame size, voxel size); for a deflated member that
  stages the movie, which its raw entry needs anyway.
- A track is marked at its mean position on all its frames; the table has no position per frame.
- Only the first series of the TIFF; no z, channel or sample axis.
- A table is read whole at each open; one over 64 MiB is refused.
- `half` splits at `width // 2` columns from each side, leaving out the middle column of an odd width. Where
  another splitter's views meet is not read from the file.

## Tested on

`zenodo-18962705-exofilt-yeast-exocyst-tracks`. The example binds movie 0 of RD1 at four frames (`t` 100, 200,
300, 500) as the left half, each with the tracks of `Annotations_FD1.csv` as `Ann1` classes.

- `harness smoke`: ok, four raws and four labels of shape [700, 511], no errors, 418,804,072 bytes fetched from
  an empty cache (the deflated movie once and the table). Its only warnings are the labels' dtype: the record
  gives the tables' dtype as `unknown`, the painted ids are `uint8`.
- `harness crop --n 4`, `harness verify` and `harness preview`: 4 of 4 crops made (two placed on an annotation,
  two as drawn), 4 of 4 verified; in the overlays the marks sit on puncta at the cells' edges. Verify ran with a
  licence added to a copy of the record (Zenodo gives MIT; the record block in the issue carries none, and
  without one its only error is "crop.json has no licence").
- Against the files read another way: frames 0, 100, 300 and 614 through the snippet equal tifffile's pages,
  whole and as each half; the labels at `t` 100, 300 and 500, as classes and as `TRACK_ID`s, with and without
  `half`, equal the marks computed from the table with `csv` (25, 32 and 20 tracks; 4, 2 and 2 of them bona fide).
- The measurements above, on movie 0 with FD1 and on movie 4 with FD2.
- A Sec1 movie (`1_Raw/OGY1192_2_MMStack_Pos21.ome.tif`, an ImageJ hyperstack, tifffile `TYX`
  (615, 1024, 1024), deflated in the 32 GB zip): frame 307 opens as `yx` 1024 x 1024 `uint16`, equal to
  tifffile's page, voxel size `None` (the file gives no unit). Those movies have no table.

The other six movies were not downloaded; their rows were checked in the tables alone (frames, positions and
collisions, as stated above).

Checked on files written by tifffile, through the loader with a local `io`: every frame of an OME-TIFF, a
big-endian ImageJ hyperstack, a zlib-compressed and a float32 movie, staged and by range, whole and as each half,
against the source data (whole frames, patches, single rows, columns and pixels, stepped and reversed slices,
an empty slice); two rows of an uncompressed frame read by range cost exactly those rows' bytes; a single-page
file with and without `t`; voxel sizes from OME and from ImageJ tags; labels as classes and as `TRACK_ID`s
against hand-placed marks (rounding at .5, a BOM and CRLF, urls in either order, a movie whose prefix another
movie's extends, both rules for two tracks on one pixel, `uint32` ids); and every error named above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
