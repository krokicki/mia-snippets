# jpeg-zip-canvas-coco-boxes-krokicki-367

Reads a set of **JPEG pictures that differ in height and width**, members of one zip, together with the
**bounding boxes** that one **MS COCO JSON in the same zip** holds for them, as arrays of one shape: one picture
per z plane with red, green and blue as the c axis (`zcyx`, `uint8`), and, with `params.boxes`, each picture's
`bbox` annotations as filled boxes on the same plane (`zyx`). Written for ParasitoBank (Mendeley Data
725hpzpwzf): 779 microscope fields of 709 different sizes and one `ParasitoBank.json` with 1,620 boxes and no
`segmentation`.

It joins what three snippets do separately: `jpeg-png-zip-canvas-glob-krokicki-65` (pictures of many sizes on a
canvas, no labels), `svs-coco-boxes-i308` (COCO boxes, one image per array) and `coco-url-polygons-krokicki-30`
(many COCO images per array, but polygons and one size). With those, this dataset needs one raw and one label
entry per picture.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). A picture's pixels sit unchanged in the centre of its plane, its boxes are moved
by the same offset, and the rest of the plane is 0. See *What the fill means*.

## What is read

- **URL.** One url, the zip: a plain `<zip url>`, or `<outer zip url>::<inner zip member>` for a zip nested in
  another. The pictures' pattern and the JSON's name are params and not `::` parts of the url, so that the url is
  one download for `harness fetch` and `stage`.
- **`glob`** picks the JPEGs: an `fnmatch` pattern over the zip's member names (`*` also crosses `/`); every
  match is one z plane, sorted by name as strings (`parasiteField1`, `parasiteField10`, `parasiteField100`, ...).
  Anchor it at the pictures' folder. **Without `glob`, or with one that matches nothing, open raises and lists
  the zip's folders** with the number of files of each extension in them.
- **`exclude`** leaves files of `glob` out: one `fnmatch` pattern over the whole member names or a list of them.
  It is how a set is split by size: the few pictures much larger than the rest go into an array of their own
  (their names as its `glob`), so that they do not make every other plane mostly fill. A pattern that matches no
  file of `glob` raises.
- **`coco`** names the zip member that holds the COCO JSON. **Without it, or with a name the zip does not hold,
  open raises and lists the zip's `.json` members** with their sizes. The document needs `images` and
  `annotations` lists; `categories` is needed for `boxes: semantic` only.
- **Which entry is a picture's.** The `images[]` entry whose `file_name` is the member's name or the end of its
  path: `parasiteField1.jpg` and `images/parasiteField1.jpg` both name the member
  `parasitoBank/images/parasiteField1.jpg`. Every matched file needs exactly one entry; a file without one
  raises at open, naming the files (leave them out with `exclude`): without an entry the COCO file states
  neither its size nor whether it has boxes. Entries of files that are not in the array are ignored, and so are
  their annotations. Two entries of one `file_name`, one entry for two matched files, and one `id` for two
  matched files raise.
- **Sizes come from the COCO file.** A picture's height and width are its entry's `height` and `width`, so open
  reads the zip's directory and the JSON and **no picture**, and still knows every plane's place. When `read`
  decodes a picture it compares the JPEG's size with the entry's and raises when they differ, naming both: the
  boxes are stated on the entry's grid, so a JPEG of another size (a transposed entry, an EXIF rotation applied
  by the annotation tool) would have its boxes in the wrong place.
- **`canvas: [height, width]`.** The shape of every plane; at least the largest height and the largest width
  among the array's pictures. A picture of `h x w` occupies rows `(height - h) // 2` to `+ h` and columns
  `(width - w) // 2` to `+ w`; every other pixel is 0. **Without `canvas`, open raises with what the COCO file
  states**: the number of pictures, the range of heights and widths, the three highest and the three widest
  pictures with their sizes, the canvas that holds them all, and the share of that array that would be fill,
  e.g. `... the highest: parasiteField52.jpg 4239x4246, parasiteField363.jpg 2269x2255, ...; ... so the canvas
  that holds them all is [4239, 4246], and 74.8% of that array would be fill`. A canvas smaller than a picture
  raises at open with the same account and the pictures that do not fit; nothing is ever cropped. A larger
  canvas is taken as given.
- **Pictures (no `boxes`).** `zcyx`, c = 0, 1, 2 for red, green, blue, `uint8`. Baseline or progressive JPEG as
  `imagecodecs.jpeg_decode` returns it (YCbCr converted to RGB by libjpeg). A one-component (grey) JPEG is given
  as R = G = B, so the array keeps one c axis. A four-sample or 12-bit JPEG raises, and so does a matched file
  that does not start as a JPEG (`FF D8 FF`), at read.
