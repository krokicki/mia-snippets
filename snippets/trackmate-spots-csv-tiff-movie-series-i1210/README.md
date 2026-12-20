# trackmate-spots-csv-tiff-movie-series-i1210

Reads **a single-channel TIFF movie whole, as one `tyx` array**, and, as its label form, the **spots of a
TrackMate spots table marked on the movie's frames**, a `tyx` label of the same extent. Written for issue 1210
(Zenodo 11285514, the CellTracksColab filopodia dataset). It supersedes
`trackmate-spots-csv-tiff-movie-frame-i1035`, which reads the same two kinds of file one frame at a time
(`params.t`): a time series is one array with a t axis (SPEC §2).

```
Raw_{MYO10WT,MYO10dFERM,MYO10TH}_R{1,2,3}.zip   9 zips, 156 to 515 MB, members deflated
  Raw_<construct>_R<n>/<stem>.tif                 112 movies, 85.9 or 94.5 MB each (15 to 44 MB deflated)
Tracks.zip (1.12 GB, members deflated)
  Tracks/<construct>/R<n>/<stem>-spots.csv        112 tables, 1.6 to 14 MB: one row per punctum per frame
  Tracks/<construct>/R<n>/<stem>-tracks.csv       one row per track, no position per frame (refused)
  Tracks/<construct>/R<n>/<stem>.xml              the TrackMate session (not read)
```

`<stem>` is `Image22-AiryscanProcessing-06.czi-Image22#2-driftcorrected` and the like.

## Urls decide the form

