# stk-stream-trackmate-tracks-points-i1420

A **MetaMorph STK stream** as ONE array with a t axis (`tyx`), read by range, and the **tracks TrackMate
exported for it** as instance points on the same `tyx` grid.

Written for `s-biad2419-klf4-locus-single-locus-tracking` (BioImage Archive S-BIAD2419, chromatin dynamics of
the mouse Klf4 locus): 1,031 stream acquisitions `Stream_acquisitions/<stem>.stk` (1,000 frames of 512 x 512
uint16 at 100 ms, 525.7 MB each) and, for each, `Tracks/<stem>_Tracks.Gauss.xml`, the track of the labelled
locus. The TIFF readers of the catalog see one page in an STK or present one time point of it; this one
presents the whole series.

No params. **The urls decide what is read**, and the files are told apart by their first bytes (a TIFF's
`II*\0`), not by their names:

| urls | array |
|---|---|
| one `.stk` | the raw, `tyx`, the file's dtype, `access: chunk` |
| one track `.xml` and the `.stk` it was made on, in either order | the label, `tyx` uint32, on the stream's grid, `access: plane` |

One array per acquisition. A label takes the `.stk` only for its grid (frames, rows, columns, pixel size): of
it the header is read, no pixels. No url is a glob.

## The stream (`.stk`)

An STK is a classic TIFF with **one IFD**, which describes the first plane, and MetaMorph's private UIC tags.
`UIC2Tag` (33629) has one entry per plane, and the planes lie one after another: plane p is the first plane's
run of bytes p plane lengths further on (MetaMorph's rule: `StripOffsets[i] + p * (end of the last strip -
StripOffsets[0])`). In the tested files the planes start at byte 8 and the IFD and all tag data follow them,
in the last 1.4 MB of the file.

**Frame i is plane i of the file.** That the planes are the frames of one time series, in the order they were
taken, is read from the file at open and not assumed:

- `UIC2Tag` gives every plane a z distance and the date and time it was created. The z distance must be 0 for
  every plane and the creation times must never go back and must advance from the first plane to the last. The
  tested files: z distance 0, planes created 100 or 101 ms apart, 100,582 or 100,583 ms from plane 0 to plane
  999.
- `UIC3Tag` (33630), where present, must give every plane the same wavelength.
- A z stack (z distances other than 0), a wavelength set, planes out of order, a single plane and a stack whose
  planes all have one creation time are refused, with what the tags say in the message. There is no param to
  overrule the file: such a stack is another snippet's.

tifffile reads the same in the record's sample (`series[0]`: kind `stk`, axes `TYX`, shape (1000, 512, 512)),
from the same tags; the snippet reads the tags itself and needs neither tifffile nor `harness describe`.

What is taken and what is refused, each with a message that says what the file has:

- classic TIFF, either byte order (MetaMorph writes little-endian; the tested files are); values are returned
  in native byte order, otherwise as stored;
- uncompressed planes (compression 1, no predictor) of one sample, photometric 1 (0 is black), 8/16/32-bit
  integers or 32-bit floats, stored in strips that lie one after another (the tested files: 64 strips of 8
  rows);
- a TIFF without `UIC2Tag` is not an STK and is refused with the tags its first IFD has; a file whose planes
  would end beyond its length is refused as cut short;
- further IFDs, if a file had any, are not read: the stack is what the first IFD and `UIC2Tag` describe.

**Pixel size** comes from `UIC1Tag` (33628): `XCalibration` and `YCalibration` in `CalibrationUnits`, where
`SpatialCalibration` is on and the unit is one of length (nm, um, micron, mm). The tested files state 649/10000
um, so `voxel_size_nm` is `{y: 64.9, x: 64.9}`. (The record gives 67 nm, from the study's text; the snippet
reports what the file states.) A stack that is not calibrated, or calibrated in pixels, has `None`.

**What a read costs.** Open reads the first bytes, the IFD and the three UIC tags: in the tested files the
first 1 MiB block and the last 1.4 MB, 2.44 MB. A read of a box seeks to its first row in its
plane and reads the rows down to its last, nothing of another plane: `access` is `chunk`. The 525 MB file is
never fetched whole. A file that cannot be read by range (a deflated zip member) is refused.

## The tracks (`_Tracks.Gauss.xml`)

TrackMate's *Export tracks to XML file*, not a full TrackMate document:

```xml
<Tracks nTracks="1" spaceUnits="pixel" frameInterval="1.0" timeUnits="frame" from="TrackMate v7.13.2">
  <particle nSpots="967">
    <detection t="0" x="368.11565828983987" y="218.54897822101137" z="0.0" />
    ...
