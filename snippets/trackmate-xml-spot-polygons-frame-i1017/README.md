# trackmate-xml-spot-polygons-frame-i1017

A label only. It reads the spots of **one frame of a TrackMate XML** written by TrackMate itself for a 2D time
lapse, and fills each spot's outline on the grid of the image the document was made on. The array is `yx`; a pixel
inside a spot's polygon holds the spot's ID + 1 (or the TRACK_ID + 1 of its track), every other pixel 0.

Written for issue 1017, `figshare-31634557-hek293-fucci-timelapse-tracks`: one time lapse of FUCCI HEK293 cells,
`correctedcells.tif` (an ImageJ hyperstack, 96 time points x 3 channels x 377 x 437, `uint16`), and
`correctedcells.xml` (21.9 MB, TrackMate 7.13.2): Cellpose outlines of the cells in every frame, linked into tracks.
No snippet read a TrackMate XML with outlines: `organoidtracker-trackmate-xml-points-tiff-stack-i914` reads
OrganoidTracker's export (points, 3D) and `tiff-movie-frame-track-table-i739` a track table.

## What it reads

- **URLs.** The TrackMate XML and, optionally, the TIFF it was made on, in any order, told apart by their first
  bytes (a TIFF magic number, or `<`). **Bind the TIFF with the url the raw is bound with**: only its header is
  read, to check that the document is of the raw's grid (tifffile's first series must end in `ImageData`'s rows
  and columns and, where the document has several frames, have an axis of that many). Without the TIFF the grid
  is `ImageData`'s alone. A zip member is read like a plain url; a glob url is expanded. Any other set of files
  raises, showing how each url starts.
- **The document.** `<TrackMate>` holding

  | element | read as |
  |---|---|
  | `<Settings><ImageData width height nslices nframes pixelwidth pixelheight>` | the grid: `height` rows, `width` columns, `nframes` frames; `nslices` must be 1 |
  | `<Model spatialunits>` | the unit of `pixelwidth` and `pixelheight`, for the voxel size |
  | `<Model><AllSpots><SpotsInFrame frame="t">` | the spots of frame t, counted from 0 |
  | `<Spot ID POSITION_X POSITION_Y VISIBILITY ROI_N_POINTS>x0 y0 x1 y1 ...</Spot>` | one spot: its number, its position, whether the document's spot filters keep it, and its polygon, `ROI_N_POINTS` vertices relative to the position |
  | `<Model><AllTracks><Track TRACK_ID><Edge SPOT_SOURCE_ID SPOT_TARGET_ID>` | the track a spot is of: a spot on an edge of a track is of that track |
  | `<Model><FilteredTracks><TrackID TRACK_ID>` | the tracks that pass the document's track filters |

  It is parsed as a stream; the outlines of the one frame are kept, of the other spots their ID, frame and
  visibility. The other spot features (intensities, `RADIUS`, `QUALITY`, the fitted ellipse), `<Log>`,
  `<GUIState>` and `<DisplaySettings>` are not used. A DOCTYPE, another root, or a document without `<Model>`,
  `<ImageData>` or `<SpotsInFrame>` raises with what was found.
- **Where an outline lies.** A vertex is at

  ```
  x = (POSITION_X + xi) / pixelwidth      y = (POSITION_Y + yi) / pixelheight
  ```

  in pixels, where a whole number is the **centre** of a pixel: column x, row y from the first stored row. That is
  TrackMate's count; a contour that runs along pixel borders therefore has vertices at halves (every vertex of
  this document is at a `.5`). A pixel belongs to a spot when its centre is inside the polygon by the even-odd
  rule; a centre exactly on an edge belongs to the polygon on its right, so of two polygons that share an edge
  exactly one has the pixel. This is how TrackMate itself counts a spot's pixels (measured below), so a filled
  outline has the area TrackMate reports. Outlines are cut at the grid's edges (42 spots of this document reach up
  to a pixel beyond it).
- **Values.** With `ids: spot` (the default) a pixel holds its spot's `ID` + 1; with `ids: track` the `TRACK_ID`
  + 1 of the spot's track. The + 1 keeps the background 0 for a document whose numbers start at 0 (TRACK_IDs
  do). Where two outlines of a frame cover one pixel, the lower number stays (about 0.09 % of the labelled pixels
  in the 20 frames counted: TrackMate simplifies the contours, so neighbours can overlap by a sliver). Each pixel is decided alone, so a region reads as the same pixels of the whole array.
