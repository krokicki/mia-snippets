# czi-mosaic-zen-shapes-krokicki-546

Reads one tiled **Zeiss CZI** mosaic at a plain HTTP(S) URL (S3 included) as a stitched `cyx` image, and, as its
label form, the **closed shapes that ZEN stored in that CZI's own metadata XML**, filled onto the mosaic's pixel
grid as ids chosen by each shape's stroke colour.

Written for CZI files annotated in ZEN: a pathologist outlines regions with the *Spline Contour*
tool and gives each outline the colour of its class. The file then holds an image plus vector shapes; the image
channels are not label ids. No CZI library is on the harness allowlist, so `snippet.py` parses the format itself
(`struct`): the `ZISRAWFILE` header, the `ZISRAWDIRECTORY` subblock directory, the `ZISRAWMETADATA` XML, and the
`ZISRAWSUBBLOCK` segments of the tiles a read touches.

Both forms take **exactly one url**. `stroke_ids` selects the label form.

## Image form: `urls: [<one .czi>]`, optional `channels`

- **What is read.** Every full-resolution subblock (tile), placed on one canvas at the X and Y start the subblock
  directory gives it, minus the smallest X and Y start of all tiles. `axes` `cyx`; `shape` is the bounding box of
  the tiles; `dtype` is the tiles' pixel type (Gray8 `uint8`, Gray16 `uint16`, Gray32Float `float32`). 12-bit
  data in Gray16 is returned as stored.
- **Stitching is placement only.** Nothing is registered, blended or resampled. Where tiles overlap, the pixel of
  the tile with the higher M (mosaic) index is returned. A pixel no tile covers reads 0.
- **`channels`.** Without it, `c` is the directory's C index in ascending order. With it, `c` follows the list:
  each entry is the `Fluor`, or else the `Name`, of one `Channel` of
  `Metadata/Information/Image/Dimensions/Channels` (which are in C order), e.g. `[DRAQ5, Eosin Y]`. Use it when
  the files of a dataset store the same stains in different order, and say so in `reasons`. A name the file does
  not have raises an error that lists each channel's index, Fluor and Name; `channels: ['?']` shows them. A
  subset of the channels may be named.
- **Voxel size.** `Metadata/Scaling/Items/Distance[@Id=X|Y]/Value`, which CZI states in metres, times 1e9. `None`
  when the file has no such element.
- **Access `chunk`.** A read fetches only the tiles that intersect the region, each by one byte range, and keeps
  the last 16. At open only the header, the directory and the XML are read. A server without Range support is
  staged whole (access `file`).
- **Refused at open**, with the reason: compressed tiles (JPEG, LZW, JPEG XR, zstd; `czi-mosaic-imagej-roi`
  reads zstd tiles); tiles that span more than one scene, z plane, time point or any dimension other than X, Y,
  C and M; colour or complex pixel types, or channels of different pixel types; a multi-part file. Pyramid
  subblocks (stored size smaller than the extent they cover) are skipped.

## Label form: `urls: [<the annotated .czi>]`, `params: {stroke_ids: {<colour>: <id>, ...}}`

Only the file's header, subblock directory (for the grid) and metadata XML are read, never its pixels, so the
annotated file may hold any kind of image (the annotated files of the tested dataset hold a 3-channel synthetic
H&E in places). The raw it pairs with is whichever CZI shows the same mosaic: the annotated file itself, or the
unannotated original when the annotated one is a rendering.

- **The array** is `yx` `uint16` with the mosaic's y and x shape and voxel size. A pixel holds the id that
  `stroke_ids` gives the stroke colour of the shape that encloses the pixel's centre, 0 where no shape does.
  These are semantic ids: two shapes of one colour share an id.
- **Which elements.** Every `Bezier`, `Polygon` and `MultiPolygon` under `Metadata/Layers/Layer/Elements`, of
  every layer (the tested files have one, named `Annotation`).
  - `Bezier` is what ZEN's own measurement table calls a *Spline Contour*: `Geometry/Points` lists points **on**
    the outline, not Bezier control points (their number is not 3n+1), and ZEN draws a smooth closed curve
    through them. This snippet joins the points with straight lines and closes the outline from the last point
    to the first. See "Tested on" for what that costs.
  - `Polygon`: `Geometry/Points`, joined the same way.
  - `MultiPolygon`: its `Geometry/Points` outline and the `Geometry/Points` of each `ChildPolygon`, filled
    together by the even-odd rule, so a child ring inside the outline is a hole (ZEN lists a `HoleCount`
    feature for these elements).
  - A ring of fewer than 3 points encloses nothing and is left out.
- **Fill.** Even-odd, per element. A coordinate is in pixels of the stitched mosaic as the image form returns
  it: x to the right and y down from the corner of the canvas, an integer coordinate being a pixel corner, so
  pixel (row r, column c) is inside when the point (c + 0.5, r + 0.5) is.
