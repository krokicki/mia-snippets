# tiff-frame-files-track-xml-points-i1273

A 2D time series kept as **one single-page grey TIFF per frame**, presented as ONE array with a t axis (`tyx`),
and the **particle tracks** of such a series, from a track XML, as points on the same `tyx` grid.

Written for `zenodo-14043236-subvfi-subcellular-timelapse` (SuB-VFI): 30 folders of frames in three zips
(`REAL.zip`, `SIMULATED-test.zip`, `SIMULATED-train.zip`), each folder one sequence, with the sequence's tracks
beside the frames as `_Tracks.xml` (TrackMate) and/or `<S> snr 7 density <d>.xml` (ISBI 2012 ground truth).
The file-per-plane TIFF readers of the catalog stack such files along z; this one presents them as time.

No params. **The urls decide what is read:**

| urls | array |
|---|---|
| the frame files of one sequence | the raw, `tyx`, the frames' dtype |
| one `.xml` and the frame files of its sequence | the label, `tyx` uint32, on the frames' grid |

A url is a file, a zip member (`<zip url>::<member>`) or a glob (`<zip url>::<folder>/*.tif` over a zip's members,
`<dir url>/::*.tif` over an HTTP directory index). A file whose name ends in `.xml` is the track document; every
other file is a frame. **Bind a label with its `.xml` and then the urls of the raw it pairs with, unchanged**, so
both arrays have the same frames in the same order. A glob that matches the folder's two `.xml` raises and names
them: match the frames with `*.tif`.

## The frames and their order

Frame i of the array is the file with the i-th lowest **number in its name, compared as a number**. Nothing else
in these files says the order (each is a single page; the OME-TIFFs describe themselves as `SizeT="1"`,
`FirstT="0"`), and a glob's matches come sorted as text.

The number is found from the names, without a param: the names of one series are one pattern, text with runs of
digits, and exactly one run changes from file to file. That run is the frame's number.

| names | pattern (`#` a run of digits) | the number |
|---|---|---|
| `frame0051.tif` .. `frame0100.tif` | `frame#.tif` | 51..100 |
| `image_020.tif` .. `image_038.tif` | `image_#.tif` | 20..38 |
| `MICROTUBULE snr 7 density low t000 z0.tif` .. `t099 z0.tif` | `MICROTUBULE snr # density low t# z#.tif` | the second run, 0..99 (7 and 0 do not change) |

- The first number need not be 0 or 1, and the numbers need not be consecutive: the files are taken in number
  order as they are. A gap is a frame the folder does not have; the array does not show it.
- Raised at open, with what the names offer: names of several patterns (two sequences under one glob; the
  patterns and a name of each are listed), several numbers that change (`t# z#` both running: a stack per time
  point, not a frame per file), no number at all, one number on two files (`frame1.tif` and `frame01.tif`), and a
  single file whose name holds several numbers (nothing says which is the frame).
- Every file is one page of one sample per pixel, MINISBLACK, of whole or real numbers; its series is `YX` or has
  only axes of length 1 before `YX`. Plain TIFFs (tifffile `shaped`) and single-plane OME-TIFFs are both that. A
  file of several pages, planes or channels, a palette or an RGB image raises with what tifffile reads in it.
- All frames of one array have one height, width and dtype. Open reads the first frame's header only; a frame
  that differs raises when it is read, naming both files. Sequences differ (496 x 496, 352 x 288, 512 x 512 in
  the tested dataset): one array per sequence.
- Values are as stored. `voxel_size_nm` is `None`: the tested files state none (resolution 1/1 without a unit in
  the plain TIFFs; 0/1000 per centimetre and no `PhysicalSize` in the OME-TIFFs), and the snippet reads none.

`access` is `plane`: a read of a frame reads that frame's file and no other. A deflated zip member (every member
of the tested zips) is staged whole, which is one request; a stored member or a plain file is read whole when the
whole frame is asked for, and otherwise by the rows of the region (by range where the pixels are stored raw in one
run, else the strips or tiles the region meets). The last file read stays open.

## The tracks

Two documents are read, told apart by the root element. Both are a list of `<particle>` holding
`<detection t="…" x="…" y="…" z="…"/>`; the document is parsed as a stream at open (a DOCTYPE raises).

