# trackmate-tracks-xml-zip-tiff-movie-points-i1585

A label: **TrackMate's simple track export** (`<Tracks>` of `<particle>` of `<detection t x y z/>`), a plain file
or a zip member, as ONE `tyx` uint32 array of **instance points on the grid of the movie it was made on**, which
is one ImageJ TIFF stack whose pages are the frames, a plain file or a zip member.

Written for `zenodo-4959169-epithelia-phase-trackmate-tracks` (Zenodo 4959169, nuclei of epithelial tissues
tracked over time): the movies are deflated members of one zip per cell line
(`MDAMB231_Timelapse_Data.zip::independent_tiffs/01.tif`, 776 MB to 5.9 GB each) and the tracks deflated members
of another (`MDAMB231_XMLs.zip::XMLs/01_Tracks.xml`, 6 to 40 MB each). The raw is read by
`tiff-movie-zip-member-i1275` with `axes: tyx`; this snippet reads the label only. The two readers of this
`<Tracks>` document in the catalog take a file per frame (`tiff-frame-files-track-xml-points-i1273`) or a
MetaMorph `.stk` and plain files (`stk-stream-trackmate-tracks-points-i1420`).

**urls: the track `.xml` and the movie `.tif`, in either order**, told apart by their first bytes (a TIFF's
`II*\0`, `MM\0*`), not by their names. One array per movie. No url is a glob.

## The movie: only its header

The label needs the movie for its grid: frames, rows, columns, pixel size. Of the TIFF the first IFD and the
ImageJ description are read, no other IFD and no pixel:

- a plain file or a stored zip member by range;
- **a deflated zip member inflated in place**: the zip's directory gives the member's place, and its deflate
  stream is inflated forwards from its first byte as far as the header reaches (15 kB of the 776 MB movie; at
  most 16 MiB are kept, and a header that asks for more is refused). The member is never staged. Opening the
  tested label fetched 2.4 MB (the directories of the two zips and the first blocks of the two members);
- only where a server takes no Range requests at all is the file staged whole (`io.fetch`).

**Frames = the stack's `images`.** The movie must be an ImageJ stack of one channel with one page axis:
`images=N` with `frames=N`, or with `slices=N` where it was saved as a stack, N > 1. The tested movies say
`images=97 slices=97` and no `frames`. That their pages are time points this reader takes from the track
document, which is the thing it reads: its detections are counted along `t` (`timeUnits="frame"`), every `z` is
0, and `t` runs over the pages (0..96 on 97 pages; the record adds that the TIFF's slice labels read
`t001xy01c2.tif`, `t002...`). A
document whose `t` goes beyond the pages, or that has a `z`, is refused. The page order is the frame order, the
same one `tiff-movie-zip-member-i1275` presents with `axes: tyx`: frame i of the label is page i of the raw.

Refused at open, with what the header says: a TIFF without ImageJ's description (its frames could only be
counted by reading every IFD, which for a deflated member is the whole file), a hyperstack of several channels
or of slices and frames, a single image, RGB pages, an uncompressed stack whose `images` pages would end beyond
the file.

**Pixel size** is ImageJ's: `unit` with `XResolution`/`YResolution`, where the unit is one of length. The tested
movies carry no resolution tags and no unit: `voxel_size_nm` is `None`, as the raw's.

## The tracks

```xml
<Tracks nTracks="1556" spaceUnits="pixel" frameInterval="1.0" timeUnits="frame" generationDateTime="..." from="TrackMate v6.0.1">
  <particle nSpots="166">
    <detection t="0" x="42.89539080332049" y="1640.055943533835" z="0.0" />
    ...
```

**Frame i holds the detections with `t == i`, each marking one pixel with its particle's number**; every other
pixel is 0.

- **`t` is the 0-based page of the movie.** Checked on the pixels (below): the raw under the marks of label
  frame t is brightest in raw frame t, not t - 1 or t + 1.
