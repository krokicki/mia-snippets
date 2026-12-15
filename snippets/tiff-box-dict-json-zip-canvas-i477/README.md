# tiff-box-dict-json-zip-canvas-i477

Reads a set of single-plane grey TIFF images that **differ in height and width**, each in its own folder of a
zip **beside one JSON of the boxes drawn on it**, chosen by glob, as one array: one image per z plane on a
canvas. It was written for MultiOrg (Zenodo 14415968): a 17.7 GB zip of 411 stitched brightfield images of
lung organoids (OME-TIFF, BigTIFF, uint16, 29 to 46 MB each, deflated in the zip) and, for each, one JSON of
organoid boxes by one annotator. No other snippet reads this JSON (`roi-json-outlines-tiff-grid` refuses it as
"a JSON dict, not the bare list"), and one binding entry per image would be 822 entries.

It has two forms:

| form | chosen by | array |
|---|---|---|
| image | `read: image`, the default when every url is a TIFF | `zyx`, the files' dtype |
| boxes | `read: boxes`, the default when the urls include a `.json` | `zyx` uint32, each box filled with its id |

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is `canvas` (height,
width). An image sits unchanged at the top left of its plane: its pixel (row, col) is the plane's (row, col),
and the rest of the plane, below and to the right, is 0. Box coordinates are therefore plane coordinates as
they stand. Nothing is cropped, resampled or rescaled. z is a stack of independent images, not depth.

## What it reads

- **URLs.** Each url is a file or a glob the harness expands (`io.expand`): `<zip url>::<member glob>` (`*`
  also crosses `/`), `<zip url>::<member>`, or a plain url. This snippet takes globs. Files are told apart by
  their names: `.tif`/`.tiff` is an image, `.json` a box file; any other file raises, as do a glob that matches
  nothing, a member the zip does not have, a file named twice, and macOS sidecars (`__MACOSX/.../._image_0.tiff`,
  which a bare `*.tiff` matches: anchor the glob at the data's folder).
- **Images.** A TIFF of one page, grey (one sample per pixel, MINISBLACK), unsigned, signed or float, classic
  or BigTIFF, strips or tiles, compressed or not. The pixel size is the OME-XML's `PhysicalSizeY`/`X` (µm unless
  a unit is given), reported as `voxel_size_nm` `{y, x}`; `None` where the file has no OME-XML. An OME-XML that
  states more than one plane, a file of several pages, a palette or RGB file raise and say what the file is.
  Every image must have the first image's dtype and pixel size; one that differs raises and names both.
- **Box files.** One JSON object, box id -> four corner points `[row, col]` in pixels of its image:

  ```json
  {"0": [[344, 3648], [372, 3648], [372, 3688], [344, 3688]], "1": [[...], ...], ...}
  ```

  A list, or any other JSON, raises and says what it is. `{}` is an image with no box: an empty plane.
- **Which image a JSON belongs to.** The TIFF of the JSON's own folder whose name without the extension starts
  the JSON's name, followed by a character that is not a letter or digit: `image_0.tiff` for
  `image_0_Annotator_A.json` and for `image_0_t0_B.json`, never `image_1.tiff` for `image_10_...json`. It is
  looked for in the zip's directory (and among the TIFFs of the urls), so the urls of a label need not name any
  TIFF. A JSON with no such TIFF beside it raises, and so do two JSONs of one image among the urls (two
  annotators: an array holds one set of boxes per image; bind each as its own label).
