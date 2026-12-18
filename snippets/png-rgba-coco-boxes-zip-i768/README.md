# png-rgba-coco-boxes-zip-i768

Reads a zip of PNG images and an MS COCO JSON that lists **some or all of them**, as one array: the images that
the JSON lists, one image per z plane, and the COCO `bbox` entries of each image painted on the same plane. The
boxes are the label.

It is `png-coco-boxes-zip-i547` with the same urls and params, and three things changed:

- **A PNG with an alpha sample is read.** i547 raises on one. Here RGB and RGBA are both `zcyx` with
  c = R, G, B, and grey with or without alpha is `zyx`. The alpha is not a channel (see *Images*).
- **`parts`** (new): an annotation whose `segmentation` holds several polygons has a `bbox` around all of them.
  COCO Annotator exports two objects that were drawn under one annotation that way, and the `bbox` is then a
  box around both and everything between them. Such annotations raise until `parts` says what is painted.
- The natural order takes only decimal digits for numbers (a name with `²` in it raised in i547).

Other readers do not fit such a set: `png-coco-folder-boxes-zip-canvas-i429` reads RGBA but takes every PNG of
a folder (it raises on one that the COCO file does not list) and never leaves a box out;
`png-coco-boxes-zip-canvas-glob-i411`, `jpeg-coco-boxes-zip-sizes-i486` and `jpeg-coco-boxes-zip-canvas-i425`
have i429's rule for unlisted files; the `*-coco-polygons*` readers paint polygons, not boxes.

- **URLs.** Two, in this order:
  1. the zip, a plain url. Its members are chosen by `images`, not by a `::<glob>` url, which raises.
  2. the COCO JSON: a plain url, or `<zip url>::<member>` (whole member name, no glob) for a file inside a zip.
- **`images`** (needed by every array): an `fnmatch` pattern over the zip's member names (`*` also crosses `/`)
  for the PNGs, e.g. `GFAP/train/*.png`.