- **The pixel: column `floor(x + 0.5)`, row `floor(y + 0.5)`.** `x` runs along the row, `y` down the frame, and a
  pixel's centre is at its index (TrackMate's convention), so the nearest pixel is the position rounded, a half
  going up. Checked on the pixels: the intensity centroid around a detection is within 0.03 pixel of it on
  average along either axis, and with x and y exchanged the marks sit on the frame's mean.
- **The number is the 1-based place of the `<particle>` in the document**, the same on every frame of the track.
- **One number a pixel.** Where several particles are nearest one pixel of one frame, the one that comes first
  in the document keeps it and the others are not marked there. The tested document has 17 such detections of
  150,596; the 66 documents of the record 547 of 17,402,388.
- A detection marks one pixel: the document gives a position and no extent.
- `nTracks`, `nSpots`, `frameInterval`, `timeUnits` and `from` are not used. (`nSpots` is not the number of
  detections in the MDA-MB-231 documents: 166 against 97.)

The document has no index of its frames: it is fetched whole with `io.fetch` (3.4 MB for the tested one)
and parsed at the first read, then held, so a plane of the label costs no further bytes: `access` is `plane`.

Refused at the first read, with what the document holds: a root other than `<Tracks>` (a full `<TrackMate>`
document is another snippet's), XML that is not well-formed, no detection, `spaceUnits` other than `pixel`
(`pixels`, `px`), a detection without numbers, a `t` that is not a whole number from 0 or lies beyond the
movie's pages, a `z` other than 0, a position outside the frame.

Refused at open: **a document named for another movie.** Where the document's name holds `_Tracks`, what
stands before it must be the movie's name without its extension (`01_Tracks.xml`, `01_Tracks_BAD.xml` with
`01.tif`). All movies of one cell line have one shape, so a wrong pair would pass every check of shapes.

## `origin`, and tracks made on a crop

A track document does not say which image it was made on. This reader takes its positions as pixels of the
movie, which holds for the MDA-MB-231 documents of the record (their positions span 0..1999 of the 2000 pixels,
and they sit on the nuclei).

It does not hold for the record's HUVEC documents: their positions span exactly 0..1299 along x and y on movies
of 2560 x 2560 and 4606 x 4606. They were made on a 1300 x 1300 crop and count from its corner. Read as movie
pixels they would pass every check and mark the wrong cells. So, **unless `origin` is given, a document is
refused whose detections start at the frame's left (or top) edge and leave more than a quarter of the frame
empty on the right (or at the bottom)**: precisely, with `left`, `right` the empty columns on either side of all
detections, `right > columns / 4 and left < right / 4`, and the same for rows. The error gives the extents.

`origin: [row, column]` is the pixel of the movie at which the document's `x=0, y=0` lies; the marks are moved
by it, and positions that then fall outside the frame are refused. `[0, 0]` says that the positions are pixels
of the whole movie although they look like a crop's. **How it is chosen:** from what the dataset's own documents
say of the region that was tracked. Neither the track document nor the TIFF states it, so the snippet cannot
offer a value, and no tool that reads headers can. For this record the files do not state it: see the
measurements below, which are for a person to confirm before any HUVEC pair is bound.

## What was checked on the data

- **All 66 track documents** of the record were read (387 MB): root `<Tracks>`, `spaceUnits="pixel"`,
  `timeUnits="frame"`, TrackMate v6.0.0 or v6.0.1 in every one; 17,402,388 detections; every `t` whole, every
  `z` 0, no particle twice in a frame; 547 detections on a pixel another particle has in that frame.

  | zip | documents | particles a document | detections | t | x, y |
  |---|---|---|---|---|---|
  | `MDAMB231_XMLs.zip` | 17 | 1,402 to 1,556 | 2,426,102 | 0..96 | 0..1999 |
  | `HUVEC_XMLs.zip` | 18 | 537 to 1,237 | 2,609,740 | 0..139 | 0..1299 |
  | `MDCK_Bulk_XMLs.zip` | 15 | 9,140 to 10,158 | 7,068,325 | 0..48 | 965..4660, 986..4745 |
  | `MDCK_Edge_XMLs.zip` | 16 | 4,898 to 7,495 | 5,298,221 | 0..48 | 123..5484, 147..5485 |