- **Planes and pairing.** Planes are ordered by the image's url, in both forms, so the planes of a raw and of
  its label are the same images whenever the two stand for the same set:
  - a label is bound with the JSON glob alone; its planes are the images of those JSONs;
  - its raw is bound with the TIFF glob where every image has a JSON (as in MultiOrg, where each folder holds one
    TIFF and one JSON), or with **the label's own urls and `read: image`**, which reads the image of each JSON.
    That is how the images of one annotator are bound (`.../image_*_Annotator_A.json`): the folders do not say
    who annotated them, so no TIFF glob picks them;
  - TIFF urls may be given beside the JSONs of a label (the issue's draft did, one of each). They must then be
    exactly the JSONs' images: a TIFF without a JSON, or a JSON whose image is not among them, raises with the
    counts and an example of each.

  The harness compares the shapes of a label and its raw, which catches sets of different sizes; that two sets
  of one size are the same images holds by the rules above when the urls are bound as described.
- **Array.** `access` is `plane`: a region of an image costs its member whole, and a plane of boxes is read at
  once from its JSON.

## How boxes become pixels

- **Frame.** The first number of a point is its row (down from the top), the second its column, in pixels of
  the image: the dataset's description says so (Kaggle: "x1 = min row, y1 = min col"), and the files bear it
  out, see the example. A whole number is the centre of a pixel, as in napari, where these boxes were drawn. A
  box covers every pixel whose centre lies in it, both ends included: rows `floor(min + 0.5)` to
  `floor(max + 0.5)`, columns alike. The box above is rows 344 to 372 and columns 3648 to 3688, 29 x 41 pixels;
  a box of no height or width is one row or column of pixels, never nothing. Reading the corners as pixel edges
  instead would leave out the last row and column of each box.
- **Upright rectangles only.** The four points must be the four corners of a rectangle whose sides run along
  the rows and columns, in any order. A slanted box, or an entry that is not four points of two finite numbers,
  fails the read and names the file and the box.
- **Ids.** A box is filled with its 1-based place in the file: with keys `"0", "1", ...` in order, as in every
  file read while writing this, key `k` is id `k + 1`. Background is 0. Ids start again in every plane.
- **Overlap.** Boxes are painted largest first, so where two overlap the smaller one is on top; among boxes of
  one size the later one in the file is.
- **The image's edge.** A box over the edge is clipped. A box wholly outside its image fails the read with the
  box and the image's size: the image's size comes from the TIFF, so such a box means that the JSON is not this
  image's, or that its points are not `[row, col]`.

## What open and read cost

- **Open, with `canvas`:** the zip's directory (which the harness reads once and keeps) and the first 64 KiB
  of the first image: its only image file directory (IFD) and its OME-XML, inflated from a range read of the
  zip where the member is deflated, so the member is not fetched. One 1 MiB request, for either form.
- **Open, without `canvas`:** the same read for every image, one request each.
- **Read:** a plane not seen before costs those 64 KiB of its image (in either form: they say where the fill
  begins, and they are what the boxes are checked against). A region that lies wholly on the fill then returns
  0 and fetches nothing more. Otherwise an image region fetches the plane's one member (`io.fetch` of
  `<zip>::<member>`; the harness inflates it into its cache and checks its CRC; the zip is never staged) and
  decodes only the strips or tiles the region meets; a box region fetches the plane's JSON (kilobytes). The
  last image stays open, and the boxes of every JSON read are kept.
- A TIFF whose first 64 KiB do not hold its IFD and an OME-XML with the plane count is fetched whole instead.

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them) and the zip's listing
(`harness list`).

- **urls:** one glob per array, anchored at the data's folder: `<zip url>::multiorg/*/*/Plate_*/image_*/image_*.tiff`
  for the images, `<zip url>::multiorg/*/*/Plate_*/image_*/image_*_*.json` for the boxes.
- **`read`:** leave it out, except on a raw that is bound with its label's JSON urls: `read: image`.
- **`canvas`:** `[height, width]` that holds the largest image, the same for a raw and its labels. Open one
  array without `canvas` once and take y and x of the shape `harness smoke` reports. A canvas that is too small
  raises when a larger image is read, naming the image and its size.
- **Size classes.** Where sizes spread widely most of every plane is fill, and the harness's content filter
  drops a crop that lies on it. There is no size filter here (sizes are not known at open); bind one raw per
  group of folders that share a size, each with its own canvas.

## Known limits

- With `canvas`, an image that does not fit, or differs in dtype or pixel size, is found when it is read, not at
  open. A box file that is not what this snippet reads is found when its plane is read: no JSON is read at
  open. Bind the canvas as measured, not as guessed.
- The fill is 0 and cannot be told from data by its value; in the boxes form 0 is also the background.
- A plane's image is fetched whole for any region on it: a deflated zip member cannot be read from its middle.
- Boxes only: no class, score or annotator is read from the JSON, and filled boxes are not outlines of the
  objects. Slanted boxes are refused, not approximated.