| root | written by | `t` is |
|---|---|---|
| `<root>` holding `<TrackContestISBI2012 SNR density scenario …>` | the ISBI 2012 Particle Tracking Challenge generator (the simulated sequences' ground truth) | **the number in a frame file's name** (`… t007 z0.tif` is t 7) |
| `<Tracks nTracks spaceUnits frameInterval timeUnits from="TrackMate v7.12.2">` | TrackMate's "export tracks to XML" (automatic tracking of the frames in the folder) | **the index of the frame in number order**: TrackMate counts the frames it opened from 0, whatever number the first file has |

- **Where a detection is marked.** Column `floor(x + 0.5)`, row `floor(y + 0.5)` of its frame: a pixel's centre is
  at its index. One pixel per detection; the documents give a position and no extent.
- **Values.** The track's id: the 1-based place of the detection's `<particle>` in the document (neither document
  gives a particle a name; a `<particle>` without detections still takes its number). The same id marks the same
  particle on its other frames. 0 is "no detection here". Where two detections of a frame round to one pixel it
  keeps the lower id. (That happens once in the tested ISBI document: 6427 marked pixels for 6428
  detections.)
- **ISBI.** A detection whose t is not the number of a frame file raises with the frames the document covers and
  the numbers the files have: bind all frames of the document's sequence. A position that rounds off the frame
  is not marked (a simulated particle may leave the field; none does in the tested document, whose positions
  span 0.08..510.99 on 512 pixels).
- **TrackMate.** A t at or past the number of frame files raises. The positions are lengths in `spaceUnits`, and
  count pixels only where the frames state no calibration. ImageJ, in which TrackMate runs, takes a TIFF's pixel
  as 1 / resolution and its unit from the header's ResolutionUnit: the plain TIFFs (1/1, no unit) give
  `spaceUnits=" "`, and the OME-TIFFs (0/1000 per centimetre, which ImageJ reads as no resolution, a pixel of 1)
  give `spaceUnits="cm"` with positions 0..511 on 512 pixels. So the snippet reads the first frame's XResolution
  and YResolution, and a document on frames whose resolution is neither 1 nor 0 raises: its positions would be
  lengths. A position off the frame raises too (TrackMate finds its spots on pixels), with the spans of x and y.
- `z` must be 0 on every detection (a 2D series); any other value raises.
- A read of the label costs no bytes: `access` is `plane`.

## Measured on the tested dataset

Raw at the marked pixels against the frame's mean, with the detections of the frame the snippet assigns (t+0) and
of its neighbours:

| sequence, document | file | frame mean | t-1 | **t+0** | t+1 |
|---|---|---|---|---|---|
| REAL/CCR5/test, `_Tracks.xml` (t 0..49, files 51..100) | frame0051 | 9.2 | none | **78.5** | 64.8 |
| | frame0075 | 9.2 | 63.7 | **82.2** | 65.1 |
| | frame0100 | 8.9 | 61.2 | **75.5** | none |
| REAL/EB1/train, `_Tracks.xml` (t 0..33, files 29..62) | frame0029 | 40.8 | none | **184.5** | 109.4 |
| | frame0062 | 37.5 | 101.4 | **162.0** | none |
| REAL/LYSOSOME/test, `_Tracks.xml` (t 0..18, files 20..38) | image_020 | 2.9 | none | **93.3** | 71.3 |
| | image_038 | 2.4 | 61.8 | **84.0** | none |
| SIMULATED-test MICROTUBULE low, `MICROTUBULE snr 7 density low.xml` | t000 | 16.7 | none | **63.7** | 15.9 |
| | t050 | 16.8 | 47.2 | **64.3** | 17.6 |
| | t099 | 16.8 | 47.7 | **62.1** | none |
| SIMULATED-test MICROTUBULE low, `_Tracks.xml` (`spaceUnits="cm"`) | t000 | 16.7 | none | **61.3** | 22.5 |
| | t050 | 16.8 | 40.2 | **65.9** | 26.5 |

- In the three REAL folders, whose numbers start at 51, 29 and 20, the first file carries the detections of t 0
  and the last those of the document's last t (there is no later one): TrackMate's t counts from the folder's
  first frame. Real particles move little from frame to frame, so the
  neighbours' marks are still bright; the simulated microtubule tips move, and the next frame's marks lie on
  background.
- The pixel's centre is at its index: the intensity centroid of the spot under a detection (7 x 7 pixels about
  it, mean over a frame's detections) lies -0.02 to +0.17 pixel from the ISBI position and -0.03 to +0.23 from
  TrackMate's, on the 18 frames measured; a position counted from the pixel's corner would show -0.5. Rounding
  the ISBI positions to the nearest pixel is brighter than rounding them down (63.7 against 61.6 on t000).
- x is the column and y the row: transposed, the marks lie on background (11.1 to 17.7).

Read on real data: the four folders of the example binding (smoke), and the five documents and 18 frames
behind the table (each frame read through the snippet equals the file decoded by tifffile, and each label
frame the document's detections of that frame). The other folders, and the 2000-frame folders of `SIMULATED-train.zip` among them, were listed
(their names follow the same patterns) and not read.

## Limits

- One sequence per array; the snippet does not join folders (CCR5/train is frame0001..0050 and CCR5/test
  frame0051..0100 of one numbering, bound as two arrays, each with its own `_Tracks.xml`).
- Tracks of a volume (z other than 0), TrackMate documents on calibrated frames, and TrackMate's full session XML
  (`<TrackMate>` with `<Model>`, read by other snippets) are refused.
- The label gives points, not the links between them beyond the shared id, and not the particles' extent.
- The track document is read whole at open, each time an array is opened.
