# czi-mosaic-zen-annotations-i460

Reads one tiled **Zeiss CZI** mosaic at a plain HTTP(S) URL (S3 included) as a stitched `cyx` image, and, as its
label form, the **outlines that ZEN keeps inside the same CZI**: the `Bezier` and `MultiPolygon` elements of the
graphics layers in the file's metadata XML, filled onto the mosaic's pixel grid as class ids chosen by stroke
colour. The annotation is not a side file: a label entry names the annotated CZI alone.

No CZI library is on the harness allowlist, so `snippet.py` parses the container itself (`struct`): the
`ZISRAWFILE` header, the `ZISRAWDIRECTORY` subblock directory, the `ZISRAWMETADATA` XML, and for the raw form the
`ZISRAWSUBBLOCK` segments of the tiles a read touches.

## Raw form: `urls: [<one .czi>]`, optional `params: {channels: [...]}`

- **What is read.** Every full-resolution subblock (tile) of the file, placed on one canvas at the X and Y start
  the subblock directory gives it, minus the smallest X and Y start of all tiles (the starts are negative in files
  that ZEN wrote from a tile scan, 0 in files it wrote from processing). `axes` `cyx`; `shape` is the bounding box
  of the tiles; `dtype` is the tiles' pixel type (Gray8 `uint8`, Gray16 `uint16`, Gray32Float `float32`). The
  values are the stored ones: 12-bit data in `uint16` stays 0..4095.
- **Stitching is placement only.** Nothing is registered, blended or resampled. Where tiles overlap, the pixel of
  the tile with the higher M (mosaic) index is returned, the order in which libCZI's tile accessor draws them. A
  pixel no tile covers reads 0.
- **`channels`.** Without it, `c` is the directory's C index in ascending order, which is the order of the XML's
  channel list (`Metadata/Information/Image/Dimensions/Channels/Channel`). That order is not the same in every
  file of one dataset (the tested dataset has `Eosin Y, DRAQ5` in some files and `DRAQ5, Eosin Y` in others), so
  `channels: [<name>, ...]` names the channels to return, in the order wanted; channels not named are left out. A
  name is a channel's `Fluor` or its `Name` attribute, as written. **How to choose it without any other tool:**
  bind with `channels: ["?"]` and smoke; the error lists every channel of the file, e.g.
  `It offers c=0: Name 'Ch1', Fluor 'Eosin Y'; c=1: Name 'Ch2', Fluor 'DRAQ5'`. A name that fits no channel or
  more than one, or a channel named twice, is that error.
- **Voxel size.** `Metadata/Scaling/Items/Distance[@Id=X|Y]/Value`, which CZI states in metres, times 1e9. `None`
  when the file has no such element.
- **Access `chunk`.** A read fetches only the tiles that intersect the region, each by one byte range, and keeps
  the last 16 tiles. At open only the header, the directory and the XML are read. A server without Range support
  is staged whole (access `file`).
- **Refused at open**, with the reason: tiles that span more than one scene, z plane, time point or any dimension
  other than X, Y, C and M (the error gives the dimension and its positions); compressed tiles (JPEG, LZW, JPEG
  XR, zstd; `czi-mosaic-imagej-roi` reads zstd); colour or complex pixel types, or channels of different pixel
  types; a multi-part file. Pyramid subblocks (stored size smaller than the extent they cover) are skipped.

## Label form: `urls: [<the annotated .czi>]`, `params: {classes: {<stroke colour>: <id>, ...}}`

`classes` is what makes an entry the label form. Only the CZI's header, directory and XML are read (three small
ranges), never its pixels, so compressed tiles do not matter here.

- **The array** is `yx` `uint8` with the y and x shape and the voxel size of that file's own mosaic, as the raw
  form would open it. A pixel holds the class id of the outline that encloses the pixel's centre, 0 where none
  does. It is a semantic mask: two outlines of one class are not told apart.
