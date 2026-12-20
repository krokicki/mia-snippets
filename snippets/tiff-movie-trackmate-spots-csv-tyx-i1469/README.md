# tiff-movie-trackmate-spots-csv-tyx-i1469

Reads **a single-channel TIFF movie as one array with a time axis** (`tyx`, every frame), and, as its label
form, **the spots of a TrackMate spots table marked on the frames of that movie** (`tyx`, every frame). Written
for issue 1469 (Zenodo 11282716, the CellTracksColab breast cancer cell dataset), whose movies the catalog read
one time point at a time. It supersedes `trackmate-spots-csv-tiff-movie-frame-i1035`, which reads the same two
kinds of file as one frame per binding entry.

```
Raw_<cond>_R<n>.zip           12 zips, members deflated
  Raw_<cond>_R<n>/<stem>.tif            233 movies, 180,370,306 bytes each (about 110 MB deflated)
Monolayer_edges.zip
  Monolayer_edges/<stem>_edge.tif       116 edge masks, 90,192,605 bytes each (0.3 MB deflated)
Tracks.zip
  Tracks/<cond>/R<n>/<stem>-spots.csv   117 spots tables, about 9 MB: one row per nucleus per frame
  Tracks/<cond>/R<n>/<stem>-tracks.csv, -edges.csv, .xml     the same tracks otherwise (not read)
```

A movie is an ImageJ TIFF, big-endian, header `images=86 frames=86`, 86 uncompressed pages of 1024 x 1024
`uint16` in one run behind the first IFD; an edge mask is the same with `uint8` pages.

## Urls decide the form

- **One movie** (a name ending `.tif` or `.tiff`; a zip member `<zip url>::<member>` or a plain URL): the
  movie's pixels. This is the raw, and also a label that is itself a movie (the edge masks).
- **One spots table (`.csv`) and its movie**, in any order: a label of spots on the movie's grid. Bind the movie
  that the paired raw entry reads.

Anything else (two movies, two tables, another kind of file) raises with what was given. No globs.

**The table is the one named after the movie**: its file name starts with the movie's name less
`.tif`/`.tiff` (and `.ome`), followed by something that is not a letter or digit: `<stem>-spots.csv` for
`<stem>.tif`. Any other table is refused before a byte is read, with the name to bind. Every movie of a dataset
has the same frames and size, so the table of another movie would open and mark cells that are not there.

## The movie

- **Axes `tyx`, every frame.** `t` arrives as an index, one frame a read (a slice of `t` is answered too).
- **Frame order is the file's page order**, which the file itself states: an ImageJ header counts its pages as
  frames (`images=N frames=N`), and frame `i` is page `i`; an OME-TIFF or tifffile file is read through its
  first series, which must be `TYX`, frame `i` being index `i` of its T axis. A single page is a movie of one
  frame. A file with channels or z beside its frames is refused with what its header says. A file that does not
  call its pages frames (an ImageJ stack that says `slices=N`, a plain multi-page TIFF) is refused, and read
  with `pages_are_frames: true`. A label movie is read by the same rule, so its frame `i` is the raw's.
- **Values** as stored, in the native byte order. Any integer or float page type; a label must be an integer
  type (the harness's rule), as the `uint8` masks are.
- **Voxel size.** OME `PhysicalSizeY/X` with their unit, else ImageJ's `unit` with `Y/XResolution`, else `None`.
  The tested movies say µm and 1577923/1000000 pixels per µm: 633.74 nm. The frame interval is not read.
- **What a read costs.** A stored member or a plain file is read by range. A **deflated member is inflated where
  it lies in the zip**: the snippet reads the zip's directory, then feeds the member's packed bytes to an
  inflater by range, forwards and only as far as the rows asked for. A copy of the inflater's state is kept
  every 8 MiB of inflated bytes, so a read behind the furthest point starts from the state before it (at most
  8 MiB inflated again, no bytes fetched) and never from the member's beginning. Neither the packed nor the
  inflated member is held whole, in memory or on disk; the pass that reaches the member's end checks its
  length and CRC against the zip's directory. Of an uncompressed page only the rows asked for are read (a page
  compressed in strips: the strips that hold them). `access` is `plane`; `file` only for a file whose server
  gives no ranges, which is staged with `io.fetch`.

  On the tested movie, from an empty cache: opening costs 2,030,450 bytes (the old readers staged the member:
  109,904,737); a patch of frame 0 nothing more; frame 43 brings the total to 58.7 MB; frame 10 after it costs
  nothing; frame 85 brings it to 111.1 MB, the whole member, whose CRC is then checked. The states live in the
  opened array: another array of the same movie in the job starts again, with the packed bytes the job's cache
  holds.

