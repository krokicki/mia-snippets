# coco-zip-canvas-category-boxes-krokicki-474

Reads the **bounding boxes of MS COCO JSON files** that lie in a zip beside **JPEG images of differing height
and width**, as label planes of one shape: one image per z plane (`zyx`, `uint32`), the boxes of the named
categories filled with instance ids. **A label only.** The images are read by `jpeg-zip-canvas-glob`, and this
snippet puts each image's boxes on the plane, and at the place on it, where that reader puts the image.

Written for Zenodo 14327165 (malaria-infected red blood cells in rouleaux): 291 smear images of 268 different
sizes in three folders (`train_images/`, `val_images/`, `test_images/`), each with the COCO file of its split
beside the JPEGs (`train.json`, `val.json`, `test.json`), two categories, 5,129 boxes.

What the other COCO readers do not do for such a set:

- `coco-json-polygons` and `coco-url-polygons-krokicki-30` draw each image's annotations on the image's own
  grid and refuse images of differing height and width.
- `jpeg-zip-canvas-coco-boxes-krokicki-367` does put boxes on a canvas, but it reads **one** COCO file per
  array and has no choice of category: its instance numbers run over every category of an image. Here the
  COCO files are several, their image ids restart at 1 in every file, and a binding wants one array per class.

**The planes hold pixels the files do not state.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). `jpeg-zip-canvas-glob` puts an image of `h x w` unchanged at row
`(height - h) // 2` and column `(width - w) // 2`; this snippet moves the image's boxes by the same offset, and
the rest of the plane is 0. See *What the fill means*.

## What is read

- **URL.** One url, the zip, as the raw's binding gives it: a plain `<zip url>`, or
  `<outer zip url>::<inner zip member>` for a zip nested in another. The images' pattern and the COCO members'
  names are params and not `::` parts of the url, so that the url is one download for `harness fetch` and
  `stage`, the same one as the raw's. Several urls, or a url with a glob, raise.
- **`glob`** is the raw's `glob`: an `fnmatch` pattern over the zip's member names (`*` also crosses `/`).
  Every match is one z plane, sorted by name as strings (`test_images/353.jpeg`, ..., `train_images/1.jpeg`,
  `train_images/10.jpeg`, `train_images/100.jpeg`, ...): the rule and the order of `jpeg-zip-canvas-glob`, so
  the two arrays hold the same file in the same plane when they are given the same `glob`. **Without `glob`, or
  with one that matches nothing, open raises and lists the zip's folders** with the number of files of each
  extension in them.
- **`coco`** names the zip members that hold the COCO files: a list of member names or of `fnmatch` patterns
  over the member names (one string is taken as a list of one). **Without it, or with a pattern that matches no
  member, open raises and lists the zip's `.json` members** with their sizes. Each file needs `images`,
  `annotations` and `categories` lists; a matched member that is not such a document raises, naming it (a
  bare `*.json` also takes in macOS sidecars such as `__MACOSX/SET/._train.json`).
- **Which entry is an image's.** The `images[]` entry whose `file_name` is the member's name or the end of its
  path: `326.jpeg` and `val_images/326.jpeg` both name the member `SET/val_images/326.jpeg`. When several COCO
  files have such an entry (the same file name in two splits), the file in the image's own folder is the one,
  or else the one in the nearest folder above it; when that does not decide, open raises. Every matched image
  needs an entry, and a file without one raises at open, naming the files: without an entry nothing states its
  size or whether it has boxes. Entries of files that are not in the array are ignored, and so are their
  annotations. A COCO file named by `coco` that has no entry for any image of the array raises: a file that
  annotates nothing here is a mistake in `coco` or in `glob`.
- **Image ids belong to their file.** An annotation is one of the image whose `id` is its `image_id` *in the
  same COCO file*. Ids may repeat from file to file (here each split counts from 1).
- **Sizes come from the COCO files.** An image's height and width are its entry's `height` and `width`, so open
  reads the zip's directory and the COCO members and **no image**, and still knows every plane's place.
- **The size is checked against the JPEG when a plane is read.** The raw reader centres an image by the JPEG's
  size and this snippet centres its boxes by the entry's, so the two must be the same. The first read of a
  plane reads the start of its JPEG, up to the frame header (SOF), which states height and width, and raises
  when they are not the entry's, naming both. Nothing is decoded. A member that does not start as a JPEG raises
  there too.
- **`canvas: [height, width]`** is the raw's `canvas`: the shape of every plane, at least the largest height
  and the largest width among the array's images. **Without `canvas`, open raises with what the COCO files
  state**: the number of images, the range of heights and widths, the three highest and the three widest images
  with their sizes, the canvas that holds them all and the share of that array that would be fill, e.g.
  `the 291 images matched are 2284 to 2452 high and 2278 to 2452 wide by their images[] entries (268 different
  sizes, height x width; the highest: 204.jpeg 2452x2450, ...; the widest: 197.jpeg 2435x2452, ...), so the
  canvas that holds them all is [2452, 2452], and 7.8% of that array would be fill`. A canvas smaller than an
  image raises at open with the same account and the images that do not fit; nothing is ever cropped. A larger
  canvas is taken as given.
