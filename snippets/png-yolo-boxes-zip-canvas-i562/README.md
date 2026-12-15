# png-yolo-boxes-zip-canvas-i562

Reads a YOLO **detection** set from one zip, `<dir>/images/<stem>.png` with `<dir>/labels/<stem>.txt`, when its
PNG images **differ in height and width** and neither their names nor anything else short of their headers
tells the sizes. One array is either

- **the images** (no `boxes` param): one image per z plane, decoded with `imagecodecs`; an RGB PNG's samples
  are the c axis (`zcyx`, c = R, G, B), a grey PNG has none (`zyx`); `uint8`; or
- **their box tables** (`boxes: instance | semantic`): for each of the same images, the rows of its label file
  `class x_center y_center width height` painted on that image's grid (`zyx`, `uint16`, 0 = background).

An array has one shape, so every image, and its boxes, is placed unchanged at the **top left of a plane of
`canvas: [Y, X]`**; the plane beyond the image is 0 in the raw and in the label. Nothing is scaled. The catalog's
other YOLO readers either want one shape per array and leave it to the binding to name the files of each shape
(`jpeg-yolo-boxes-2`, `jpeg-yolo-boxes-glob`, `jpeg-yolo-boxes-zip-shape-i481`: one array per shape, which a set
with dozens of shapes cannot be bound as), want the image beside its table (`png-yolo-zip-glob`), or read JPEG
(`jpeg-yolo-boxes-canvas-i457`).

- **URL.** One url, the zip. The pattern for the images is a param, not a `::<glob>` part of the url (which
  raises): the zip is opened once, and `harness fetch` takes the one zip whole, after which nothing here costs
  a request.
- **`glob`** picks the **images**, also for a label array: an `fnmatch` pattern over member names (`*` also
  crosses `/`), e.g. `images/*.png`. The matches, sorted by member name, are the planes. Missing, or matching
  nothing, it raises with the zip's folders that hold `.png` members and how many (`images/ (257)`).
