# png-coco-boxes-zip-i547

Reads a zip of PNG images and an MS COCO JSON that lists **some or all of them**, as one array: the images that
the JSON lists, one image per z plane, and the COCO `bbox` entries of each image painted on the same plane. No
`segmentation` is needed: the boxes are the label.

It is `jpeg-coco-boxes-zip-sizes-i486` for PNGs, with two rules changed:

- **The COCO file chooses the planes.** i486 takes every member that `images` matches and raises when the COCO
  file does not list one. Here `images` only says where the PNGs lie; the planes are the `images[]` entries, and
  a matched PNG that the file does not list is left out. One folder of images with a COCO file per split
  (`train.json`, `val.json`, `test.json`), which no member pattern can tell apart, is one array per file.
- **`empty: drop` also leaves out a box without width or height.** i486 always raises on one. Here every box
  that covers no pixel (zero width or height, outside the image, between pixel centres) is named in one error
  and left out with `empty: drop`; the other boxes of its image are painted.

Other readers do not fit such a set: `jpeg-coco-boxes-zip-canvas-i425` is JPEG-only with i486's rule,
`svs-coco-boxes-i308` paints one image per array, `coco-json-polygons-i480`, `coco-url-polygons-krokicki-30` and
`tiff-coco-polygons` need polygons, and `png-zip-json-boxes-krokicki-281`, `png-csv-boxes-table` and
`png-zip-csv-path-boxes-krokicki-124` read tables that are not COCO.

- **URLs.** Two, in this order:
  1. the zip, a plain url. Its members are chosen by `images`, not by a `::<glob>` url, which raises: the
     harness's `fetch` fetches every binding url, and the zip is one download in large pieces where a member
     glob is one request per file.
  2. the COCO JSON: a plain url, or `<zip url>::<member>` (whole member name, no glob) for a file inside a zip.
- **`images`** (needed by every array): an `fnmatch` pattern over the zip's member names (`*` also crosses `/`)
  for the PNGs, e.g. `data/images/*.png`.
- **Which image is which entry.** An `images[]` entry is the matched member that has the base name of its
  `file_name` (the name without folders, so `data/a.png` and `C:\data\a.png` are `a.png`).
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
- **Images** (no `boxes`): 8- or 16-bit grey or RGB PNG, decoded by libpng (`imagecodecs`).
  RGB is `zcyx` with c = R, G, B; grey is `zyx`. `uint8` or `uint16`, the samples as stored (no gamma, no
  background colour applied).
  - The array's bit depth and samples are the first image's, read from its header at open. At `read`, an image
    of another kind raises, as does one whose height and width are not what its `images[]` entry says (the
    array's shape and the boxes are placed by that entry).
  - A palette PNG, one with an alpha sample or a `tRNS` chunk, and 1-, 2- or 4-bit samples raise, saying what
    the file is.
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
    out. A dropped box keeps its instance number, which no pixel then has, so a box's number does not depend
    on the params. A `bbox` that is not four finite numbers, or has a negative width or height (corner pairs
    read as a size), always raises.
  - Boxes are painted largest first (by `width * height` of the `bbox`), so where two overlap the smaller one
    is on top; of two equal boxes the later one in `annotations[]`. An overlapped pixel carries one value and
    the other box's claim to it is lost.
  - An image that the COCO file lists without annotations is an all-background plane. Annotations of images
    that are not in the array are not read. `segmentation`, `area`, `iscrowd` and every other key are ignored.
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
  CRC, and keeps it in the dataset cache. Stored and deflated members read alike. Where a server gives no
  range (`NeedsFetch`), the zip is staged whole once and read from there.
- **Voxel size:** `None`. COCO states none, and a PNG's `pHYs` is a print density (96 dpi in the example's
  files). A PNG may state a pixel size in a text chunk, as most of the example's do (below), but not all files
  of an array need state it, and the snippet would have to read every file to know: an array of many files
  states none, and the size is written here for a person to put in the record.

## Choosing params

Nothing has to be measured, and no other tool has to look into the files. Each error lists the choices:

- `images`: leave it out and the error lists what the zip holds as ready patterns with file counts, e.g.
  `'data/annotations/*.csv' (250), 'data/images/*.png' (250), 'data/splits/*.json' (3)`. A pattern that matches
  nothing gives the same list, and so does one that misses images the COCO file lists, with their names.
- `size`: leave it out. When the listed images differ, the error lists every `[height, width]` that `images[]`
  state with the number of images of each, most images first; bind one raw (and its labels) per size.