- **One movie** (a name ending `.tif` or `.tiff`; a zip member `<zip url>::<member>` or a plain URL, where a
  repository's `.../files/<name>/content` is `<name>`): the raw.
- **One spots table (`.csv`) and its movie**, in any order: a label of the movie's extent. Bind the movie that
  the paired raw entry reads.

Anything else (two movies, two tables, another kind of file) raises with what was given. No globs.

**Which table belongs to a movie.** Two checks, since every movie here has 180 frames and nearly all the same
frame size, so a wrong table would open and mark puncta that are not there:

1. *The name.* The table's file name starts with the movie's name less `.tif`/`.tiff` (and `.ome`), followed by
   something that is not a letter or digit: `<stem>-spots.csv`. Any other table is refused before a byte is read.
2. *The frame interval.* The name does not settle it here: **five movie names occur in two zips each**
   (`Image14-AiryscanProcessing-04.czi-Image14#1..5-driftcorrected.tif` in `Raw_MYO10TH_R2.zip` and in
   `Raw_MYO10TH_R3.zip`), with the tables of the same names in `Tracks/MYO10TH/R2` and `Tracks/MYO10TH/R3`. The
   table to bind is the one in the folder of the movie's zip: `Raw_<construct>_R<n>.zip` goes with
   `Tracks/<construct>/R<n>/`. The snippet does not read folder names; it checks what the files say. TrackMate
   writes `POSITION_T` = `FRAME` × the frame interval of the movie it tracked, and ImageJ writes that interval
   into the movie (`finterval`). When the table's unit of `POSITION_T` is seconds and the movie states an
   interval, `POSITION_T / FRAME` of the table's last frame must equal it within 0.1 %, else the open raises with
   both numbers. In all 112 pairs of this dataset the two are equal to the last digit (28 different intervals,
   5.03 to 8.64 s), and the two `Image14` sets differ (6.564 s in R2, 7.585 s in R3), so each of the ten wrong
   pairings is refused. A table whose `POSITION_T` equals `FRAME` (TrackMate run without a time calibration, as
   in the tables of Zenodo 10539720) says nothing and passes, as does a movie without `finterval`.

## The movie

- **Axes `tyx`**, shape (frames, height, width): here (180, 512, 512) for 104 movies and (180, 488, 488) for the
  8 of `Image8` and `Image9` in `Raw_MYO10TH_R1.zip`. The first series of the file must be tifffile `TYX` with
  one single-sample page per frame; one `YX` page is a movie of one frame, (1, height, width). A z-stack
  (`ZYX`), a channelled or an RGB file raises an error that lists the file's series.
- **Frame order: the page index in the file.** Frame t is page t of the series; all frames are in the one file,
  written by ImageJ in the order they were taken (`images=180`, `frames=180`). Nothing is sorted by name.
- **A read is of one frame**: `region["t"]` is an index (a slice raises), with rows and columns as indices or
  slices. A read takes **only the rows it is asked for** when the frame is uncompressed strips in one run (the
  tested files: one strip of 524,288 bytes a frame); a compressed or tiled page is decoded whole, and kept while
  the reads stay on that frame.
- **Values** as stored, in the native byte order (`uint16`, big-endian in the files). Any integer or float page
  type is read.
- **Access.** A deflated member raises `NeedsFetch` and is staged whole with `io.fetch`: `file` (the tested
  movies, 15 to 44 MB over the network each, once per job). A stored member or a plain file on a server that
  honours Range is opened by range: `chunk` where the pages are uncompressed (a read costs the rows under the
  box), `plane` where a page has to be decoded whole.
- **Voxel size.** OME `PhysicalSizeY/X` with their unit, else ImageJ's `unit` with `Y/XResolution`, else `None`;
  time has no entry. The tested movies say `unit=micron` and `XResolution` 6263054/1000000 pixels per micron
  (their `ResolutionUnit` tag is NONE, which ImageJ's own unit replaces): y and x 159.67 nm, the record's 159.7.
  The movies have five pixel sizes: 159.67 nm (45 movies), 174.46 (46), 172.97 (11), 188.70 (6), 195.78 (4).
  The frame interval (`finterval`, 7.297 s in the bound movie, where the record's text says 5 s) is read only
  for the check above.

## The table

Text, comma-separated; UTF-8, or a single-byte charset where a micro sign is not UTF-8 (a BOM, CRLF and blank
lines are accepted; a line with another number of cells raises, naming the line).

**Header lines.** The first line holds the column ids. TrackMate writes three more before the spots: long names,
short names and units (`,,,(quality),(micron),(micron),(micron),(sec),,(micron),…`). The record's note says three
header rows; the files have four. They are not counted but recognised: the lines between the column ids and the
first line whose `FRAME` is a whole number are header lines (at most three), and the one that gives `POSITION_X`
a unit in brackets is the units line. A table with the column ids alone is read too, but then needs `pixel_size`.

The columns read, by name:

| column | read as |
|---|---|
| `FRAME` | the 0-based frame of the movie the spot is on: the label's t |
| `POSITION_X`, `POSITION_Y` | the spot's position, a length in the unit of the units line: column `floor(x / pixel size + 0.5)`, row `floor(y / pixel size + 0.5)` |
| `TRACK_ID` | the track the spot belongs to, from 0; the label's value is `TRACK_ID + 1` |
| `RADIUS` | with `mark: disc` only: the radius of the spot's disc, in the same unit |
| `POSITION_T` | only for the check that the table is of the movie (above) |

A table without one of the first four columns raises with its columns; for TrackMate's per-track table
(`-tracks.csv`: `TRACK_START`, `TRACK_STOP`, mean positions) the error says to bind the spots table.

**Pixel size.** The units line gives the positions' unit. A length unit (micron, µm, um, nm, mm) is divided by
the movie's own pixel size in that unit, y and x each by its own; `pixel` means the positions are pixels
already. No units line, another unit, or a movie that states no pixel size raises, asking for `pixel_size` and
giving what the table and the movie say.

Every row is checked at open, whatever its frame, and the open raises when:

- a `FRAME` is not a whole number in `0..frames - 1`: the error counts the rows and shows the first;
- a position rounds to a pixel outside the frame and `outside` is not set: the error gives the rows and columns
  the table spans beside the frame's. Positions are never shifted or clipped;
- a `TRACK_ID` is neither a whole number from 0 nor empty, or a position is not a finite number;
- a `TRACK_ID` is empty (a spot in no track) and `untracked` is not set: the error counts those rows and gives
  their frames;
- the table times its spots by another frame interval than the movie's (above).

## The label

- **Axes `tyx`**, the shape of the movie; access `plane` (a read costs no bytes: the table is read at open, and
  the region asked for is painted from its frame's rows). Voxel size as the movie's.
- **Frame t holds the rows whose `FRAME` is t.** The table's own frame index gives the order and the pairing
  with the raw: `FRAME` t is page t of the movie (measured below). **A frame without a tracked spot is an empty
  plane**, not an error: the label has the raw's frames, all of them.
- **Values**: `TRACK_ID + 1` (`TRACK_ID` starts at 0, which is the background's value), `uint16`, or `uint32`
  when a `TRACK_ID` of the table reaches 65,535. An instance label whose ids are tracks: the same punctum has
  the same id on every frame of the movie. Where a track has two spots on one frame (after a split; none here)
  both carry the id.
- **`mark: point`** (the default): a spot marks the one pixel its position rounds to. The table gives a position
  and no outline, so this is a points label: background means "not a spot's centre". Of two spots on one pixel
  the lower id stays (no two spots of a frame round to one pixel in the 112 tables).
- **`mark: disc`**: a spot marks every pixel whose centre is within `RADIUS` of its position, and always its own
  pixel; discs are cut at the frame's edges. A pixel in reach of several spots takes the one whose position is
  nearest, the lower id of two as near, whatever region is read. On the bound movie the discs of frames 0, 90
  and 179 cover 1.7 to 1.9 % of the frame. A disc is the detector's radius about the position, not an outline.

## Params, and how each is chosen

None needs `harness describe`: every choice is listed by an error of `harness smoke`. The raw takes none.

- **`mark`** (`point` | `disc`): leave it out for a points label. Choose `disc` where the binding wants the
  spots' extent approximated; the label is then no longer a points table, which the `label_key` should say.
- **`pixel_size`** (float): leave it out when the table has a units line and the movie a calibration (the tested
  files). Otherwise the open error says what is missing and what each file states; give the length of one pixel
  in the unit of the positions (1 when they are pixels).
- **`untracked`** (`skip`): only when the open error says the table has spots with an empty `TRACK_ID`; they are
  then left out, and the label marks tracked spots only. One table of the 112 has them:
  `Tracks/MYO10dFERM/R3/Image7-AiryscanProcessing-01.czi-Image7#2-driftcorrected-spots.csv`, 468 of 10,832 rows.
- **`outside`** (`skip`): only when the open error says spots lie outside the frame *and* the spans it prints
  are the frame's own but for a row or column just past the edge. Such a spot marks no pixel (as a disc, the
  part of its disc inside the frame). Two tables of the 112 have them, both of 488-pixel movies whose columns
  are 0..487: `Tracks/MYO10TH/R1/Image8-…-Image8#2-driftcorrected-spots.csv` (27 of its spots at column 488) and
  `…Image8#4-driftcorrected-spots.csv` (1). Spans far off the frame mean another movie or pixel size: do not set
  it then.

## What was settled on the files

**All 112 movies**, from the first 20 kB of each member inflated (the first page directory and ImageJ's
description): ImageJ 1.52i, `images=180`, `frames=180`, `unit=micron`, uint16, big-endian, uncompressed, one
sample; 512 × 512 (104) or 488 × 488 (8); every member deflated. Each has exactly one table of its name in the
folder of its construct and replicate.

**All 112 spots tables**, read whole (1,480,448 rows; 3,812 to 32,336 a table, up to 207 spots a frame, the
highest `TRACK_ID` 200 to 1,682): four header lines and 31 columns each, positions and `RADIUS` in `(micron)`, `POSITION_T` in
`(sec)`. `FRAME` is a whole number 0..179 on every row and **every frame of every table has spots**, so the
empty plane is reached on these files only between a table's marks. No track has two spots on a frame. Median
`RADIUS` 3.0 to 3.6 pixels. Empty `TRACK_ID`s and spots past the edge: the three tables named above, no others.

**The bound movie and its table** (`MYO10WT/R2/…Image22#2`, 23,836 rows, 1,215 tracks, 88 to 157 spots a
frame). The mean value of the movie at the marks, by reading (the movie's mean is 54.8):

| read as | mean value at the marks |
|---|---|
| as the snippet reads it | 1970.2 |
| the spots of frame t on frame t + 1 / t − 1 / t + 5 | 1337.4 / 1340.8 / 919.2 |
| frames in reverse order | 247.0 |
| rows flipped / columns flipped / x and y exchanged | 53.7 / 76.7 / 82.0 |
| random places | 55.5 |

So `FRAME` is the 0-based page, positions are micron from the top left with x along the columns, and the pixel
size is the movie's. **Half a pixel**: the rule is TrackMate's, a whole coordinate being a pixel's centre. The
centroid of the values above their median in the 7 × 7 pixels about each mark, less the spot's position in
pixels, averages +0.055 rows and +0.048 columns (23,836 spots, s.e.m. 0.002); the other convention would show
0.5.

## Known limits

- A deflated movie is downloaded whole once per job; the label form opens the movie for its header (frames,
  frame size, pixel size, interval), which stages it too, as its raw entry does anyway.
- Movies of one name with the same frame interval, or a table without times, are told apart by nothing: the
  binding must name the table of the movie's own folder.
- Only x and y: `POSITION_Z` (0 here) is not read, and only the first series of the TIFF, with no z, channel or
  sample axis. An OME-TIFF's frame interval is not read, so its table gets the name check only.
- Discs, not outlines. A table is read whole at each open; one over 64 MiB is refused.

## Tested on

`zenodo-11285514-celltrackscolab-myo10-filopodia`. The example binds `MYO10WT/R2/…Image22#2` whole, with the
spots of its table as points.

- `harness smoke`: ok, raw and label of shape [180, 512, 512], no errors, 44,960,727 bytes fetched from an empty
  cache (the deflated movie once and the table). Its only warning is the label's dtype: the record gives the
  table's dtype as `unknown`, the painted ids are `uint16`.
- `harness crop --n 4`, `harness verify` and `harness preview`: 4 of 4 crops made, none rejected, 4 of 4
  verified, from frames 141, 108, 42 and 104 (two placed on an annotation); in the overlay the marks lie on the
  puncta. Verify ran with a licence added to a copy of the record (the record block in the issue carries none).
- Against the files read another way: all 180 frames through the snippet equal tifffile's pages, whole and as
  patches; all 180 label frames equal the marks computed from the table with `csv` (23,836 marked pixels), and
  each point lies inside its own disc with `mark: disc`.
- Through `harness smoke`, the dataset's other cases: `MYO10TH/R1/…Image8#2` (488 × 488) is refused for its 27
  spots at column 488 and reads with `outside: skip` ([180, 488, 488]); `MYO10dFERM/R3/…Image7#2` is refused for
  its 468 untracked spots and reads with `untracked: skip`; `Raw_MYO10TH_R2/…Image14#1…tif` with the table of
  the same name from `Tracks/MYO10TH/R3` is refused (7.58547 against 6.56435 s a frame).

Checked on files written by tifffile, through the loader with a local `io`: every frame of a big-endian ImageJ
hyperstack, an OME-TIFF, a zlib-compressed and a float32 movie, staged and by range, against the source data
(whole frames, patches, single rows, columns and pixels, stepped and reversed slices, an empty slice, negative
and numpy indices for t); three rows of an uncompressed frame cost exactly those rows' bytes; a single-page file
as one frame; a region without t or with a slice for t refused; voxel sizes from OME and from ImageJ tags; point
labels against hand-placed marks (rounding at .5, urls in either order, frames without a spot empty, `uint16`
ids, `pixel_size` on a movie without a calibration, `untracked`, `outside`); disc labels against a brute-force
painting, whole and by region; and every error named above, among them a table of another frame interval.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
