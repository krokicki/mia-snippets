# jpeg-voc-zip-canvas-krokicki-28

Reads a zip of JPEG images that **differ in height and width**, each with a Pascal VOC XML of its name, as
arrays of one shape: one image per z plane, and the XML's `<object>` boxes rasterised on the same plane.
`tiff-jpeg-voc-zip-glob` and `jpeg-xml-boxes-numbers` read such boxes but need every file of an array to have
one shape; `jpeg-zip-canvas-glob` puts images of differing size on a canvas but reads no boxes and has the
binding measure the canvas. This snippet does both and **measures the canvas itself**: a VOC XML states its
image's `<size>`, the XMLs are small, and a set's XMLs lie together in the zip, so reading all of them at open
is cheap (5,000 XMLs are 6.3 MB of the example's 1.04 GB zip).

**This snippet adds pixels the files do not hold.** Every plane is a canvas, the largest `<size>` height and
the largest `<size>` width among the array's XMLs. A file sits unchanged at the **top left** of its plane (file
pixel (y, x) is plane pixel (y, x), so a box's coordinates are plane coordinates) and the rest of the plane is
0, in the images and in the boxes. Nothing is cropped or resampled. See *What the fill means*.

- **URL.** One url: the zip (a plain URL; `<outer zip>::<inner zip member>` for a zip nested in another). The
  files inside it are chosen by params, not by a `::<glob>` url, which raises: the harness's `fetch` and `stage`
  fetch every binding url, and the zip is one download in a few large requests where two member globs would be
  one request per file (14,000 for the example).
- **`images`, `annotations`** (both needed by every array). `fnmatch` patterns over the zip's member names (`*`
  also crosses `/`) for the JPEGs and for the XMLs. They must match the same file names (without folder and
  extension): an image without XML or an XML without image raises at open and is named. The sorted names (as
  strings: `1050021` before `105204`) are the z planes. An array of images and an array of boxes that are given
  the same two patterns therefore hold the same file in the same plane, and have the same canvas; the snippet
  checks this within each array, the binding only has to repeat the patterns. One folder per pattern: two
  matches of one file name raise.
- **Images** (no `boxes`): baseline or progressive 8-bit JPEG, grey or three-sample, decoded by libjpeg
  (`imagecodecs`). Axes `zcyx` with c = R, G, B for colour files, `zyx` for grey ones; all files of an array are
  one or the other. A JPEG whose height and width are not its XML's `<size>` raises (the first at open, from its
  header; the others at `read`): the canvas and the boxes are placed by `<size>`.
- **Boxes** (`boxes` and `classes`): `zyx`, `uint16`, 0 where no box is.
  - `boxes: instance` fills each box with its 1-based `<object>` number in its file (ids restart in every
    plane); `boxes: semantic` with the 1-based position of its `<name>` in `classes`.
  - `classes`: every `<name>` the XMLs use, in class id order. Open reads every XML, so a missing list or a
    name that is not listed raises there, with all the names the XMLs use and their object counts.
  - A box covers the pixels `[ymin, ymax) x [xmin, xmax)`, as in `tiff-jpeg-voc-zip-glob` (labelImg stores the
    corners of the drawn rectangle in 0-based image coordinates).
  - **A box that reaches past its image is cut to it.** In the example 195 of 322,160 boxes have a corner at
    -1 or one pixel past `<size>`; the part outside is no pixel of the file. A box that keeps no pixel (empty,
    or wholly outside) raises, as does a corner that is not a whole number.
  - Boxes are painted largest first (by the area the XML gives), so where two overlap the smaller one is on
    top; of two equal boxes the later one in the file. An overlapped pixel carries one value and the other
    box's claim to it is lost: a box that others cover completely is not in the plane at all.
  - An XML without `<object>` is an all-background plane. An XML with a `DOCTYPE` or entity declaration or a
    root other than `<annotation>` raises.
- **The labels are boxes, not masks.** The array says where a box was drawn, not where an object's outline is.
  Whether a binding may call that `instance` or `semantic` is a human's decision.
- **Access.** `plane`: an image is decoded whole whatever the region, and the last plane built is kept, so the c
  planes of one image cost one decode. The zip is read by range through `io.open` (its directory and the XMLs
  at open, each image's bytes when `read` asks, in `io`'s 1 MiB blocks); a deflated inner zip or a server
  without Range raises `NeedsFetch` and the whole zip is staged with `io.fetch`.