- `boxes`: `instance` or `semantic`, from what the record says the annotation is; an array without it is the
  images. Any other value raises with the two.
- `classes`: bind `boxes: semantic` without it first. If a box has a `category_id` outside 1..65535, the error
  lists the file's categories as `id: name` and as a ready `classes` list in id order.
- `empty`: only when the error asks for it. It names every box that covers no pixel with the reason; look at
  them (a stray click without a size is dropped; a file whose every box lies outside its image has another
  coordinate convention and needs another reader).

## Known limits

- An image is found by its base name only: a COCO file that lists two images of one name in two folders is
  not read.
- All listed images must be in the zip under `images`; a COCO file that lists images of several zips is not
  read.
- Grey and RGB PNGs of 8 or 16 bits only; no palette, alpha or `tRNS`. Only the first image's header is read
  at open, so another kind or size in a later file is found when its plane is read.
- Each image is decoded whole; reading a z range stacks that many planes in memory.
- The whole JSON is parsed at open, for the images as for the boxes, by every array that names it, and every
  box of a boxes array is kept in memory.
- The zip is a plain url: a zip nested in another zip is not read.
- More than 65,535 annotations on one image (instance), a `category_id` above 65,535 (semantic without
  `classes`) or more than 65,535 `classes` raise. No polygons, RLE or keypoints.
- Interlaced PNGs were not exercised.
- Exercised on synthetic zips only: grey and 16-bit PNGs, stored members, a COCO file of its own url, images
  of several sizes, `semantic` with and without `classes`, fractional box edges, boxes outside the image, and
  a server without Range. The example is deflated members of 8-bit RGB PNGs with whole-number boxes, one
  category and one size, on a host that answers Range.

## Example

`examples/mendeley-2bfcpc6bpj-stomadetector-maize-imprints.yaml`: leaf imprints of maize, brightfield, 10x
(Olympus BX61, DP26 camera), with a box around every stoma.

- `data.zip` (1,503,148,375 bytes, 507 files): 250 PNGs in `data/images/` (`im000.png` .. `im249.png`), and
  three COCO files in `data/splits/`: `train.json` (150 images, 6,546 annotations), `val.json` (50; 2,202) and
  `test.json` (50; 2,045). Every PNG is listed by exactly one of the three, so the binding has three raws of
  150, 50 and 50 planes, each with an instance label.
- All 250 PNGs are 8-bit RGB, 2448 x 1920, not interlaced (every header read), 4.0 to 7.8 MB, deflated in
  the zip.
- The COCO files have `id`, `image_id`, `category_id`, `area`, `bbox` and `iscrowd` only, one category (id 1,
  named `Stoma` in train and val and `S` in test), and whole-number boxes whose `area` is `width * height`.
- `val.json` holds one box without a size: annotation 51 of `im003.png`, `bbox [1543, 1919, 0, 0]`, `area` 0,
  the last of that image's 51. The val label has `empty: drop`; `im003.png`'s plane carries its other 50 boxes
  as 1..50. No other box of the three files covers no pixel.
- No box reaches the last column or row: the largest `x + width` is 2447 and the largest `y + height` 1919
  (242 and 472 boxes end exactly there, none at 2448 or 1920), so boxes at the right and bottom edge were cut at
  the last pixel's coordinate and are one pixel short of the image's edge. They are painted as written.
- 306 pairs of boxes of one image overlap (185, 59, 62); the smaller box is on top.

**Pixel size, for the record.** 176 of the 250 PNGs carry the microscope's OME-XML as a `comment` text chunk
(171 as `zTXt`, all read; 5 as `iTXt`, `im023.png` read), and each one read states
`PhysicalSizeX = PhysicalSizeY = 0.34484509524022738 µm` for `SizeX 2448, SizeY 1920`: **344.845 nm per pixel**
in y and x, which is 3.45 µm at the camera under the `CalibratedMagnification` 10.0045 of the same comment. The
other 74 PNGs have no chunk but `IHDR`, `IDAT` and `IEND` and state nothing; they have the same size, and the
paper describes one microscope and objective for all images. Each of the three arrays holds files of both kinds
(105 of 150, 34 of 50 and 37 of 50 state the size), so the snippet reports `None` and a person decides whether
344.845 nm holds for all. The record's `voxel_size_nm` is null: its search did not look into the text chunks.

See the binding's `reasons` for what was read from the host and compared.