- **Overlap.** Elements are drawn in file order; where two overlap, the later one is kept.
- **`stroke_ids`** (required for the label form; its presence selects it). Maps `Attributes/Stroke` as the file
  writes it (`#AARRGGBB`; letter case is ignored; `DEFAULT` for a shape with no Stroke) to an id from 1 to 65535.
  Colours the file does not use may be listed, so one mapping serves every file of a dataset. A shape whose
  colour has no id is an error that lists the file's stroke colours with their numbers of shapes; `stroke_ids:
  {}` shows them. Which colour means which class is not in the file: it is the dataset's convention and comes
  from the record.
- **`skip_elements`.** Any other element in the layers (ZEN also has rectangles, ellipses, lines, arrows, text,
  scale bars) is an error that lists the file's elements by name and number, because leaving out an outlined
  region silently would turn it into background. `skip_elements: [<names>]` leaves the named kinds out; use it
  for elements that are not regions (a scale bar, a text note), and say so in `reasons`. Rectangle, Ellipse and
  Circle are not filled by this snippet: none was in the files it was written on.
- **A file without any closed shape** is an error, not an all-zero label: an unannotated file and an annotated
  file with nothing outlined look the same.
- **Access `chunk`.** The shapes are parsed at open; a read fills the shapes that meet the region, on the region
  only, with no network access.

## Known limits

- A `Bezier` with few, widely spaced points is approximated by the polygon through them; ZEN's curve leaves
  that polygon between points. In the tested files the points are 1.4 to 4.6 px apart (median per shape).
- ZEN's own pixel rule is not reproduced exactly (see below): the fill is within one pixel of it at the outline.
- Tiles are placed at integer pixel positions from the directory; ZEN's "Stitching" processing is not reproduced.
- Scenes are not separated: a multi-scene file is refused rather than read as one huge canvas.
- Rectangle, Ellipse and Circle elements, and compressed tiles, were not in the data; they are refused, not
  guessed. `Polygon` and the `DEFAULT` stroke were run on synthetic XML only.

## Tested on

`kaggle-michailpapachristos-draq5-eosin-prostate-gleason` (examples/): the pair `WCB_Sequential/UB_H15_A2.czi`
and `WCB_Sequential_Annotated/UB_H15_A2_Seq_Annotated.czi`.

- Image: 8 uncompressed Gray16 subblocks (2 channels x 4 tiles of 1024 x 1024 at a pitch of 1022), stitched to
  2 x 2046 x 2046, 518.92 nm per pixel; the file's XML states SizeX/SizeY 2046. The annotated copy's pixels are
  equal to the original's, value for value. File order is Eosin Y (Ch1), DRAQ5 (Ch2); `channels: [DRAQ5, Eosin Y]`
  returns them exchanged.
- Label: five `Bezier` elements (325, 343, 309, 257 and 252 points), all with stroke `#FFFF6600`: 316,349 of
  4,186,116 pixels hold the id given to that colour.
- **Against ZEN's own numbers.** The annotated file carries an `InteractiveMeasurement` attachment with the
  Area and the Ch2 IntensityMean that ZEN computed for each of the five shapes (the snippet does not read it).
  - Area: the polygon through the points has 9,134.9 to 152,844.8 px2; ZEN states 9,136.9 to 152,862.7. The
    difference is 2.0 to 17.9 px2 per shape, at most 0.023 %. That is the whole effect of joining the points
    with lines instead of ZEN's curve.
  - Frame: ZEN's mean of Ch2 inside each shape (624.72, 693.79, 706.59, 859.73, 810.89) lies between the mean
    of the tiles' C index 1 over this snippet's fill (627.31, 695.82, 713.00, 864.57, 814.88) and over that
    fill grown by one pixel (622.17, 692.10, 700.94, 855.23, 809.18), for all five. With x and y exchanged
    the means are 306 to 710, and C index 0 gives 2,057 to 2,929. So the shapes are in stitched-mosaic pixel
    coordinates with no transpose, the XML's second channel is C index 1, and ZEN counts about half a pixel
    more along the outline than a pixel-centre fill does.
  - Looked at: drawn on the image, each of the five outlines encloses a group of glands (dense nuclei around
    lumina) and follows its border with the stroma.
- **A second pair, read once and not bound**: `Commercial TissueMicroArray A/Image_data/A02_TMA_x20_0.6zmtile.czi`
  (2 channels x 16 tiles, canvas corner at x -1535, y -1535 of the file's coordinates, stitched to
  2 x 4094 x 4094, 691.89 nm, stored DRAQ5 then Eosin Y) with
  `Synthetic_H_and_E_Annotations/A02_Annotated.czi` (3 Gray16 channels x 4 tiles of 2047, also 4094 x 4094):
  34 `Bezier` and 3 `MultiPolygon` elements (with 2, 7 and 1 `ChildPolygon` rings) in four colours. Drawn on
  the image, the regions follow the tissue: the holes of the `MultiPolygon`s are where the shapes of other
  colours lie. Mean DRAQ5 is 312 to 457 inside the four ids against 116 outside all of them.
- **Label form only** (header, directory and XML; no image read): `Synthetic_H_and_E_Annotations/CA4_10_Annotated.czi`
  (5118 x 5118; 2 `Bezier`, 1 `MultiPolygon` with 2 holes) and `D_and_E Annotated/Sample2.czi` (9215 x 8192,
  canvas corner at x -3584, y -4095; 10 `Bezier`, 1 `MultiPolygon` with 8 holes). The whole 75-megapixel label
  of Sample2 fills in 1.3 s; a 256 x 256 region in about a millisecond. In Sample2 the one `MultiPolygon`
  (stroke `#FFCC4E00`) spans almost the whole canvas apart from its 8 holes, 48.9 of 75.5 megapixels; that is
  what the file states, and it was not compared with the image.