- **The 47 movies** by the zips' directories: 17 MDA-MB-231 of 776,015,246 bytes (97 pages of 2000 x 2000
  uint16), 23 HUVEC of 1,835,030,233 (140 of 2560 x 2560) and one of 5,940,270,802 (140 of 4606 x 4606, over
  4 GB), 6 MDCK of 3.1 GB (49 of 5632 x 5632). Opened through this snippet: MDA-MB-231 01, HUVEC 01 and 03,
  MDCK 01, each with the shape `tiff-movie-zip-member-i1275` gives.
- **MDA-MB-231 01, on the pixels** (raw frames 0, 1, 2 and 6 through `tiff-movie-zip-member-i1275`): the raw
  under the marks of label frame t is 3132, 3121, 3054 and 2890 in raw frame t, against 2381 to 2574 in frames
  t - 1 and t + 1 and a frame mean of 979 to 1016; with x and y exchanged 1005 to 1043, the frame mean; under
  the marks of `02_Tracks.xml` 973 to 1022, the frame mean. The intensity centroid in a 9 x 9 window around
  each detection lies (-0.02, +0.03) pixel from it on average.
- All 97 planes of the tested label equal a rendering made independently of the snippet (a regular expression
  over the document and a loop), and so do 200 random boxes with steps.
- Hand-built files (ImageJ stacks written by tifffile with `frames=N` and `slices=N`, both byte orders, a unit;
  documents as plain files, deflated and stored members) read equal to a reference, and each refusal above was
  raised on a file built for it. No movie was fetched whole.

**Measured, not stated by any file, for a person to confirm** (the detections of one frame cross-correlated
with that frame of the raw; the peak against the next best place):

- HUVEC `03_Tracks.xml` on `03.tif`, frame 3: the document's (0, 0) lies at row 624, column 625 of the movie
  (106 above the frame mean, against 22). With `origin: [625, 625]` the label opens.
- HUVEC `01_Tracks.xml` on `01.tif` (4606 x 4606), frame 0: row 1650, column 1613 (127 against 33). The crop is
  near the centre of the frame and not at the same place in every movie.
- MDCK `short_bulk_XMLs/01_Tracks.xml` on `01.tif`, frame 0: its positions fit the nuclei 48 rows up and 24
  columns right of where they are written (512 against 291; 79 at no shift, where another tissue's document
  gives 82). `short_edge_XMLs/01_Tracks_BAD.xml` on the same frame has its best fit at no shift, without a
  sharp peak (500 against 494).

## Limits

- **Only the MDA-MB-231 pairs of the record are shown to be on the movie's grid.** HUVEC documents are refused
  without `origin`, and no file states it. The MDCK documents pass the checks of this reader (their positions
  are spread about the frame's centre), and the one bulk pair measured is 48 and 24 pixels off its movie at
  frame 0: an MDCK pair is not to be bound on the strength of this snippet opening it. MDCK has 15 bulk and 16
  edge documents for 6 movies, and whether document NN is of movie NN there was checked for 01 only.
- The name check compares the number before `_Tracks` with the movie's name, not the cell line: a document of
  another zip with the same number is refused only where its `t` or positions do not fit (an MDA-MB-231 document
  opens on a HUVEC movie). The binding pairs `<cell>_XMLs.zip` with `<cell>_Timelapse_Data.zip`.
- One movie and one document per array; an ImageJ stack only; the document at most 512 MiB.
- The label marks single pixels; it does not draw the nucleus. Particles that share a pixel in a frame lose
  all but the first there.
- Whether the tracks are raw TrackMate output the files do not say (every track of the MDA-MB-231 documents has
  a detection on nearly every frame, some at whole-number positions on the frame's border); the positions are
  taken as written.