- **Which image is which entry.** An `images[]` entry is the matched member that has the base name of its
  `file_name` (the name without folders, so `data/a.png` and `C:\data\a.png` are `a.png`). No other key of the
  entry names the file (COCO Annotator's `path` is not read).
  - A matched member that the COCO file does not list is not in the array.
  - A listed image without a matched member raises: the error names the missing ones and what the zip holds.
    The COCO file is taken at its word, so an array never has fewer planes than its file has images.
  - Two `images[]` entries with one file name or one `id` raise, as do an entry without a `file_name` or without
    a whole-number `id`, `height` and `width`, and two matched members with the base name of a listed image
    (one folder per array).
- **Planes.** The listed images in the natural order of their file names: digit runs compare as numbers, so
  `im2.png` comes before `im10.png`. An array of images and an array of boxes that are given the same urls,
  `images` and `size` hold the same file in the same plane.
- **`size`**: `[height, width]`. The array holds the listed images of that size, as `images[]` state it; one
  array per size, nothing padded or resampled. Needed only when the listed images differ in size.
- **Images** (no `boxes`): 8- or 16-bit PNG, grey or RGB, with or without an alpha sample, decoded by libpng
  (`imagecodecs`). `uint8` or `uint16`, the colour samples as stored (no gamma, no background colour applied).
  - **An alpha sample is not a channel of the array.** The harness takes every c plane for a picture and crops
    it as raw, and an alpha plane is none. It is read as the file's statement of where its picture is, as
    `png-coco-folder-boxes-zip-canvas-i429` reads it: **a pixel of alpha 0 is 0 in every colour sample**,
    whatever colour the file stores under it; a pixel of any other alpha has the colour samples the file stores
    (PNG stores them not multiplied by alpha, and they are not multiplied here). The alpha itself is not in the
    array. Where every alpha is the maximum, as in the example, the array is the file's R, G, B unchanged.
  - The array's bit depth and colour samples are the first image's, read from its header at open. At `read`,
    an image of another bit depth, or grey among RGB, raises; an RGB file among RGBA files does not (both are
    R, G, B). An image whose height and width are not what its `images[]` entry says raises (the array's shape
    and the boxes are placed by that entry).
  - A palette PNG, 1-, 2- or 4-bit samples, and a `tRNS` chunk (which decodes to a sample the header does not
    announce) raise, saying what the file is.
- **Boxes** (`boxes`): `zyx`, `uint16`, 0 where no box is.
  - `boxes: instance` fills each box with its 1-based number among its image's annotations, in `annotations[]`
    order (ids restart in every plane).
  - `boxes: semantic` fills it with its class. Without `classes` that is its `category_id`, which must be an
    id of `categories[]` in 1..65535. With `classes`, a list of category names, it is the 1-based position of
    the box's category in the list (for files that number their categories from 0). Each name must be the name
    of exactly one category, and a box whose category the list does not name raises.
  - A `bbox` is read as COCO defines it, `[x, y, width, height]` in the image's pixels, x right and y down from
    the top left corner. It covers **the pixels whose centre lies in it**: rows
    `[ceil(y - 0.5), ceil(y + height - 0.5))`, columns `[ceil(x - 0.5), ceil(x + width - 0.5))`, which moves
    each edge to the nearest pixel edge. A whole-number `[x, y, w, h]` is rows `y .. y+h-1`, columns
    `x .. x+w-1`.
  - A box that reaches past its image is cut to it. A box that then **covers no pixel** raises: one of width
    or height 0, one wholly outside the image, one between pixel centres. The error names every such box of the
    array with its `bbox`, its image, its number there and which of the three it is. `empty: drop` leaves them
    out. A dropped box keeps its instance number, which no pixel then has. A `bbox` that is not four finite
    numbers, or has a negative width or height (corner pairs read as a size), always raises.
  - **`parts`.** An annotation whose `segmentation` is a list of more than one polygon raises, and the error
    names each with its `bbox` and the `[x, y, width, height]` around each of its polygons. Look at them:
    - `parts: split` where the polygons are objects of their own (far apart, each the size of an ordinary
      box). The box around each polygon is painted instead of the `bbox`, read as a `bbox` is. With
      `boxes: instance` the first polygon's box has the annotation's number and each further one a new number
      after the image's last annotation (in `annotations[]` order, then polygon order), so the number of every
      annotation is the same with and without the param. With `semantic` all have the annotation's class. A
      polygon's box that covers no pixel goes the way of `empty`. A polygon that is not a flat list of x, y
      pairs raises.
    - `parts: hull` where they are pieces of one object (COCO's own use of several polygons, an object cut by
      something in front of it). The `bbox` is painted as written and `segmentation` is not read.

    An annotation with one polygon, an RLE or no `segmentation` is its `bbox`; nothing else of `segmentation`
    is read, so a `bbox` that disagrees with its one polygon is painted as the `bbox`.
  - Boxes are painted largest first (by `width * height`), so where two overlap the smaller one is on top; of
    two equal boxes the later one in `annotations[]`. An overlapped pixel carries one value and the other
    box's claim to it is lost.
  - An image that the COCO file lists without annotations is an all-background plane. Annotations of images
    that are not in the array are not read. `area`, `iscrowd`, `isbbox` and every other key are ignored.
- **The labels are boxes, not masks.** The array says where a box was drawn, not where an object's outline is.
  Whether a binding may call that `instance` or `semantic` is a human's decision.
- **Open.** `open_array` reads the zip's directory and the COCO JSON. An array of images also fetches its
  first image's file (one zip member) for the header; an array of boxes fetches no PNG.
- **Access.** `plane`, for both. A PNG is one deflate stream, so an image is decoded whole whatever the
  region; the last plane built is kept, so the c planes of one image cost one fetch and one decode. A plane of
  boxes costs no bytes (the JSON was read at open); it is `plane` so that the harness may take it whole and look
  for an annotation on it.
- **Transport.** `io.list` for the zip's directory, `io.fetch` for the COCO file and for each PNG as
  `<zip>::<member>`: the harness asks for the member's own bytes in one request, inflates it and checks its
  CRC. Stored and deflated members read alike. Where a server gives no range (`NeedsFetch`), the zip is staged
  whole once and read from there.
- **Voxel size:** `None`. COCO states none, and a PNG's `pHYs` is a print density (100 dpi in the example's
  files, which Matplotlib wrote).