```

The label is `tyx` uint32 with the stream's shape. **Frame i holds the detections with `t == i`, each marking
one pixel with its particle's number**; every other pixel is 0, and a frame without a detection is empty.

- **Frame order and pairing of frames: `t` is the 0-based plane of the stream.** TrackMate's export writes the
  frame index as `t` whatever `frameInterval` and `timeUnits` are. Checked on the pixels of four acquisitions
  (below): the spot's centroid in plane `t` is nearest the detection of that `t`, and not of `t - 1` or `t + 1`.
- **The pixel: column `floor(x + 0.5)`, row `floor(y + 0.5)`**: `x` runs along the row (the column), `y` down
  the frame, and a pixel's centre is at its index (TrackMate's convention), so the nearest pixel is the position
  rounded, a half going up. Checked on the pixels: the centroid of the spot is within 0.13 pixel of the
  positions on average along either axis, not half a pixel off, and the raw under the marks is brighter with x
  as the column than with x as the row.
- **The number is the 1-based place of the `<particle>` in the document.** A file has 1 to 7 particles in this
  dataset (654 of the 1,031 have one). Where there are several (377 documents) they follow one another in time
  and share no frame (for example t 0..339, 431..491, 521..576, ...): a track that broke has a number per
  piece. The numbers are what the document offers; nothing in it says which pieces are one locus.
- A detection marks one pixel: the document gives a position and no extent. Two detections of one particle in
  one frame would both be marked.
- `nTracks`, `nSpots`, `frameInterval`, `timeUnits` and `from` are not used; `z` must be 0.

Refused at the first read, where the document is read, with what it holds:

- a root element other than `<Tracks>` (a full `<TrackMate>` document is another snippet's), XML that is not
  well-formed, a document without a detection;
- `spaceUnits` other than `pixel` (`pixels`, `px`): positions in a unit of length would have to be divided by a
  pixel size the document does not state;
- a `t` that is not a whole number from 0, a `t` beyond the stream's last plane, a position outside the frame, a
  `z` other than 0: the document is of another stream, or of a volume;
- two particles on one pixel of one frame: a pixel holds one number. (None of the 1,031 documents has any of
  these.)

Refused at open: **a document named for another acquisition than the stream.** All streams of this dataset
have one shape, so a label paired with the wrong stream would pass every check of shapes. The names pair them:
where the document's name holds `_Tracks`, what stands before the last `_Tracks` must be the `.stk`'s name
without its extension (`<stem>_Tracks.Gauss.xml` with `<stem>.stk`; `..._41B_Tracks.Gauss.xml` is not of
`..._41.stk`). A document whose name holds no `_Tracks` is not checked.

`access` is `plane`: the document (78 kB, at most 64 MiB) is read whole at the first read, as it has no index
of its frames, and held, so a plane of the label costs no further bytes.

## What was checked on the data

- All 1,031 track documents were read (72.8 MB): root `<Tracks>`, `spaceUnits="pixel"`, `timeUnits="frame"`,
  `frameInterval="1.0"`, TrackMate v7.13.2 in every one; 908,091 detections, 101 to 1,000 per file; t
  0..999, x 29.8..490.8, y 26.6..485.6, z 0; no detection outside the frame, no two particles on one pixel of
  one frame, no particle twice in a frame; `nTracks` and `nSpots` are the counts. The two folders hold the same
  1,031 stems.
- 12 streams across the name patterns were opened (two file lengths, 525,684,313 and 525,689,313 bytes):
  each 1,000 planes of 512 x 512 uint16 from byte 8, 64.9 nm, z distance 0, creation times advancing by 100 or
  101 ms. tifffile reads the same in the sample's header.
- On four acquisitions (`DCONC7_040824_30G_100ms_01`, `R23G9_070924_30G_100ms_20` with 7 particles,
  `EpiLCs_R23G9_160924_30G_100ms_24` of the longer kind, `EpiLCs_SE2C8_190824_30G_100ms_41B`), 30 to 60
  frames each: the intensity centroid of the spot in plane t + k against the detection of t has its smallest
  rms distance at k = 0 (0.35, 1.05, 0.32, 0.53 pixel, against 0.68 to 1.69 at k = +-1), with a mean offset
  below 0.13 pixel along either axis; the raw under the marks is 2590, 2354, 2286 and 3632 (frame means 2343,
  2004, 1620, 2260), and 1762, 2099, 1385 and 2476 with x and y exchanged.
- A hand-built STK (little- and big-endian, uint8 and uint16) reads equal to tifffile where tifffile reads it
  (little-endian), box by box.

## Limits

- One `.stk` per array, one track document per label; no globs, no zip members that are deflated.
- An STK over 4 GB, one with compressed planes or one whose IFD lists the strips of every plane is not read.
- The label marks single pixels; it does not draw the spot. The positions are Gaussian-refined (the files'
  name); the snippet takes them as written.
- Whether a track is a manual or an automatic annotation the files do not say (`from="TrackMate v7.13.2"`); the
  binding's `label_key` is the match's choice.