- **`canvas: [Y, X]`**, how it is chosen. Open the array **without** `canvas`: `open_array` then reads the
  header of every matched PNG (its first 33 bytes; nothing is decoded) and, when the images differ, raises with
  the canvas to set and every shape with its image count, the most frequent first (40 shapes before the list is
  cut):
  `the 257 images matching 'images/*.png' have 112 shapes and an array has one: set params.canvas to [3040, 4056]
  ([Y, X]), the smallest canvas that holds them all, ... The shapes, [Y, X]: [3040, 4056] (89 images),
  [3040, 4032] (12 images), ...`.
  Images of one shape open without `canvas`, at their own shape.
  **With** `canvas` the headers are not read at open (a raw reads its first image's, which says grey or RGB):
  each image is measured when its plane is read, and one larger than the canvas raises there, with its shape
  and the canvas that would hold it. So a canvas taken from the error above costs later jobs no header reads,
  and a canvas that was guessed is found out only by the plane that does not fit.
- **Label files.** The table of `<dir>/images/<stem>.png` is `<dir>/labels/<stem>.txt`: the last `images`
  folder of the path becomes `labels` and the extension `.txt` (the rule Ultralytics loads a set by). The stem
  is the file name up to its last dot, whatever it holds (`2023-03-22_15-03-28-818 [M=C R=5 S=1]`,
  `1.3M-2-merged`). A raw and a label with the same `glob` therefore hold the same images in the same order;
  nothing is paired by position. An **empty table is an all-background plane**. An image whose table is missing
  raises at open, naming the images: a missing file is not taken for an empty one.
- **`boxes`** and **`classes`** (both required for a label array, `classes` refused for a raw).
  - `classes`: the class names in class id order, the first is id 0. The tables hold ids only. A row whose id
    is past the list raises with the ids found and their box counts, and so does `boxes` without `classes`;
    both say what a `data.yaml` (its `nc` and `names` lines) or `classes.txt` in the zip states, or that the zip
    has neither. Then the names come from the record's text, and the binding says so.
  - `boxes: instance` fills each box with its 1-based row number in its table (ids restart in every plane);
    `boxes: semantic` fills it with class id + 1 (its position in `classes`, from 1).
  - A box covers every pixel it touches: its edges `(centre -+ size / 2) * image size` are moved outwards to
    pixel boundaries (an edge within 1e-6 px of a boundary is on it, since the fractions are rounded
    decimals), then **clipped to the image**. Boxes are painted largest first, so where two overlap the smaller
    one is on top (file order breaks ties).
- **Checked at open**, for every table of the matched images: it is text, every row has five fields (a row
  with more is a polygon or an oriented box and raises), the class is a whole number within `classes`, the
  centre lies in 0..1 and width and height in (0, 1] (numbers above 1 are pixels, not fractions, and raise; so
  does NaN). A box can therefore reach past its image by at most half its own size, which is clipped.
  **Checked at read** (they need the image's size): the image fits the canvas, a raw's images are all grey or
  all RGB, the decoded image has its header's shape, and every box keeps at least one pixel on its image.
- **`count`**: the number of images `glob` must match; open fails on another number.
- **Access.** `plane`: one image is one plane (all of its `c`); the last decoded plane is kept. A label plane
  is painted from the rows read at open and costs its image's header (one 1 MiB block of the zip, already
  there when the raw's plane was read in the same job).
- **Requests.** The zip is read by range through `io.open`, which caches it in 1 MiB blocks. With `canvas`,
  opening costs the zip's directory, a raw's first header and a label's tables (read ahead in one long read
  where they lie together); a raw plane is its member from local header to end in one long read (a few 8 MiB
  requests). Without `canvas`, opening costs a block per image, each a request of its own when the images are
  large: on the example Zenodo served about eight a minute, 257 headers (272 MB of blocks) in 33 minutes. A
  zip that `io` already holds whole is read in place, and a server without Range has it staged whole with
  `io.fetch`.
- **dtype.** `uint8` images, `uint16` labels. **Voxel size:** `None`; the tables carry none and a PNG's `pHYs`
  chunk is not read.

## Known limits

- **The canvas is padding, not data.** A plane beyond its image is 0 in raw and label, and a crop drawn there is
  empty; the smaller an image is against the canvas, the more of its plane is. The planes say nothing of where
  an image ends: its size is in its PNG header only.
- **The labels are boxes, not masks**: where a box was drawn, not the object's outline, and overlapping boxes
  hide each other (the smaller on top). Whether a binding may call that `instance` or `semantic` is a human's
  decision.
- With `canvas`, an image that does not fit, a grey image among RGB ones, or a box without a pixel on its image
  is an error of the `read` that meets it, not of open. Without `canvas` every header is read at open, which is
  slow on a remote zip of large images.
- No per-shape arrays: a set with two or three shapes that should stay unpadded is
  `jpeg-yolo-boxes-zip-shape-i481`'s way of binding (which reads JPEG).
- An image without a `.txt` raises (for a label array); the YOLO habit of leaving out the table of an image
  without objects is not read as background. An image that is not under an `images/` folder has no table.
- PNG only: 8-bit grey or 8-bit RGB. Palette, alpha and 16-bit PNGs raise, naming the kind; grey and RGB images
  cannot share a raw array. YOLO polygon (segmentation), oriented-box and pose rows and tables in pixels are not
  read. More than 65,535 boxes in a table raise. A zip inside a zip is not read.
- A box that reaches past its image is clipped without a report (up to half its size, see above).
- Instance ids are row numbers per table: ids restart in every plane.
- Tested on real data on deflated RGB members and deflated one-row tables in a plain zip at Zenodo. Stored
  members, grey PNGs, images of one shape without `canvas`, empty and multi-row tables, `semantic`, overlapping
  and clipped boxes, a zip held whole, a server without Range and every refusal were exercised on synthetic
  zips over the harness's local range server.

## Example

`examples/zenodo-18714446-entomoscope-insect-yolo-boxes.yaml`: `YOLO-Fast-dataset.zip` at zenodo.org (2.4 GB,
514 deflated members), 257 photographs of single insect specimens as `images/<stem>.png` with one box table each
as `labels/<stem>.txt`. Bound as one `zcyx` raw of 257 x 3 x 3040 x 4056 and one `boxes: instance` label on the
same planes.

Every PNG header and every table was read while testing:

- All 257 images are 8-bit RGB, not interlaced, and landscape, in **112 shapes** from 1024x1280 to 3040x4056
  (Y x X): 89 are 3040x4056, 12 are 3040x4032, and the focus-stacked ones were trimmed by a few pixels each
  (3032x4022, 3034x4012, ...). The canvas `[3040, 4056]` is what the open without `canvas` names. 247 images
  fill more than 90% of their plane (the median 99%); seven fill 11 to 13% (four of 1024x1280, three of
  1080x1433..1439) and three 82 to 89% (2720x3734, 2858x3794, 2878x3820).
- All 257 tables have exactly one row of five fields, class 0, six decimals. No box reaches past its image and
  each keeps pixels on it; a box covers 3.5% to 99.7% of its image, the median 31%. The zip has no `data.yaml`
  or `classes.txt`.

Planes read through the snippet were compared with a separate reading of the same members (`io.fetch` of
`<zip>::<member>`, `imagecodecs.png_decode`, the rows painted by a second implementation): raw and label planes
were equal, and 0 beyond the image, for `images/1.3M-2-merged.png` (z 0, 1024x1280), `images/2023-03-22_15-03-28-818
[M=C R=5 S=1].png` (z 1, 3024x4014) and `images/BGP0010529_stacked.png` (z 15, 3040x4056), the two files the
issue asks for and one with brackets in its name. The boxes were looked at on the snippet's own planes z 0 and
z 15: each frames the one insect of the picture, wings and legs included. `harness describe --binding` read
planes z 42, 128 and 214 (one id with one component on each). The example binding's `snippets_commit` is the
commit before this snippet's own (a binding can't name the commit that adds it); a binding written by the
worker names a commit that contains the snippet.