## Choosing params

Nothing has to be measured, and no other tool has to look into the files. Each error lists the choices:

- `images`: leave it out and the error lists what the zip holds as ready patterns with file counts, e.g.
  `'GFAP/*.json' (13), 'GFAP/test_03557/*.png' (137), 'GFAP/train/*.png' (4593)`. The `*.json` entries are
  the candidates for the second url. A pattern that matches nothing gives the same list, and so does one that
  misses images the COCO file lists, with their names.
- `size`: leave it out. When the listed images differ, the error lists every `[height, width]` that `images[]`
  state with the number of images of each, most images first; bind one raw (and its labels) per size.
- `boxes`: `instance` or `semantic`, from what the record says the annotation is; an array without it is the
  images. Any other value raises with the two.
- `classes`: bind `boxes: semantic` without it first. If a box has a `category_id` outside 1..65535, the error
  lists the file's categories as `id: name` and as a ready `classes` list in id order.
- `empty`: only when the error asks for it. It names every box that covers no pixel with the reason; look at
  them (a stray click without a size is dropped; a file whose every box lies outside its image has another
  coordinate convention and needs another reader).
- `parts`: only when the error asks for it. It gives every such annotation's `bbox` and the box around each
  of its polygons: `split` when those are ordinary boxes apart from each other, `hull` when they are pieces
  that together fill the `bbox`.

## Known limits

- An image is found by its base name only: a COCO file that lists two images of one name in two folders is
  not read.
- All listed images must be in the zip under `images`; a COCO file that lists images of several zips is not
  read.
- No palette PNG, no `tRNS`. Only the first image's header is read at open, so another kind or size in a later
  file is found when its plane is read.
- The alpha sample is not in the array. Partly transparent pixels keep their stored colour and are not blended
  with anything; the 0 of a pixel of alpha 0 cannot be told from a black pixel.
- Each image is decoded whole; reading a z range stacks that many planes in memory.
- The whole JSON is parsed at open, for the images as for the boxes, by every array that names it, and every
  box of a boxes array is kept in memory.
- The zip is a plain url: a zip nested in another zip is not read.
- More than 65,535 boxes on one image (instance), a `category_id` above 65,535 (semantic without `classes`) or
  more than 65,535 `classes` raise. No polygons are painted, no RLE, no keypoints.
- `parts` is one choice for a whole array: a file that holds both two-object annotations and objects in
  several pieces is not read rightly by either value.
- Interlaced PNGs were not exercised.
- Exercised on synthetic zips only: grey, grey with alpha, RGB and 16-bit PNGs, alpha 0 and partial alpha
  with colour stored under it, RGB among RGBA files, stored members, a COCO file of its own url, images of
  several sizes, `semantic` with `classes`, `parts: hull`, a polygon's box outside the image, and a server
  without Range. The example is deflated members of 8-bit RGBA PNGs of one size with alpha 255 throughout,
  one category of id 0, and whole-number and fractional boxes, on a host that answers Range.

## Example

`examples/figshare-6633029-astrocyte-ihc-boxes.yaml`: 500 x 500 patches of brightfield whole-slide scans of
human brain sections stained for GFAP or ALDH1L1, with a box around every astrocyte.