- **Shape, dtype, voxel size.** `yx`, `ImageData`'s `height` x `width`. `uint16` while the highest number of the
  whole document + 1 fits, `uint32` above, so every frame of a document has one dtype. `voxel_size_nm` is
  `pixelheight` and `pixelwidth` in the Model's `spatialunits` when that is nm, µm (`um`, `micron`) or mm, else
  `None`; this document says `pixel`, so `None`.
- **Access and cost.** `plane`, and a read costs no bytes: `open_array` reads the XML whole (by range in 1 MiB
  blocks, or staged with `io.fetch` when ranges will not do) and the TIFF's header. `harness smoke` on the example
  binding fetched 23,536,184 bytes: the XML once (21.9 MB) and the header and three frames of the TIFF. Opening
  takes about 0.2 s once the XML is cached, a plane a few milliseconds; `read` fills only the region it is asked
  for, from the outlines that reach it.

## Params, and how each is chosen

None needs `harness describe`: every choice is listed by an error of `harness smoke`.

- **`t`** (int): the 0-based frame, the `t` of the raw the label pairs with (frame t of the document is time point
  t of the image, measured below). Required when the document has more than one frame. Without it, or with a
  frame the document does not have, open raises and names the range and the frames that have spots:
  `set params.t (0..95) ... It has 252 tracks, 188 of them in <FilteredTracks>; spots 'visible' are in the frames
  0-95; ...`. A document of one frame needs none.
- **`ids`** (`spot` | `track`, default `spot`): what a pixel holds.
  - `spot`: the spot's ID + 1. Every outline of a frame has its own number, so a frame is an instance label. A
    cell has another number in the next frame; its lineage is in the document's edges (label id k is spot k - 1).
  - `track`: the TRACK_ID + 1, the same number for a cell in every frame. Choose it when the numbers must follow
    a cell through time, and know its cost: TrackMate gives the daughters of a division their mother's track, so
    after a division one number is two cells, which touch. Here 14 of the 252 tracks have two spots in one frame
    (19 divisions, 2 merges), and frame 95 has 110 tracked spots under 92 numbers. It needs `spots: tracked` or
    `filtered`, since a spot outside the tracks has no TRACK_ID; with `visible` open raises and says so.