- **Which elements.** Every element of every `Metadata/Layers/Layer/Elements`. Two kinds are filled:
  - `Bezier`: one closed outline, the points of `Geometry/Points` (`x,y x,y ...`) joined in order and closed from
    the last point to the first.
  - `MultiPolygon`: the same outline, less its holes. Each `ChildPolygon` of the element is a hole with its own
    `Geometry/Points`, and its pixels are taken out of the outline (the element carries ZEN's `HoleCount`
    feature). A `ChildPolygon` of fewer than 3 points encloses nothing and is passed over.

  Any other element kind (a rectangle, a line, a text, a scale bar) is an error that lists what the file holds; it
  is not skipped silently, because a region drawn with another tool would then be missing from the label.
- **`classes`** maps each stroke colour (`Attributes/Stroke`, written `#AARRGGBB`; case is ignored) to an id from
  1 to 255. The class of an outline is its stroke colour and nothing else: the elements carry no class name.
  The table may hold colours a file does not use, so one table serves a whole dataset. **How to choose it
  without any other tool:** the colours come from the dataset's own documentation; to see what a file holds, bind
  with any one entry, e.g. `classes: {"?": 1}`, and smoke: the error lists the file's elements by layer, kind and
  stroke colour, e.g. `The file holds: 5 Bezier with stroke #FFFF6600 in layer 'Annotation'`. A file whose
  outlines use a colour that `classes` lacks raises that error; a file with no graphics element at all raises
  too, since its label would be empty.
- **Coordinate frame.** The points are pixel coordinates of the stitched mosaic as the raw form returns it: x to
  the right and y down from the corner of the canvas (not the directory's own X and Y starts, which are negative
  in tile-scan files). A coordinate is taken as a position on the continuous plane where pixel (row, column)
  covers `[column, column + 1) x [row, row + 1)`. See "Tested on" for how the frame was checked.
- **Fill.** Even-odd rule; a pixel belongs to an outline when its centre is inside. Where outlines of different
  classes overlap, the one later in the document is kept, which is the order ZEN draws them in.
- **Access `chunk`.** The XML is parsed at open. A read fills only the rows and columns it is asked for, of the
  outlines whose bounding boxes touch them.
- **Pairing.** The label has the grid of the annotated CZI. It pairs with a raw of the same y and x shape: the
  annotated CZI itself (raw form on the same url), or the unannotated acquisition when that has the same canvas.
  The snippet does not check that two files show the same field; the binding's reasons should.

## Known limits

- A ZEN `Bezier` is drawn by ZEN as a smooth curve through its points; here the points are joined by straight
  segments. In the tested files the points are freehand samples 1.4 to 5 pixels apart (their number is not
  `3n + 1` and the turning angle shows no period of 3, so they are points on the curve, not control points), which
  puts the difference below a pixel along the outline. A file whose Beziers have few, far-apart points would be
  filled as polygons with visibly straight sides.
- The closing segment from the last point to the first is straight too: 13 to 33 pixels long in the example's
  outlines, and up to 237 pixels in a `MultiPolygon` of `CA4_10_Annotated.czi`.
- Whether ZEN means a coordinate as a pixel corner or a pixel centre was not settled; the two readings differ by
  half a pixel along the outline.
- The dataset's own conversion notebook (`Retrieve_masks.ipynb`, on GitHub) could not be read from the sandbox
  (the host is not granted), so the stroke colour table comes from the record and the rules above for holes and
  for overlapping outlines are this snippet's reading of the file, not a reproduction of that notebook.
- Other graphics kinds, layers to be left out, and classes by anything but stroke colour are not supported.
- Tiles are placed at integer pixel positions from the directory. ZEN's own stitching is not reproduced; the
  2-pixel overlaps of the tested files show as a faint line where neighbouring tiles differ in brightness.
- Scenes, z planes and time points are not separated: such a file is refused. In the tested dataset that leaves
  out the `*_focus.czi` standardisation files (5 z planes), which carry no annotation.
