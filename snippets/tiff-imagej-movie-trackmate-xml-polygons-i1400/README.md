# tiff-imagej-movie-trackmate-xml-polygons-i1400

A raw and its label, each **one array with a t axis** (SPEC §2: a time series is one array).

- **Raw** (`urls`: one file): a single-channel ImageJ TIFF movie, one uncompressed page per frame, as `tyx` with
  every frame.
- **Label** (`urls`: one TrackMate XML, alone or with the movie it was made on, in any order): the spot outlines of
  a TrackMate 7 document of a 2D time lapse as `tyx` instance labels (uint32) on the movie's grid.

Written for the time lapses of BioStudies S-BIAD4067 (snowflake yeast in soft agar: 129 movies of 154 to 181
frames, 95 MB to 1.35 GB, each with a `<stem>_corrected.xml`), where the catalog read one time point of each
(`tiff-zip-member-timepoint`, `trackmate-xml-spot-polygons-frame-i1017`) or the frames as z planes
(`tiff-timelapse-stacks-http-glob-i938`). For a record with time this snippet takes the place of the first two;
it does not replace them (`supersedes: null`): their bindings stay, and i1017 remains the reader of a one-frame
document as `yx`.

The files are told apart by their first bytes, not their names: a TIFF magic number is the movie, a `<` the
document. Of two urls the one named `.tif`/`.tiff` is looked at first, and when it is the movie the other is taken
as the document without being touched at open.

## Raw: the movie

- **Order of the frames: frame i is page i of the file**, the order the frames were taken in. The file must say
  that its pages are frames: an ImageJ header with `frames=N` for its N pages (the tested files: `images=154
  frames=154 finterval=300`), or page labels that number the times as ImageJ's Bio-Formats importer writes them
  (`t:1/181 - timelapse_12jan2023.nd2 (series 24)`), increasing through the file. Labels that go down, or that
  number channels or z planes, are refused. A stack that says neither (ImageJ `slices=N`, or no ImageJ header)
  raises with what its header and labels say, until the binding sets `pages_are_frames: true`.
- **Read by range, never whole.** Open reads the IFDs and ImageJ's metadata (2 MiB of the tested files: the first
  IFD is at the start, the others at the end); a read fetches the rows its box touches of the one page it names
  (`access: chunk`). A deflated zip member, which has no ranges, is staged whole (`access: file`).
- **Layout taken**: TIFF or BigTIFF, either byte order, one sample per pixel, 8/16/32-bit integers or 32/64-bit
  floats, uncompressed strips that follow one another, all pages of one size and type. Also the stack past 4 GB
  that ImageJ writes behind a single IFD (`images=N`, the images one after another). Refused, with what the file
  is: compressed or tiled pages, several samples, an ImageJ hyperstack with channels or with slices and frames,
  IFDs spread through the file, a file cut short.
- **dtype** is the file's, in native byte order (the tested files are big-endian uint16).
- **voxel_size_nm** from the ImageJ `unit` and X/YResolution (146.699 nm in the tested files); `None` for a file
  without a unit of length or with one pixel per unit. Time has no entry (`finterval` is not used).

## Label: the TrackMate document

The document is `<TrackMate>` with `<Model spatialunits>` holding `<AllSpots>` (one `<SpotsInFrame frame="t">` of
`<Spot ID POSITION_X POSITION_Y FRAME VISIBILITY RADIUS ROI_N_POINTS>x0 y0 x1 y1 ...</Spot>` per frame),
`<AllTracks>` (`<Track TRACK_ID>` of `<Edge SPOT_SOURCE_ID SPOT_TARGET_ID>`) and `<FilteredTracks>`, and
`<Settings><ImageData width height nslices="1" nframes pixelwidth pixelheight>`.

- **Frames: frame t of the label is `<SpotsInFrame frame="t">`, which is page t of the movie**, both from 0.
  That is what the document says (TrackMate numbers the frames of the image it ran on from 0; its log gives
  `T = 0 - 153` for the 154 pages) and what the pixels say: see *Checked* below. The label has `nframes` frames;
  **a frame without spots is all background**, as is one whose spots are not among those painted.
- **Grid**: with the movie in the urls the label has the movie's shape and pixel size, and the document's
  `nframes`, `height` and `width` must equal it. Without the movie the shape is ImageData's and the pixel size
  `pixelwidth`/`pixelheight` in the Model's `spatialunits`.
- **Outline to pixels** (the rule of `trackmate-xml-spot-polygons-frame-i1017`): a vertex is at column
  `(POSITION_X + xi) / pixelwidth`, row `(POSITION_Y + yi) / pixelheight`, a whole number being the centre of a
  pixel. A pixel is a spot's when its centre is inside the polygon by the even-odd rule, a centre exactly on an
  edge going to the polygon on its right. This is TrackMate's own count of a spot's pixels. Each pixel is decided
  alone, so a box reads as the same pixels of the whole frame.