- **`categories`** lists the names of the categories whose boxes are read. Boxes of other categories are
  neither painted nor numbered. **Without it open raises and lists what the files offer** over the array's
  images, e.g. `'WBC' (id 1; 130 annotations on 97 images), 'Parasite' (id 2; 4999 annotations on 291 images)`.
  A name must be exactly one category of every COCO file used (its id may differ from file to file, the name
  decides); a name that is not raises with that file's categories and the same list. For one label array per
  class, bind the url once per category. To read every class into one array, list them all.
- **Boxes.** Only an annotation's `image_id`, `category_id` and `bbox` are read; `segmentation`, `area` and
  `iscrowd` are not.
  - **`bbox` is COCO's own `[x, y, width, height]`**, in pixels of the image, x to the right and y down from
    its top left corner, where pixel (row r, column c) covers `[c, c + 1) x [r, r + 1)`.
  - **A pixel belongs to a box when its centre lies in it**: columns `ceil(x - 0.5)` to `ceil(x + width - 0.5)`
    (exclusive), rows likewise. That is what a polygon reader that tests pixel centres
    (`coco-url-polygons-krokicki-30`) fills for the rectangle, and the rule of
    `jpeg-zip-canvas-coco-boxes-krokicki-367`. A box so thin that it holds no pixel centre keeps the one pixel
    under its middle.
  - A box reaching over the image's edge is cut to the image. A box of a chosen category that lies wholly
    outside its image, a `bbox` that is not four finite numbers, and a width or height that is not positive
    raise at open, naming the annotation.
  - **Values** (`uint32`): each box holds its 1-based number among its image's annotations of the chosen
    categories, in `annotations[]` order (not the annotation's `id`, which runs over all images of a file).
    Numbers start again at 1 on every plane.
  - **Overlap.** Boxes are painted largest first (by the pixels they fill), so where two overlap the smaller
    one is on top; among boxes of as many pixels the later one in `annotations[]` is on top.
  - **0** is everything else: the image outside its boxes, the plane around the image, and the whole plane of
    **an image without a box of the chosen categories**, which is not an error.
- **Voxel size:** `None`. COCO states none and a JPEG's JFIF density is a print size.
- **Access:** `plane`. A read builds only the region it is asked for, never a whole canvas for a box. `plane`
  tells the harness that it may take a whole label plane, which it does to aim crops at annotations.
- **Bytes.** A zip that `io.open` can read by range is read that way: its directory and the COCO members at open
  (deflated members are inflated and CRC-checked by `zipfile`), and at the first read of each plane the start of
  that plane's JPEG member: one of `io`'s 1 MiB blocks (two when the header lies across their border), the one
  the raw's read of the same plane starts with. The boxes themselves cost no bytes after open. When the server
  ignores Range, or the zip is a deflated member of an outer zip, the whole zip is staged with `io.fetch` at
  open.

## What the fill means

- The 0 around an image's rectangle is not data. In a label it reads like background, but there it means "no
  image", not "no object". The image's extent can be recomputed from its `images[]` height and width and the
  canvas.
- The harness draws crops anywhere on the canvas, so a crop near a plane's edge shows part of an image with
  black beside it, and its label is 0 there.
- The planes are independent images. z is the order of the member names, and position on the canvas means
  nothing.

## Choosing params

Nothing here needs `harness describe`: the snippet's own errors say what the zip and the COCO files offer. The
raw comes first, since the label takes its `glob` and `canvas` from it; if the raw's canvas is not known yet,
this snippet's error states it. Each step is one `harness smoke`, and none of them reads an image.

1. The zip's url with no params: the error lists the zip's folders and the files in them. Choose `glob`, the
   raw's.
2. With `glob`: the error lists the zip's `.json` members. Choose `coco`.
3. With `glob` and `coco`: one error states the sizes with the canvas that holds them all, and the categories
   with their annotation counts. Give `canvas` (to the raw too) and `categories`.
4. The harness checks that the label's shape is the raw's, which fails when their `glob` or `canvas` differ.
   Write them once in the binding and refer to them (YAML anchors), as the example does.

## Known limits

- **The labels are boxes, not masks**: the rectangle someone drew around an object, not its outline. Whether a
  binding may call that `instance` is a human's decision (see the example binding's `reasons`).
- Instance ids only. There is no semantic form (category ids as values); with one array per category the
  binding's `label_key` names the class.
- Only `bbox` is read. Polygons and RLE masks in `segmentation` are ignored, also where they are finer than the
  box; `coco-url-polygons-krokicki-30` rasterises polygons (for images of one size).