- **Boxes (`boxes: instance` or `semantic`).** `zyx`. Only an annotation's `image_id`, `bbox` and, for
  `semantic`, `category_id` are read; `segmentation`, `area` and `iscrowd` are not.
  - **`bbox` is COCO's own `[x, y, width, height]`**, in pixels of the picture, x to the right and y down from
    its top left corner, where pixel (row r, column c) covers `[c, c + 1) x [r, r + 1)`.
  - **A pixel belongs to a box when its centre lies in it**: columns `ceil(x - 0.5)` to `ceil(x + width - 0.5)`
    (exclusive), rows likewise. For whole numbers that is exactly columns `x` to `x + width`. COCO boxes are
    often whole numbers that went through a float (ParasitoBank's are, e.g. `1036.999232`, `130.000384`), and
    this rule gives the whole number back, where moving every edge outwards would add a pixel on about half of
    the edges. A box so thin that it holds no pixel centre keeps the one pixel under its middle.
  - A box reaching over the picture's edge is cut to the picture. A box that lies wholly outside it, a `bbox`
    that is not four finite numbers, and a width or height that is not positive raise at open, naming the
    annotation.
  - **`instance`** (`uint32`): each box holds its 1-based number among its picture's annotations, in
    `annotations[]` order (not the annotation's `id`, which runs over all pictures). Numbers start again at 1 on
    every plane.
  - **`semantic`** (`uint8`, or `uint16` when `categories[]` has an id above 255): each box holds its
    `category_id`, the file's own id, not renumbered. An annotation whose `category_id` is not a positive
    whole-number `id` of `categories[]` raises and lists the categories: a box without a class has no semantic
    value, and 0 is background.
  - **Overlap.** Boxes are painted largest first (by `width * height` as stated), so where two overlap the
    smaller one is on top; among boxes of one area the later one in `annotations[]` is on top.
  - **0** is everything else: the picture outside its boxes, the plane around the picture, and the whole plane
    of **a picture without annotations**, which is not an error.
- **Voxel size:** `None`. COCO states none and a JPEG's JFIF density is a print size.
- **Access:** `plane` for both forms. A picture is decoded whole whatever the region (the last one decoded is
  kept, so its three c planes cost one decode); `read` then builds only the region it is asked for, never a whole
  canvas for a box. Boxes cost no bytes after open and are painted for the asked region only; `plane` tells the
  harness that it may take a whole label plane, which it does to aim crops at annotations.
- **Bytes.** A zip that `io.open` can read by range is read that way: its directory and the JSON member at open
  (deflated members are inflated and CRC-checked by `zipfile`), each picture's bytes when `read` asks, in `io`'s
  1 MiB blocks. When the server ignores Range, or the zip is a deflated member of an outer zip, the whole zip is
  staged with `io.fetch` at open.

## What the fill means

- The 0 around a picture is not data, and it cannot be told from data by its value. The picture's extent can be
  recomputed from its `images[]` height and width and the canvas.
- The harness draws crops anywhere on the canvas, so a crop near a plane's edge shows part of a picture with
  black beside it. A crop that holds no picture pixel is constant and the harness's content filter drops it.
- In a label array the fill is 0 like background. Around the picture it means "no picture", not "no object".
- Keep the canvas tight, and split a set whose sizes differ much: `exclude` the few large pictures and bind them
  as an array of their own. In the example one picture of 779 is twice the size of the others; one array would
  be 74.8% fill, two arrays are 19.5% and 0%.
- The planes are independent pictures. z is the order of the member names, and position on the canvas means
  nothing.

## Choosing params

Nothing here needs `harness describe`: the snippet's own errors say what the zip and the COCO file offer. Each
step is one `harness smoke`, and none of them reads a picture until the last.

1. The zip's url with no params: the error lists the zip's folders and the files in them. Choose `glob`.
2. With `glob`: the error lists the zip's `.json` members. Choose `coco`.
3. With `glob` and `coco`: the error states the sizes, the highest and the widest pictures, the canvas and its
   fill. If a few pictures stand out, put their names in `exclude` and run again for the canvas of the rest; bind
   the ones left out as a second array with their names as `glob`.
4. Give `canvas`. That array is the pictures; the same params with `boxes` are their labels (`pairs_with` the
   pictures). The harness checks that the two shapes agree, which fails when their params differ.
5. `boxes`: `semantic` for class ids, `instance` to tell apart boxes of one class that touch. A binding may give
   both.

## Known limits

- The fill, above. Pictures of one size need no canvas; `canvas` equal to that size adds nothing.
- **The labels are boxes, not masks**: the rectangle someone drew around an object, not its outline. Whether a
  binding may call that `instance` or `semantic` is a human's decision (see the example binding's `reasons`).
- Only `bbox` is read. Polygons and RLE masks in `segmentation` are ignored; `coco-url-polygons-krokicki-30`
  rasterises polygons.
- `bbox` is taken as `[x, y, width, height]`. A file that writes corners there (`[x1, y1, x2, y2]`, as some
  exports do) reads as boxes that are too large; nothing in the file says which it is, so check it on the
  pixels. `svs-coco-boxes-i308` has a param for corners.
- A picture's size is checked against the COCO file when it is read, not at open. A JPEG that differs raises
  then; the label array, which never opens a picture, does not notice by itself (the harness reads the raw first).
- An EXIF orientation is not applied: pixels are as stored. JPEG is lossy: values carry compression noise.
- A box lying wholly under smaller ones leaves no pixel, so its instance number is unused on that plane.
- The COCO member is read and parsed at every open (once per array of the binding; 0.64 MB in the example). One
  COCO file per array: a set split into several JSON files is one array per file.
- Each picture is decoded whole, and reading a z range stacks that many regions in memory.
- Tested on real data with baseline three-component JPEGs in a plain zip URL with deflated members, and with
  fractional `bbox` values, none over an edge. Grey JPEGs, boxes over the edge, thin boxes, ids above 255,
  string ids, `file_name` with a folder, nested zips and a server without Range were exercised on synthetic
  zips only.

## Example

`examples/mendeley-725hpzpwzf-parasitobank-stool-parasites.yaml`: ParasitoBank, 779 brightfield fields of stool
samples (`parasitoBank/images/parasiteField<n>.jpg`) and `parasitoBank/ParasitoBank.json` (779 images, 1,620
annotations, 13 categories with ids 1 to 13, every picture has 1 to 13 boxes) in one 1.03 GB zip.

- raw 0: 778 pictures, 1924x1958 to 2269x2476 (height x width), canvas `[2269, 2476]`: `(778, 3, 2269, 2476)`.
- raw 1: `parasiteField52.jpg` alone, 4239x4246, on a canvas of its own size: `(1, 3, 4239, 4246)`.
- Each raw has its boxes twice, `semantic` (`uint8`, category ids) and `instance` (`uint32`).

What was tested:

- **Every plane against a separate decoding.** The whole zip was downloaded (1,026,661,553 bytes) and all 779
  JPEGs decoded on their own: each is three-component 8-bit and has exactly the height and width its `images[]`
  entry states (one file, `parasiteField124.jpg`, carries EXIF, orientation 1). All 779 planes of the two raws
  were then read through the snippet and compared: each holds its file's pixels at rows `(H - h) // 2`, columns
  `(W - w) // 2` and 0 elsewhere, with no difference. All 779 planes of the four label arrays were compared with
  boxes painted by a separately written rule (masks from pixel centres): no difference, in whole planes and in
  regions.
- **The boxes on the pixels.** `bbox` is `[x, y, width, height]`: in all 1,620 annotations `area` is
  `bbox[2] * bbox[3]`, and no box leaves its picture read that way. Drawn over `parasiteField1.jpg`,
  `parasiteField2.jpg` and `parasiteField52.jpg`, each box frames one organism, also on the picture of twice the
  size.
- **What the labels hold.** 1,620 boxes on 779 planes, 1 to 13 per picture; 68 pairs of boxes overlap and none
  is hidden, so every instance number keeps pixels. The boxes cover 1.03% of the pictures' pixels. 5,400 of the
  6,480 box edges are within 0.01 of a whole number, the rest are fractional by 0.25 to 0.46.
- **From the S3 host through the harness's `io`:** `harness smoke` (ok, the shapes above; opening all six arrays
  and reading one patch cost 3.3 MB), the three smoke runs that choose the params (no params, `glob`, `glob` and
  `coco`; 1.2 MB for the last), and `harness crop --n 4` with `harness preview` (4 crops, two of them placed
  on an annotation).
- **Synthetic zips over the harness's range server** cover the rest: regions with steps and negative indices,
  `exclude`, every error and its list, grey JPEGs, boxes over the edge, overlap order, thin boxes, ids above
  255, string ids, `file_name` with a folder, a JPEG whose size is not its entry's, nested zips (stored and
  deflated) and a server without Range.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
