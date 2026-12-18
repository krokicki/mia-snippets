# trackit-mat5-batch-track-points-frame-i1113

A **label only**: the molecules that the tracks of a TrackIt result file place on **one frame** of the movie they
were found in, as `yx` instance points whose ids are the tracks' numbers; of a file with sub-regions (the nuclei
the authors outlined), the tracks of the **region** the binding names. Written for issue 1113 (BioStudies
S-BIAD1137, single-molecule movies of histone H3 and free GFP in *S. pombe* nuclei), whose movies
`tiff-pages-staged-frame-i853` reads a frame of but whose track files no snippet read:

```
Histone_Live Cells/Hht1-HaloTag_fast imaging_(TrackIt)/
  15ms_Image (N).tif        27   plain multi-page TIFF, 1000 pages of 256 x 256 uint16, 131 MB: the movie
  15ms_Image (N).mat        27   TrackIt result of that movie, MATLAB v5 MAT-file, 0.2 to 1.2 MB   <- read here
  15ms_Image (N)_MIP.tif    27   a projection of the movie, one page
  merged_15ms.mat            1   the 27 results in one batch, 13.8 MB                              <- read here
  15ms.csv                   1   pooled table for Spot-On (no column names the movie): not read
```

## The file

TrackIt (a MATLAB tool for single-molecule tracking; the sample file says `TrackIt_v1_5_1`) saves its batch as a
MATLAB v5 MAT-file with the variables `filesTable` (a MATLAB table object, not read) and **`batch`**, a struct
array with one element per movie. What an element offers, as read from the tested files:

| field | holds |
|---|---|
| `movieInfo` | `height`, `width`, `frames` (256, 256, 1000), `fileName` (`'15ms_Image (1).tif'`, the movie), `pathName` (the author's folder), `frameCycleTime` (ms: 15, or 200 in the slow regime), `fileName2`/`pathName2` (the `_MIP.tif` shown beside it) |
| `results.tracks` | 1 x N cell array, one `k x 9` double array per track, **one row per detection**: column 1 the frame, 2 x, 3 y, 4 to 9 the spot fit's other outputs (by their values an amplitude, a background, a width and three flags) |
| `results.subRegionResults` | struct array, one element per **region**: `name` (`'Region 1 (tracking-region)'`, `'Region 2'`), and that region's `nTracks`, `trackLengths`, `jumpDistances`, ... |
| `results.tracksSubRoi` | N x 1: **each track's region**, 0 for the tracking region outside every sub-region, 1 for the first sub-region, ... (the region's place in `subRegionResults` less 1) |
| `results.spotsAll` | `frames` x 1 cell array: every detection of each frame (x, y, amplitude, ...), tracked or not |
| `results.nonLinkedSpots` | the detections in no track (frame, x, y, ...) |
| `results.*` | `nSpots`, `nTracks`, `nSubRegions`, `trackLengths`, `startEndFrameOfTracks`, `jumpDistances`, `angles`, `nonLinkedSpotsSubRoi`, ... (statistics) |
| `params` | the settings: `frameRange` ([1 1000]), `trackingRadius`, `minTrackLength` (4), `gapFrames` (4), `trackingMethod` ('Nearest neighbour'), `subRoiBorderHandling` ('Assign by first appearance'), `trackItVersion`, ... |
| `ROI`, `subROI` | the polygons tracked in, x and y like the positions: `ROI` the tracking region (the whole frame: 0.5 to 256.5), `subROI` the sub-regions drawn in it (one sub-region of four outlines in the sample file: the nuclei) |

Only `movieInfo.height`, `width`, `frames`, `fileName`, `results.tracks` (columns 1 to 3), `results.tracksSubRoi`
and the names in `results.subRegionResults` are read. The file is
parsed here with numpy and the standard library (128-byte header, then one element per variable, zlib-compressed):
`batch` is inflated and walked to those fields, everything else is stepped over.

**Units and origin.** Neither is stated in the file; they are TrackIt's (MATLAB's) conventions, checked on the
pixels below:

- **Frames count from 1**: column 1 is the frame's place in `spotsAll`, which has one cell per movie frame. A
  detection at TrackIt's frame `f` is on the movie's page `f - 1`, so `t = f - 1`.
- **x and y are in pixels, counted from 1**, x along the columns and y along the rows, a pixel's centre at its
  number: the first pixel spans 0.5 to 1.5 (`ROI` runs from 0.5 to 256.5). A detection marks

      row floor(y - 0.5), column floor(x - 0.5)

- No pixel size is in the file, so `voxel_size_nm` is `None`. (The folder's csv is the same positions times 0.11,
  in µm: its first row, frame 2, x 16.085013, y 12.634502, is track 1's first detection, 146.2274, 114.8591.)

## Regions: which tracks are molecules

TrackIt detects and links over its whole tracking region (here the whole frame), and where sub-regions were drawn
it puts every track in one region: the sub-region it begins in, or the tracking region if it begins in none
(`params.subRoiBorderHandling`: 'Assign by first appearance'). Every tested movie has one sub-region, `'Region 2'`,
drawn by the authors as outlines around the nuclei (1 to 9 of them a movie), and `'Region 1 (tracking-region)'`
for the rest of the frame. **The molecules of this study are the tracks of `'Region 2'`**:

- The folder's `15ms.csv`, the authors' pooled track table for Spot-On, has 39,810 rows: exactly the detections of
  the `'Region 2'` tracks of the folder's 27 movies (`merged_15ms.mat`; the other tracks have 29,137). Of
  `15ms_Image (1).mat` it holds the 26 tracks of `'Region 2'` (as trajectories 1 to 26) and none of the other 53.
- In the fast movies the tracks outside the nuclei are noise that the detector finds along the frame's border,
  most of it in the four corners: in `15ms_Image (1)` all 282 detections of the 53 tracks lie within 12 pixels of
  the frame's edge (272 of them in a corner, about 5 pixels in from both edges), in the fixed-cell `Image (1)` all
  172 of 34 tracks, in the GFP `Image 1T` 4136 of the 4252 of 447 tracks. There the raw is above the frame's
  median for that one frame only (table below: +8.2 at the mark, +0.9 one frame later), where a molecule stays.
  No track of `'Region 2'` of these movies comes within 12 pixels of the edge.
- In the slow movie the 6 tracks outside the outlines are lasting spots (+37.1 at the mark, +27.8 one frame
  later), not noise; they are outside the authors' regions of interest all the same.

So a movie with sub-regions **needs `region`**, and the label marks that region's tracks only. A track keeps its
number (its place in `results.tracks`) whichever region is marked. A few detections of a `'Region 2'` track lie
just outside the outlines (2 of 273 in the sample file): a track belongs to the region it begins in, and the
polygons themselves are not read.

## The label

`yx`, `uint32`, shape (`movieInfo.height`, `movieInfo.width`), `access` `plane`. A pixel holds the **number of the
track** (from 1, its place in `results.tracks`) of the chosen region that has a detection there on frame `t`,
every other pixel 0. The
same number is the same molecule on other frames of the movie. Of two tracks on one pixel the lower number is
painted. A track marks **nothing on a frame it has no detection in**: tracks bridge gaps of up to `gapFrames`
frames, and such a frame has no row and no position. Detections in no track (`nonLinkedSpots`, three quarters of
the detections of the tested movie) and the tracks of the other regions are not marked, so background means "no
tracked detection of the region here on this frame", not "no molecule". A molecule is one pixel: the file gives a position and a fitted width, not an outline.

Everything is checked at open: a detection of the region's tracks whose frame is not a whole number, whose
position is not finite or which lies outside the movie (`movieInfo`) raises and is not dropped. `read` paints only
the part of the frame asked for.

## Urls

One: **the MAT-file** (a plain URL or a zip member; a member that ranges will not do for is staged whole). The
movie is not a url and is not read: the grid is what `movieInfo` states, and the harness checks it against the
shape of the paired raw. A file that is not a v5 MAT-file (a TIFF, the csv, a v7.3/HDF5 MAT-file) raises on its
first 128 bytes, before the rest is read.

## Params

All three are chosen from this snippet's own errors; nothing else has to know the format.

- **`region`**: the name of the region whose tracks are marked, as the file gives it
  (`results.subRegionResults(k).name`). Required for a movie with sub-regions, where open raises without it and
  lists them: `'15ms_Image (1).tif' ... has 79 tracks in 2 regions (results.subRegionResults(i).name): 'Region 1
  (tracking-region)' (53 tracks), 'Region 2' (26 tracks)`. A name the movie does not have raises with the same
  list. For this study it is `'Region 2'` (above); what a sub-region outlines in another study is its authors'
  choice, and the list says how many tracks each has. For a movie without sub-regions (one region, or a file
  that names none) it may be left out, and every track is marked.
- **`t`**: 0-based frame of the movie, the `t` of the raw the label pairs with. Required when the movie has more
  than one frame. Without it, out of range, or on a frame where no track of the region has a detection, open
  raises with the range and **the frames that have detections**, as runs counted from 0 (`1..11, 13, 15..24,
  26..27, ...`; the first 80 runs and the last). In the tested movie 231 of 1000 frames have one of `'Region 2'`.
  Bind the raw at the same frames.
- **`movie`**: the movie's file name as the file gives it (`movieInfo.fileName`). Required for a batch of several
  movies (`merged_15ms.mat`), where open raises without it and lists every movie:
  `'15ms_Image (27).tif' (1000 frames of 256 x 256, 243 tracks), ...`. For a file of one movie it may be left
  out; set, it must be that movie's name, and a name the file does not have raises with the same list. Setting it
  to the name of the file the raw reads makes a wrong pairing fail at open. A name that two elements of one batch
  share is refused.

## Which movie a result belongs to

`movieInfo.fileName` says it. In the four TrackIt folders of S-BIAD1137 (one result file of each looked at):

| folder | result | movie (`fileName`) | frames |
|---|---|---|---|
| `Histone_Live Cells/Hht1-HaloTag_fast imaging_(TrackIt)` | `15ms_Image (N).mat` | `15ms_Image (N).tif` | 1000 |
| `Histone_Live Cells/Hht1-HaloTag_slow imaging_(TrackIt)` | `Image_200ms_ (N).mat` | `Image_200ms_ (N).tif` | 200 |
| `Histone_Fixed Cells/Hht1-HaloTag_fixed cells_fast imaging_(TrackIt)` | `Image (N).mat` | `Image (N).tif` | 1000 |
| `GFP_Live Cells/NLS-HaloTag-GFP_fast imaging_(TrackIt)` | `Image N.mat` | **`Image NT.tif`** | 1000 |

In the GFP folder the movie is `Image NT.tif` (1000 pages, 131 MB); `Image N.tif` there is one 256 x 256 page
(131 kB), not the movie, so the raw of `Image 1.mat` is `Image 1T.tif`. `*_MIP.tif` are projections. The
`*_(MatlabTrack)` folders hold the results of another tool as MATLAB v7.3 (HDF5) files, which this snippet refuses.

## What was measured

On the movie's pixels, for every detection of a region's tracks: the raw value at the marked pixel minus the
frame's median, and how often the marked pixel is the brightest of its 3 x 3 neighbourhood (1 in 9 by chance, and
a spot's peak is shared between pixels).

| movie | region (detections) | as read | one frame later (`t = f`) | x and y exchanged | rows flipped | one pixel up and left |
|---|---|---|---|---|---|---|
| fast live `15ms_Image (1)` | `Region 2` (273) | +25.0, 44 % | +15.6, 18 % | +2.0, 10 % | +1.1, 9 % | +14.8, 8 % |
| | `Region 1` (282) | +8.2, 51 % | +0.9, 15 % | +2.3, 21 % | -0.9, 12 % | +1.5, 10 % |
| GFP `Image 1T` | `Region 2` (213) | +21.2, 37 % | +11.1, 15 % | +6.9, 15 % | +4.5, 15 % | +15.4, 12 % |
| | `Region 1` (4252) | +5.9, 51 % | +0.6, 15 % | +0.6, 16 % | +0.1, 14 % | +1.2, 9 % |
| slow live `Image_200ms_ (1)` | `Region 2` (860) | +48.6, 32 % | +37.8, 16 % | +2.3, 14 % | +5.7, 11 % | +37.5, 11 % |
| | `Region 1` (46) | +37.1, 22 % | +27.8, 20 % | +4.7, 11 % | +1.2, 15 % | +26.1, 4 % |
| fixed `Image (1)` | `Region 2` (826) | +22.1, 34 % | +18.8, 23 % | +0.8, 14 % | +0.5, 13 % | +14.1, 7 % |
| | `Region 1` (172) | +6.7, 59 % | +0.6, 14 % | +2.7, 27 % | -0.1, 12 % | +0.2, 7 % |

The positions are right for both regions (as read is the best of every row, and with the columns flipped the first
movie's `Region 2` gives +1.0, 15 %): the marks of `Region 1` are where the file puts them, on single-frame noise
peaks at the frame's border, and that is why they are not marked as molecules. On the first movie the intensity
centroid of the 7 x 7 pixels around each mark (all 555 detections), as a 0-based index, lies at y - 1.02 and
x - 1.03 on average: positions are 1-based pixel centres. (Histone molecules barely move between frames, hence the
smaller drop one frame later for `Region 2`, least in the slow regime and in fixed cells.)

In the six files read (the four above, `15ms_Image (2).mat` and `merged_15ms.mat` with its 27 movies): every track
array is `k x 9`; every `frameRange` is [1, `frames`]; every detection lies inside the movie (x and y 3.01 to
254.00, frames 1 to `frames`); every sampled track row is a row of `spotsAll{frame}`; every movie has the two regions
`'Region 1 (tracking-region)'` and `'Region 2'`, a `tracksSubRoi` of 0 and 1 with one entry per track, and its
`'Region 2'` tracks all begin inside the outlines of `subROI`; and `merged_15ms.mat` with
`movie: 15ms_Image (1).tif` gives the same label as `15ms_Image (1).mat`.

## Limits

- TrackIt batches only (`batch` with `movieInfo` and `results.tracks`). A file without them raises with the
  variables it holds or the fields the struct has. Little-endian v5 MAT-files only.
- One region a label. A file with several sub-regions (none tested) gives one label for each, bound separately;
  a movie with sub-regions has no "every track" label. A file whose `tracksSubRoi` does not give a region for
  each track raises when it has sub-regions.
- Frames are taken as the movie's own, from 1. No tested file has a `frameRange` that starts later; the layout
  (`spotsAll` has a cell per movie frame, `frameRange` or not) says the numbers are the movie's there too, but
  that is not tested on pixels.
- A file over 512 MiB, or a `batch` that inflates past 2 GiB, is refused. A merged batch is read whole for one
  movie's tracks (13.8 MB for 27 movies); the per-movie files are cheaper.
- The tracks are a tool's output (`params`: an intensity threshold, a spot fit, nearest-neighbour linking), not a
  manual annotation.

## Tested

`examples/s-biad1137-spombe-histone-h3-single-molecule-tracking.yaml`: `15ms_Image (1).tif` at eight frames with
its `'Region 2'` tracks, `harness smoke`:

```
ok: true
shapes: raw 8 x [256, 256], labels 8 x [256, 256]
errors: []
warnings: label 0..7: dtype uint32 is not the record's ['unknown']
bytes_fetched: 131544534   (the movie, staged once by the raw's snippet, and the 218,526-byte result file)
```

`harness crop --n 4` made 4 crops (none rejected for content or for a missing label).