- `bbox` is taken as `[x, y, width, height]`. A file that writes corners there (`[x1, y1, x2, y2]`, as some
  exports do) reads as boxes that are too large; nothing in the file says which it is, so check it on the
  pixels. `svs-coco-boxes-i308` has a param for corners.
- The size check compares height and width only. An EXIF orientation is not looked at: the raw reader does not
  apply one, so boxes drawn in a tool that did are misplaced, which the check notices only when it changes the
  size (a quarter turn of an image that is not square).
- The size check happens when a plane is read, not at open: an entry whose size is not its JPEG's raises at
  the first read of that plane.
- The pairing with the raw rests on both arrays being given the same url, `glob` and `canvas`. The snippet
  cannot see the raw's binding; the harness compares the shapes only.
- One zip per array (`jpeg-zip-canvas-glob` also takes several). No `exclude`: the label holds every file the
  raw's `glob` matches.
- A box lying wholly under smaller ones leaves no pixel, so its number is unused on that plane.
- The COCO members are read and parsed at every open (once per label array of the binding; 3.2 MB of JSON in
  the example).
- Reading a z range stacks that many regions in memory.
- Tested on real data with baseline three-component JPEGs in a plain zip URL with deflated members, three COCO
  files, fractional `bbox` values, none over an edge. Frame headers other than SOF0 (a progressive JPEG's SOF2),
  long APP segments, boxes over the edge, thin boxes, the same file name in two splits, category ids that differ
  between files, nested zips and a server without Range were exercised on synthetic zips only.

## Example

`examples/zenodo-14327165-malaria-rouleaux-rbc-coco.yaml`: 291 brightfield smear images
(`ROLEX_COCO_V4_TWO_CLASSES/{test,train,val}_images/<n>.jpeg`, 30 + 232 + 29) and the three COCO files beside
them (538 + 4,165 + 426 annotations; categories 1 `WBC`, 2 `Parasite`) in one 320.8 MB zip on Zenodo.

- raw 0 (`jpeg-zip-canvas-glob`): the 291 images, 2284x2278 to 2452x2452 (height x width), canvas
  `[2452, 2452]`: `(291, 3, 2452, 2452)`, 7.8% fill.
- label 0: `categories: [Parasite]`, 4,999 boxes, 1 to 55 on every image. Label 1: `categories: [WBC]`, 130
  boxes on 97 images. Both `(291, 2452, 2452)`, `uint32`.

What was tested:

- **Every plane against a separate decoding.** The whole zip was downloaded (320,825,680 bytes) and all 291
  JPEGs decoded on their own: each is baseline, three-component, 8-bit, without EXIF, and has exactly the
  height and width its `images[]` entry states. With that zip on the harness's range server, all 291 planes of
  the raw were read through `jpeg-zip-canvas-glob` and compared: each holds its file's pixels at rows
  `(2452 - h) // 2`, columns `(2452 - w) // 2` and 0 elsewhere. All 291 planes of both label arrays were
  compared with boxes painted by a separately written rule (masks from pixel centres, from a separate reading
  of the three JSON files) at the same offset: no difference, in whole planes and in regions.
- **The boxes on the file.** In all 5,129 annotations `segmentation` is one 4-corner polygon, the same
  rectangle as `bbox`, `area` is `bbox[2] * bbox[3]` rounded down, and no box leaves its image: `bbox` is
  `[x, y, width, height]`, and reading the polygons would give the same pixels.
- **The boxes on the pixels.** Drawn over `val_images/326.jpeg`, each Parasite box frames a stained dot inside
  a red cell.
- **What the labels hold.** Parasite: 4,999 boxes, 8 to 108 px on a side, 0.26% of the images' pixels, 4
  overlapping pairs. WBC: 130 boxes, 68 to 242 px on a side, 0.16% of the pixels, 1 overlapping pair, 194 planes
  of 0. No box is hidden under others, so every number keeps pixels.
- **From Zenodo through the harness's `io`:** `harness smoke` of the example binding (ok, the shapes above;
  see the pull request), the smoke runs that choose the params (no params, `glob`, `glob` and `coco`), whose
  errors are the ones quoted above, and `harness crop --n 4` with `harness preview` (4 crops made, none
  rejected; the overlay shows a Parasite box around a dotted red cell).
- **Synthetic zips over the harness's range server** cover the rest: regions with steps and negative indices,
  every error and its list, two splits whose image ids restart, the same file name in two splits, a file name
  with a folder, category ids that differ between files, boxes over the edge, overlap order, thin boxes, a JPEG
  whose size is not its entry's, a member that is not a JPEG, a SOF2 frame header and long APP segments, that a
  plane's read fetches the start of its JPEG (one request) and not the JPEG, nested zips (stored and deflated)
  and a server without Range.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