- Multi-page, multi-channel, RGB and palette TIFFs, and images given by an HTTP directory glob whose JSONs are
  not zip members beside them, are not read (a JSON at a plain url finds its image among the TIFF urls).
- Tested on real data: deflated members of a plain zip url, BigTIFF OME-TIFF uint16 with deflate strips of 4 and
  5 rows, JSONs of whole-number corners. Stored members, tiles, classic and uncompressed TIFFs, a TIFF without
  OME-XML, fractional corners, plain urls, `read: image` on JSON urls and the error paths were exercised on
  synthetic data only (6 test cases over the harness's range server, not part of this directory).

## Example

`examples/zenodo-14415968-multiorg-lung-organoids.yaml`: Zenodo record 14415968, `multiorg.zip`
(17,685,389,849 bytes), every member deflated. Its listing has 411 image folders
`multiorg/{train,test}/{Normal,Macros}/Plate_<p>/image_<n>/`, and each holds exactly one `image_<n>.tiff` and
one JSON: `image_<n>_Annotator_A.json` (196 folders) or `_Annotator_B.json` (160) in train, `image_<n>_t0_A.json`
(22) or `_t0_B.json` (33) in test. So `image_*_*.json` takes each image's one annotator. (The zip also holds a
`__MACOSX/` sidecar per member.)

The first 64 KiB of 98 of the 411 TIFFs were read through `io` (about 3 a minute from `zenodo.org`): all 55 of
the test split, and 43 of train, one or two from each of its 25 plates. All 98 are BigTIFF OME-TIFF, one grey
uint16 page, deflate strips, `PhysicalSizeX`/`Y` 1.29 µm, SizeC/Z/T 1:

| height x width | test (all 55) | train (43 of 356) |
|---|---|---|
| 5720x6385 | 28 | 25 |
| 5720x6384 | 7 | 8 |
| 5721x6385, 5719x6385 | 1 | 2 |
| 6240x6940, 6239x6940 | 19 (Plate_15) | none |
| 6240x5552 | none | 8 (Plate_16, Plate_17, Macros and Normal) |

Sizes differ by a pixel inside a plate, so an array per size is not possible and a canvas is needed. The
binding has what was measured in full: the test split as two raws (Plate_15 on a 6240x6940 canvas, 19 images;
Plates 4, 23, 31 and 37 on 5721x6385, 36 images) and the record's sample, the one image of
`train/Normal/Plate_13` (5720x6384), each with its boxes. The other 355 train images are not bound: their
canvases would rest on a sample. To bind them, open each group of plates once without `canvas` (Plate_16 and
Plate_17 apart from the rest), which measures every image of the group.

Tested from `zenodo.org`:

- `harness smoke` on the binding: ok, 6 arrays opened with the shapes `[19, 6240, 6940]`, `[36, 5721, 6385]`
  and `[1, 5720, 6384]`, raw and label alike, 48,688,875 bytes fetched in 3 min 24 s. Its only warnings are
  `label N: dtype uint32 is not the record's ['unknown']`: the record gives no dtype for boxes.
- `harness crop --n 4` (seed 1): 4 of 4 crops, none rejected, no errors, 51,514,415 bytes in 1 min 52 s.
- Pixels, compared separately for `train/Normal/Plate_13/image_0` (5720x6384, annotator A, 151 boxes, the
  record's sample) and `test/Macros/Plate_15/image_0` (6240x6940, `_t0_B.json`, 177 boxes): the whole plane of
  the raw equals `tifffile.imread` of the fetched member (values 23 to 4095 in the sample, as the record says),
  a stepped region equals the same slice of it, and the whole plane of boxes equals a separate painting of the
  JSON (151 and 177 distinct ids). Both report `voxel_size_nm` `{y: 1290, x: 1290}`, the record's.
- `[row, col]`: in the sample's JSON the second numbers run to 5762, past the image's 5720 rows, so they are
  columns. Box outlines drawn over a 900x900 region of each of the two images frame the organoids, the large
  ones tightly.
- The 18 box files of `test/Macros` that were read whole while writing this hold whole-number corners of
  upright rectangles, at least 3 pixels on a side, with keys `"0", "1", ...` in order. The other JSONs were not
  read; one that differs raises when its plane is read and names the box.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