## The label of spots

- **Axes `tyx`, the movie's shape**; `access` `plane` (a read costs no bytes: the table is read at open and a
  region is painted from the rows of its frame). Voxel size as the movie's. Of the movie only the header is
  read (the first block of a deflated member).
- **Frame `t` holds the rows with `FRAME == t`**, TrackMate's 0-based frame. A frame without a row is empty;
  every frame of the movie is presented.
- **Values**: `TRACK_ID + 1` (`TRACK_ID` starts at 0, the background's value), `uint16`, or `uint32` when a
  `TRACK_ID` reaches 65,535. The same track has the same id on every frame.
- **`mark: point`** (the default): a spot marks the pixel at row `floor(POSITION_Y / pixel + 0.5)`, column
  `floor(POSITION_X / pixel + 0.5)`: TrackMate's whole coordinates are pixel centres. Background means "not a
  spot's centre", not "no cell". Of two spots on one pixel the lower id stays.
- **`mark: disc`**: every pixel whose centre is within the row's `RADIUS` of the position, cut at the frame's
  edges; a pixel in reach of several spots takes the nearest position, the lower id of two as near, whatever
  region is read. A disc has the object's area (StarDist: `RADIUS = sqrt(AREA / π)`), not its shape.

**The table.** Comma-separated text; UTF-8 or a single-byte charset, a BOM, CRLF and blank lines accepted. The
first line holds the column ids; the lines between it and the first line whose `FRAME` is a whole number are
header lines (TrackMate writes three more: names, short names, units; the record's note says three in all, the
files have four), and the one that gives `POSITION_X` a unit in brackets is the units line. Columns are read by
name: `FRAME`, `POSITION_X`, `POSITION_Y`, `TRACK_ID`, and `RADIUS` where the table has it. TrackMate's
per-track (`-tracks.csv`) and per-link (`-edges.csv`) tables are refused with the name of the table to bind.

**The unit of the positions.** The units line names it: a length (µm, um, micron, nm, mm) is divided by the
movie's own pixel size, y and x each by its own; `pixels` are pixels. Three cases need the binding:

- no units line, or an unknown unit: `unit` (or `pixel_size` when the movie states no pixel size);
- **the units line says pixels and the movie states a pixel size**. TrackMate writes positions in the unit of
  its image, so one of the two files is not what it says, and positions in µm read as pixels still fit inside
  the frame: nothing would fail and every mark would be off its object. The open raises, with the spans of
  `POSITION_X` and `POSITION_Y` beside the frame's size in pixels and in µm, and `unit` says which holds.
  This is the tested dataset: see below.

Every row is checked at open, and the open raises when a `FRAME` is not a whole number in `0..frames - 1`; a
`TRACK_ID` is neither a whole number from 0 nor empty; a position is not a finite number; a `TRACK_ID` is empty
and `untracked` is not set; or **a spot's centre lies further outside the frame than its `RADIUS`** (a table of
another movie or in another unit; the error gives the rows and columns the table spans). A centre outside the
frame by less than its radius is an object that the frame's edge cuts: it has no pixel, so it marks nothing as
a point and shows the part of its disc that is inside with `mark: disc`. Positions are never shifted or clipped.

## Params, and how each is chosen

None needs `harness describe`: every choice is named by an error of `harness smoke`.

- **`pages_are_frames`** (`true`): only when the open error says the file does not call its pages frames, and
  the record's documents say they are frames in the order taken. Not needed for the tested files.
- **`unit`** (`pixel`, `um`, `µm`, `micron`, `nm`, `mm`): the unit of the table's positions, when the open
  error asks for it. Choose from the spans the error prints: the reading in which the spots reach across the
  frame is the right one (the tested table spans x -0.8..649.1, and the frame is 1024 pixels or 649.0 µm wide:
  `um`). Where that does not decide, measure as below.
- **`pixel_size`** (float): the length of one pixel in the unit of the positions, only for a movie that states
  no pixel size. Not together with `unit`.
- **`mark`** (`point` | `disc`): leave it out for points; `disc` where the binding wants the objects' extent
  approximated, which the `label_key` should then say.
- **`untracked`** (`skip`): only when the open error says the table has spots with an empty `TRACK_ID`.

## What was settled on the files

Movie `Raw_CTRL_R1/R1_cell migration R1 - Position 79_XY1562686175_Z0_T00_C1.tif` and its table (20,767 rows;
FRAME 0..85 with 144 to 285 spots on every frame; 297 tracks, `TRACK_ID` 0..431, none empty, no track twice on
a frame; four header lines, units line `(pixels)` for X, Y, Z and RADIUS).