- Two zips, `GFAP.zip` (figshare file 42885691; 5,025 PNGs, 13 JSON) and `ALDH1L1.zip` (42885565; 3,705 PNGs,
  17 JSON). Each has the folders `train/`, `test_03557/`, `test_05019_cohort_1/` and `test_05019_cohort_2/`
  and, beside them, `train.json` and per test set one COCO file per annotator and a `_consensus` one. The
  binding has one raw per folder with `train.json` or the set's consensus file: 4593, 137, 200 and 95 planes
  (GFAP) and 3248, 189, 140 and 95 (ALDH1L1), each `3 x 500 x 500 uint8` with an instance label.
- **Unlisted PNGs.** `ALDH1L1/train/` holds 3,281 PNGs and `ALDH1L1/train.json` lists 3,248; the other 33
  (31 of slide 26707 and 2 of slide 26710, e.g. `26707_22_(40000, 29500, 500, 500).png`) are not in the array. The other seven
  files list every PNG of their folder. (Some annotator files list fewer, e.g. `GFAP/test_03557_junior_5.json`
  133 of 137; they are not bound.)
- **The PNGs** are 8-bit RGBA, 500 x 500, not interlaced, written by Matplotlib (chunks `IHDR`, `tEXt`
  Software, `pHYs` 3937 px/m, `IDAT`, `IEND`). In the 347 files decoded for it (all 137 of `GFAP/test_03557`
  and 30 evenly spaced planes of each other array) the alpha is 255 at every pixel, so the planes are the
  files' R, G, B unchanged.
- **The COCO files** are COCO Annotator exports: `images[]` with `file_name` (no folder), `path` (the member
  name), `width`, `height` 500; one category, id 0 `glia`; annotations with `bbox`, `area`, `isbbox` and a
  `segmentation`. Boxes are whole numbers or fractions (2,648 fractional ones in `GFAP/train.json`, 12,754 in
  `ALDH1L1/train.json`), and some reach past the image by up to 14 pixels (150 and 816 in the two train files,
  11 in `ALDH1L1/test_05019_cohort_1_consensus.json`); they are cut to it.
- **One box without pixels:** annotation 683 of `GFAP/test_03557_consensus.json`, `bbox [0.0, 0.0, 0.0, 0.0]`,
  `area` 0, the first of 8 on `21_05_11_104_12_I_GFAP_1_500_mwcitr_level_2_000040_(150000, 348000, 500,
  500).png` (plane 68). Its polygon is a box from x 499.8 to 516, beyond the patch's last pixel centre, so
  nothing of it lies on the patch. That label has `empty: drop`; the plane carries the other seven as 2..8.
- **Two cells under one annotation:** 15 annotations of four consensus files have two rectangles in
  `segmentation` and a `bbox` around both: 198 and 403 (`GFAP/test_03557_consensus.json`), 365, 593, 630 and
  634 (`GFAP/test_05019_cohort_2_consensus.json`), 60 and 349 (`ALDH1L1/test_03557_consensus.json`), 292, 576,
  654, 745, 1011, 1216 and 1265 (`ALDH1L1/test_05019_cohort_2_consensus.json`). Each rectangle has the size of
  an ordinary box (11 to 40 pixels a side) and the pairs lie up to 425 pixels apart: annotation 1011 has
  `bbox [0.0, 0.0, 452.0, 265.0]`, half the patch, around rectangles of 13 x 27 and 27 x 19 pixels. Those four
  labels have `parts: split`, which paints the 30 rectangles. The train files and the two `cohort_1`
  consensus files have no such annotation and do not set it.
- Every other annotation has one polygon. It is an axis-parallel rectangle in all but 93 of them (75 in the
  consensus files, 18 in the train files), which have another outline of 3 to 15 corners; the `bbox` is
  painted, whatever the polygon. Annotation 242 of `ALDH1L1/test_05019_cohort_2_consensus.json` is a
  triangle with `bbox [403.0, 80.0, 1.0, 1.0]`, a stray click, and is painted as its one pixel.
- 58 planes have no box (45 of `ALDH1L1/train`, 13 of `GFAP/test_05019_cohort_1`): patches without an
  astrocyte, which the files list without annotations.

See the binding's `reasons` for what was read from the host and compared.