- **`spots`** (`visible` | `tracked` | `filtered`, default `visible`): which spots of the frame are painted.
  - `visible`: every spot with `VISIBILITY` 1, the spots that pass the document's own spot filters, tracked or
    not: every cell the document shows. 7987 of the 8027 here.
  - `tracked`: only the spots of a track of `<AllTracks>` (7903).
  - `filtered`: only the spots of the tracks in `<FilteredTracks>` (7630), TrackMate's own choice of what to show
    once tracks are filtered.

  Choose by what the track filter of the document is (its `<TrackFilterCollection>`; an error of this snippet
  gives the counts of each kind in the frame). Here it is `TOTAL_DISTANCE_TRAVELED > 64.3`, which says how far a
  cell moved and not whether it is a cell. Drawn over the brightfield channel of frame 95, the 17 visible spots
  outside the filtered tracks lie on cells like the rest, many at the image's border, so the example paints them
  (`visible`). They are smaller: the median `AREA` is 465 pixels for the spots of filtered tracks, 309 for those
  of the other tracks and 248 for the visible spots in no track (74 for the spots that are not visible), so some
  may be parts of cells; only frame 95 was looked at. Where a track filter removes debris or false detections,
  `filtered` is the right choice. Spots with `VISIBILITY` 0 (40 here, rejected by the
  document's `QUALITY` and `RADIUS` filters) are never painted.

## What is refused

| the files | the error says |
|---|---|
| no `t` for a document of several frames, or a `t` beyond its frames | the range, the number of tracks, and the frames that have spots of each kind, as runs |
| a frame with no spot of the chosen `spots` (the label would be empty) | the frame's count of each kind and the frames that have them |
| `ids` or `spots` of another value, or `ids: track` with `spots: visible` | the values and what each means |
| a TIFF of another grid than `ImageData` (rows, columns, or no axis of `nframes`) | tifffile's axes and shape, `ImageData`'s numbers and its `filename` |
| a spot of the frame without an outline (LoG or DoG detector spots: a centre and a `RADIUS`) | the spot, its `ROI_N_POINTS` and text: a point, which this snippet does not draw |
| `nslices` above 1 (a z-stack, where spots are spheres) | that the document is 3D |
| an outline that lies wholly outside the grid | how many, the first one's rows and columns, and the grid |
| a spot on edges of two tracks, two `<Track>` of one id, two spots of one ID in the frame, a number that is not whole | the element and the value |
| urls that are not one XML and at most one TIFF | the count of each and how every url starts |
| another XML, a DOCTYPE, a document without `<Model>`, `<ImageData>` or spots | the root, or the elements found |

## What was measured on the files

Both files whole (116.9 MB). The document: 8027 spots in 96 frames (56 in frame 0, 114 in frame 95), IDs 2001 to
10046, every one with an outline of 10 or more vertices; 252 tracks (TRACK_ID 0 to 350) of 7651 edges, 188 of them
filtered; 7630 spots in filtered tracks, 273 in the other 64 tracks, 84 visible in no track, 40 not visible.

**Placement, against TrackMate's own numbers.** TrackMate stored for each spot the sum and the mean of the pixels
it counted in the spot, per channel (`TOTAL_INTENSITY_CH1..3`, `MEAN_INTENSITY_CH1..3`), so the pixels this snippet
gives a spot can be compared with the pixels TrackMate gave it, on the TIFF read as time point t = the spot's
frame, channels in file order:

| read as | spots whose pixel count is TrackMate's (of 8027) | spots whose three channel sums are TrackMate's (of the 7985 inside the image) |
|---|---|---|
| as this snippet reads it | **8027** | **7985** |
| the outline half a pixel right, left, down or up | | 0 each |
| x as row, y as column | | 0 |
| the channels rolled by one or by two | | 0 (of the 7817 in frames 1 to 94) |
| channels 0 and 1 exchanged | | 5 (of 7817: spots whose two sums are the same) |
| the frame before, or the frame after | | 0 (of the 7817 in frames 1 to 94) |

With a centre on an edge counted always inside, the count and the sums are TrackMate's for 543 of the 8027 spots,
and with it always outside for 460: about seven pixel centres of a spot lie exactly on its outline.

So frame t is time point t of the TIFF counted from 0 (the planes its ImageJ header calls slices), x is the column
and y the row, a whole number is a pixel centre, and the fill rule is TrackMate's to the pixel. The 42 spots that
reach beyond the image have TrackMate's count before they are cut at the edge.

**Through the snippet.** For the frames 0, 5, ... 95 and each of the five combinations of `ids` and `spots`, 100
labels, the whole array equals one painted separately (every pixel centre of the image tested against every edge
of every chosen polygon, numbers from the document read with `ElementTree.parse`). 49 regions of frame 40 (a row,
a column, a pixel, boxes, reversed and stepped slices, an empty slice, negative indices, a slice past the edge)
equal the same pixels of the whole array, and an index out of range raises. With and without the TIFF the label is
the same. Synthetic copies of the document, opened with a local `io`: one with every position and vertex halved,
`pixelwidth` and `pixelheight` 0.5 and `spatialunits` µm gives the same label and 500 nm; one cut to its first
frame opens without `t`; an ID of 70000 makes the label `uint32`; and each error of the table above.

**With the harness.** `harness smoke` on the example binding: ok, three raws `[3, 377, 437]` and three labels
`[377, 437]`, no errors, 23,536,184 bytes fetched; its only warnings are the labels' dtype (the record gives it as
`unknown`, the painted ids are `uint16`). `harness describe --binding`: 56, 81 and 114 ids in the frames 0, 47
and 95, each of one 4-connected component, 24 %, 21 % and 29 % of the pixels labelled. `harness crop --n 4`,
`verify` and `preview`: 4 of 4 crops made and verified, the outlines around the cells; verify ran with a licence
added to a copy of the record (the record block in the issue carries none, and without one its only error is
"crop.json has no licence").

## Known limits

- **A model's outlines.** The polygons are Cellpose masks (a custom brightfield model) whose contours TrackMate
  simplified, in a file its authors call corrected; nothing in the document says which spots a person edited.
  Background means "no spot of the document here".
- **One frame a label.** A series is one label per frame, each bound with the raw's `t`; the XML is fetched once a
  job (`io` caches it) and parsed at each open.
- **Calibrated documents were not seen.** A document in µm is read by TrackMate's rule (position / pixel size),
  checked only on a copy of this document rescaled by hand, not on a file TrackMate wrote that way.
- **2D only**, and only spots with outlines. `POSITION_Z` and `nslices` above 1 are not read; a document whose
  spots are points needs a points snippet.
- **The TIFF is checked by its header alone**: rows, columns and an axis of `nframes`. That the pixels are the ones
  the document was made on is not checked at open (it was measured for this dataset, above).
- **Memory grows with the document**: every spot's ID, frame and visibility and every edge are held while it is
  parsed (8027 spots here; a document of millions of spots was not tried).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