**The positions are µm, frames are 0-based, x runs along the columns.** The table carries its own check: 
`MEAN_INTENSITY_CH1`, the mean of the image inside each spot. Against the mean of the raw within `RADIUS` of the
position, over the spots of frames 1, 2, 41, 42 and 84:

| read as | spots | correlation | mean difference (counts) |
|---|---|---|---|
| positions and radius in µm, divided by the movie's 0.63374 µm (as bound, `unit: um`) | 1017 | 0.998 | 9 |
| pixels, as the units line says | 1005 | 0.534 | 280 |
| µm, the spots of frame t on frame t + 1 / t − 1 | 1017 | 0.964 / 0.949 | 47 / 48 |
| µm, x and y exchanged | 1017 | −0.079 | 331 |
| µm, rows flipped / columns flipped | 1017 | 0.554 / −0.298 | 315 / 275 |

**A whole coordinate is a pixel's centre.** The centroid of the raw above the frame's median within each spot's
disc, less the position, averages +0.14 rows and +0.04 columns (2251 spots of 11 frames, s.e.m. 0.014); a rule
half a pixel away would show ±0.5.

**Centres outside the frame.** 127 of the 20,767 spots (0.6 %) round to a pixel outside the frame, by up to
1.3 pixels (columns −1..1024), each well within its radius (median 12 pixels): nuclei cut by the frame's edge.

**The edge masks are lines.** `<stem>_edge.tif` has the values 0 and 255, and 0.3 % of frames 0, 43 and 85 is
255: the front of the cell sheet, one line across the frame, not a filled region.

## Known limits

- One page per frame, one sample per pixel: no z, channel or RGB, and only the first series of a file that is
  not ImageJ's. For a file that is not an ImageJ single run of pages, each frame's IFD is read (an OME-TIFF's
  series needs every IFD, which in a deflated member means inflating as far as they lie).
- A read of frame `t` of a deflated member costs the member's packed bytes up to that frame the first time, so
  crops spread over a movie cost most of it, once per opened array.
- Only x and y of the table; `POSITION_Z` and `POSITION_T` are not read. A table is read whole at each open
  (9 MB here); one over 256 MiB is refused.
- A table named otherwise than after its movie is not read. Discs, not outlines.
- Members packed otherwise than Deflate or Stored, or encrypted, are staged whole through `io.fetch`.

## Tested on

`zenodo-11282716-celltrackscolab-breast-cancer-migration`: the example binds the record's sample movie, its
spots as points and its edge mask.

- `harness smoke`, empty cache: ok, raw and both labels `[86, 1024, 1024]`, no errors, 10,216,019 bytes
  fetched. Its only warning is the spots label's dtype (`uint16`; the record says `unknown` for the table).
- `harness crop --n 4`: 4 of 4 made, none rejected, twice (frame 5: 17.6 MB fetched; frame 81: 119.3 MB);
  `harness verify`: 4 of 4 ok, with a placeholder licence added to a copy of the record (the record block of
  the issue has none, and without it verify's only error is "crop.json has no licence"); `harness preview`:
  the marks lie on the nuclei, one each (32, 32 and 33 in three crops; the raw PNG is three to five times its
  median at the marks), and the edge line follows the sheet's front. The fourth crop lies in the cell-free
  half of the frame and is empty.
- Against the files read another way: frames 0 (a patch), 10, 43 and 85 through the snippet equal tifffile's
  pages of the member staged whole, as do frames 0, 43 and 85 of the edge mask; the label equals the table
  marked with `csv` on all 86 frames (20,640 marks); every point lies inside its own disc with `mark: disc`.
- `harness describe --binding`: the spots label has 166 to 280 ids on its planes, each one component.

Checked on files written by tifffile, through a local `io`: a big-endian ImageJ movie as a deflated member (with
inflater states every 256 KiB), a stored member, a plain file and a file staged whole, a zlib-compressed movie
in strips, an OME-TIFF, a `uint8` mask movie, a `slices` header and a plain multi-page file with
`pages_are_frames`, a single page, each against the source data (whole frames forwards and back, patches,
single rows and columns, stepped and reversed slices, an empty slice, a slice of t); two rows of an
uncompressed frame cost exactly those rows' bytes; point labels against hand-placed marks on every frame
(urls in either order, one and four header lines, CRLF, Latin-1, units µm, micron and pixels, `unit`,
`pixel_size`, a movie without a calibration, `untracked`, two spots on one pixel, a centre outside the frame,
`uint32` ids); disc labels against a brute-force painting, whole frames and regions; and every error named
above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