- Only uncompressed tiles of Gray16 were read on real data; Gray8 and Gray32Float take the same path.
- Zip members were not tested: the dataset's files were read at their per-file URLs.

## Tested on

`kaggle-michailpapachristos-draq5-eosin-prostate-gleason` (examples/), DRAQ5 and eosin confocal tile scans of
prostate tissue with Gleason annotations drawn in ZEN.

The example binds the record's sample pair. Raw `WCB_Sequential/UB_H15_A2.czi`: 8 subblocks (2 channels x 4
tiles of 1024 x 1024, Gray16, uncompressed, X and Y starts -511 and 511) stitched to 2 x 2046 x 2046, 518.9 nm
per pixel; file order `Eosin Y, DRAQ5`, returned as `DRAQ5, Eosin Y` by `channels`; the values span 106 to 4095,
the record's range. Label `WCB_Sequential_Annotated/UB_H15_A2_Seq_Annotated.czi`: the same pixels (the raw form
of both files reads equal in every pixel) with 5 `Bezier` outlines of stroke `#FFFF6600` (Gleason 4, id 3), 252
to 343 points each, filling 316,349 of 4,186,116 pixels.

Checks made on real files:

- **Fill.** The snippet's mask equals, pixel for pixel, an independent fill (a ray cast per pixel and edge over
  each outline's bounding box) on UB_H15_A2_Seq_Annotated (5 outlines) and J01_Annotated_b (1 outline). Region
  reads (60 random boxes, strided and single-row reads) equal the same slices of a full read, for raw and label.
- **Frame, canvas corner at 0.** UB_H15_A2: the 5 outlines drawn over the DRAQ5 channel run along the borders of
  glands. Mean DRAQ5 inside the outlines is 695 against 278 outside; with the outlines moved 150 pixels up, down,
  left or right it is 436 to 564, and with x and y exchanged 514.
- **Frame, negative tile starts.** `Commercial TissueMicroArray A/Synthetic_H_and_E_Annotations/J01_Annotated_b.czi`
  (2 channels x 16 tiles, X and Y starts from -1536 and -1535, canvas 4095 x 4096): its one outline, taken from
  the canvas corner, follows the epithelium around a gland's lumen. All points of all surveyed files lie between
  0 and the canvas size, which absolute directory coordinates would not.
- **Holes.** `Commercial TissueMicroArray A/Synthetic_H_and_E_Annotations/A02_Annotated.czi` (3 channels x 4
  tiles of 2047 x 2047, canvas 4094 x 4094, 37 outlines of which 3 are `MultiPolygon` with 9 holes): a
  `MultiPolygon` with one hole equals the independent fill of its outline less its hole (429,370 pixels), and
  drawn over the image the hole is a round structure set apart inside a Gleason 4 region.
- **The whole dataset's annotations.** Every annotated CZI (182 files: 46 and 48 in the two Commercial TMA
  folders, 78 in `WCB_Sequential_Annotated`, 10 in `D_and_E Annotated`) was opened in the label form with the
  table of the example and read whole, from the header, directory and XML of each (103 MB in all). None raised.
  They hold 1,193 outlines, `Bezier` and `MultiPolygon` only, with 434 holes in 53 files, all in one layer named
  `Annotation`, all with one of the six stroke colours; the shortest outline has 26 points and none reaches past
  its canvas. Canvases are 2046 to 2048 pixels on a side (WCB TMA), 4094 to 4096 (TMA A, 691.9 nm), 5118 to 5120
  (TMA B) and 9215 x 8192 to 28672 x 22528 (slide cores); 518.9 nm except TMA A. Outlines of one class drawn over
  pixels of another are rare: 0.04 % to 0.06 % of the labelled pixels in the three TMA folders (borders that
  touch) and 0.15 % in the slide cores, where the largest case is 1.7 million pixels of one Gleason 3 outline in
  `Sample4.czi`. These files' pixels were not read, apart from the three windows named above.