- **Ids**: a pixel holds its spot's `ID + 1` (`ids: spot`, the default), or the `TRACK_ID + 1` of the spot's
  track (`ids: track`); 0 is background. Of two spots that cover one pixel the lower number stays. uint32
  always, so that one type serves every document.
- **Cost**: the document is fetched whole with `io.fetch` and parsed as a stream, once per process (1.4 to 20 MB
  in the tested deposit). With the movie in the urls that happens at the **first read**, not at open, so opening
  a binding of many movies fetches no document; the errors below that come from the document are then raised by
  the first read, which `harness smoke` makes. Without the movie it happens at open. Painting costs no bytes
  (`access: plane`).

## Params and how each is chosen

No param needs `harness describe`: each one that does not fit raises with what the file offers.

| param | when | chosen from |
|---|---|---|
| `pages_are_frames: true` | a stack that does not say its pages are frames | the open error gives the ImageJ header (`images`, `slices`, `frames`) and the first and last page labels; set it only where the record says the stack is a time-lapse. On a label bound with its movie as on the raw |
| `ids: spot` / `track` | label | `spot` (default) gives every outline of a frame its own number. `track` gives a cell one number through time, but the daughters of a division keep their mother's TRACK_ID, so one number can be several cells of a frame (the tested t400_9 document has 2 tracks for a whole cluster). `track` needs `spots: tracked` or `filtered` |
| `spots: visible` / `tracked` / `filtered` | label | `visible` (default): VISIBILITY 1; `tracked`: on an edge of a track; `filtered`: of a track in `<FilteredTracks>`. An error that concerns the spots ends with the document's counts: spots, tracks, filtered tracks, and per choice how many spots it paints, how many of them have no outline, and their frames |
| `no_outline: disc` / `skip` | label, when the document has spots without an outline | see below; left out, such a document raises and counts them |

**Spots without an outline.** A spot of a mask detector (Cellpose, StarDist, a label image) carries its outline.
A spot added by hand in TrackMate (QUALITY -1), or one of a LoG or DoG detector, has none: no `ROI_N_POINTS`, no
text, only a centre and a `RADIUS`. The hand-corrected documents of the tested deposit hold both (122 of 1845
spots in one, 161 of 2520 in the other, all on tracks). The snippet does not guess what they are: when the spots
to be painted include any, it raises with how many, their frames, how many are on a track and the range of their
RADIUS, and the binding answers with `no_outline`:

- `disc`: each is painted as the disc of its RADIUS about its POSITION, the pixels whose centre is no farther
  than RADIUS from it, which is how TrackMate draws such a spot. It is a rough shape, not an outline. (TrackMate
  measures such a spot over a disc of the radius rounded to whole pixels, so its own pixel count for it is a
  little larger: 177 against 136 painted for a radius of 6.9 pixels.)
- `skip`: they are not painted and the label holds the outlined spots only.

An outline that is malformed (an odd number of words, a count that is not ROI_N_POINTS, fewer than three
vertices, a spot whose FRAME is not its `<SpotsInFrame>`'s) is never guessed at: it raises.

## Checked on the tested files

Frame t of the document against page t of the movie, and the fill rule, on the pixels. TrackMate stores for
every spot the sum and the mean of the pixels it found inside it (`TOTAL_INTENSITY_CH1`, `MEAN_INTENSITY_CH1`;
their quotient is its pixel count). Filling each outline alone by the rule above:

| movie | outlined spots | same pixel count and exactly the same sum on page t | on page t - 1 | on page t + 1 |
|---|---|---|---|---|
| `PA_t400/2023jan13_pa2_t400_9.tif`, all 154 frames | 1723 | 1722 | 0 | 0 |
| `Grande_ancestor/2022nov22_grande_6_cropped.tif`, every tenth frame | 236 | 234 | 0 | 0 |

The three others differ by one pixel. In the painted label a spot can hold fewer pixels than its own outline,
where touching cells' outlines overlap and the lower number stays (452 of the 1723 spots of t400_9, most by one
pixel). Frame 100 of t400_9 has 16 ids (label values 23623..23965) on 6.05 % of its pixels.

## Limits

- One movie is one array; nothing is joined across files. A hyperstack with channels or z is not this reader's.
- The label is as sparse as the document: in the tested deposit only the tracked cells of a cluster have spots,
  so background means "no spot here", not "no cell".
- The document names the image it was made on (`<ImageData filename>`), but the name is not checked: in the
  tested deposit it differs from the deposited file's (`..._t200_9.tif` inside `..._t400_9_corrected.xml`). The
  pairing is the binding's; the snippet checks the grid.
- A document of a z-stack (`nslices` > 1), a document with a DOCTYPE, and a document whose spots lie outside its
  own grid or in frames past `nframes` are refused.
- The document's lineage (which spot follows which) is not in the label: with `ids: spot` the edges of spot
  `k - 1` in the XML give the lineage of label id `k`.