- **dtype.** `uint8` for images, `uint16` for boxes. **Voxel size:** `None`; a JPEG's density is a print size
  and VOC XML has none.

## Choosing params

Nothing has to be measured, and no other tool has to look into the files:

- `images`, `annotations`: leave one out and the error lists what the zip holds as ready patterns with file
  counts, e.g. `'24_chromosomes_object/JEPG/*.jpg' (5000), '24_chromosomes_object/annotations/*.xml' (5000)`.
  A pattern that matches nothing gives the same list.
- `boxes`: `instance` or `semantic`, from what the record says the annotation is; an array without it is the
  images.
- `classes`: from the record; give `boxes` without it (or with a wrong list) and the error names every
  `<name>` in the XMLs with its count.
- The canvas is not a param. The array's shape, which `harness smoke` prints, shows it.

## What the fill means

- The 0 beyond an image is not data, and an image may hold real 0 pixels too. A plane's image extent is its
  XML's `<size>`; the plane does not carry it.
- The harness draws crops anywhere on the canvas. A crop can therefore show the right or bottom edge of an
  image with black beyond it, and its intensity stretch includes the fill. Where the images have a bright
  background (the example: G-banded chromosomes on near-white) that is a black frame the photograph does not
  have. A crop that lies wholly in the fill is constant and the harness's content filter drops it; a crop
  aimed at an annotation always holds image.
- One large image sets the canvas for all. In the example one 1024x1360 image does, the median height and width
  are 685 and 702, and 61% of the array is fill. The patterns are the only way to split a set, so the smaller
  images can be bound apart only where member names tell them apart.

## Known limits

- The fill, above. A set whose images share one shape belongs to `tiff-jpeg-voc-zip-glob`, which adds nothing.
- Open reads and parses every XML of the array (2.5 s for 5,000 XMLs from a local file; 6.3 MB over HTTP), for
  the images as for the boxes, and keeps every box of a boxes array in memory.
- Sizes, dtype and grey/colour agreement of the JPEGs are checked at `read`, image by image (the first image's
  header at open).
- Each image is decoded whole and each plane is a full canvas in memory; reading a z range stacks that many.
- Read by range, an image costs the 1 MiB blocks it lies in (up to 2 MiB of the byte cap for a small one);
  reading every plane costs the zip's size.
- VOC fields other than `<size>` (height, width), `<object><name>` and `<bndbox>` are not read (`difficult`,
  `truncated`, `pose`, `<filename>`, `<depth>`).
- More than 65,535 objects in one file raise. No 12-bit or four-sample JPEG, no PNG or TIFF, no polygons.
- Grey files, a nested zip and a server without Range were exercised on synthetic zips only; the example is
  colour JPEGs in a plain zip URL.

## Example

`examples/cil-54816-metaphase-chromosome-gbanded.yaml`: CIL 54816, one 1.04 GB zip (all members deflated) of
G-banded metaphase spreads. `24_chromosomes_object/` holds 5,000 JPEGs and XMLs with 229,852 boxes in 24
classes, `single_chromosomes_object/` 2,000 JPEGs and XMLs with 92,308 boxes of one class (`anntations/` is the
folder's name in the zip). The images are 383 to 1024 pixels high and 360 to 1360 wide, in 4,911 and 1,967
different shapes, all three-sample `uint8` (grey stored as RGB, except 28 and 4 files that hold colour). Bound
as two `zcyx` raws of `(5000, 3, 1024, 1360)` and `(2000, 3, 1024, 1360)` with one label each (`semantic` for
the 24 classes, `instance` for the single class). All 7,000 images and 7,000 label planes were read through the
snippet from a downloaded copy of the zip and compared with a separate reading of it (plain `zipfile`,
`imagecodecs`, `ElementTree`): every plane holds its file at the top left and 0 elsewhere, every JPEG has its
XML's `<size>`, and every box plane equals a separate rasterisation. The files the issue names are among them:
`103064` (581x524, plane 0 of both raws), `1057214` (827x553, plane 2500 of raw 0) and `1053093` (959x999, plane
1000 of raw 1). The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't
name the commit that adds it); a binding written by the worker names a commit that contains the snippet.
