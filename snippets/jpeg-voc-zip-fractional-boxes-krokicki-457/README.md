# jpeg-voc-zip-fractional-boxes-krokicki-457

Reads a zip that holds JPEG images of one shape in one folder and a Pascal VOC XML for each, of the same file
name, in another folder (`…/JPEGImages/0_11.jpg`, `…/Annotations/0_11.xml`): one image per z plane, and the
XML's `<object>` boxes rasterised on the same plane.

It differs from the snippets that read such sets in three ways:

- **Box corners may be fractional** (`<xmin>302.92063492063494</xmin>`). `tiff-jpeg-voc-zip-glob` and
  `jpeg-voc-zip-canvas-krokicki-28` refuse a corner that is not a whole number. A box here fills **every pixel
  it touches**: `xmin` and `ymin` are floored, `xmax` and `ymax` ceiled, as `jpeg-xml-boxes-numbers` and
  `jpeg-xml-boxes-clipped-krokicki-285` round them (those two look for the JPEG beside the XML, in the XML's
  folder).
- **Image and XML are paired by file name across two folders, and a file without partner can be left out** by
  name with `skip`, instead of raising with no way on (`jpeg-voc-zip-canvas-krokicki-28`) or needing a set of
  globs that match every name but one.
- **One shape, no canvas.** Every XML of an array must state the same `<size>`, which is the plane's height
  and width. The snippet adds no pixels; a set of several sizes is one array per size.

## What it returns

- **URL.** One url: the zip (a plain URL; `<outer zip>::<inner zip member>` for a zip nested in another). The
  files inside it are chosen by params, not by a `::<glob>` url, which raises: the harness's `fetch` and `stage`
  fetch every binding url, and the zip is one download where two member globs are one request per file.
- **`images`, `annotations`** (both needed by every array). `fnmatch` patterns over the zip's member names (`*`
  also crosses `/`) for the JPEGs and for the XMLs. A plane is an image and the XML of its file name (without
  folder and extension). The names, sorted as strings (`0_1`, `0_10`, `0_100`, …, `0_11`), are the z planes. An
  array of images and an array of boxes that are given the same `images`, `annotations` and `skip` therefore
  hold the same file in the same plane; the snippet checks the pairing within each array, the binding only has
  to repeat the three params. One folder per pattern: two matches of one file name raise.
- **`skip`.** File names left out of the array. A name that has an image but no XML, or an XML but no image,
  raises at open unless `skip` lists it; the error names every such file and gives the list ready to paste.
  `skip` may also leave out a pair. Every name in it must be a file one of the patterns matches, so a changed
  zip is noticed instead of shifting z. A skipped XML is not read. **Quote the names:** YAML reads an unquoted
  `0_107` as a number (71), and a name that is not a string raises.
- **Images** (no `boxes`): baseline or progressive 8-bit JPEG, grey or three-sample, decoded by libjpeg
  (`imagecodecs`). Axes `zcyx` with c = R, G, B for colour files, `zyx` for grey ones; all files of an array are
  one or the other. A JPEG whose height and width are not the `<size>` of the XMLs raises (the first at open,
  from its header; the others at `read`): the boxes are placed by `<size>`.
- **Boxes** (`boxes` and `classes`): `zyx`, `uint16`, 0 where no box is.
  - `boxes: instance` fills each box with its 1-based `<object>` number in its file (ids restart in every
    plane); `boxes: semantic` with the 1-based position of its `<name>` in `classes`.
  - `classes`: every `<name>` the XMLs use, in class id order. Open reads every XML, so a missing list or a
    name that is not listed raises there, with all the names the XMLs use and their object counts.
  - **Rounding.** A corner is a position in 0-based image coordinates, x to the right and y down, and pixel
    `(y, x)` is the unit square from `(x, y)` to `(x + 1, y + 1)`. A box fills every pixel it touches: columns
    `floor(xmin)` to `ceil(xmax) - 1` and rows `floor(ymin)` to `ceil(ymax) - 1`. So x 844.19..1107.68,
    y 461.84..745.97 fills columns 844..1107 and rows 461..745; a box with whole corners fills
    `[ymin, ymax) x [xmin, xmax)`, as in `tiff-jpeg-voc-zip-glob`. The painted box is at most one pixel larger
    on each side than under any other rounding. The files do not say which convention their tool used.
  - **A box that reaches past its image is cut to it**: the part outside is no pixel of the file.
  - **What raises:** a box without area (`xmax` not above `xmin`, or `ymax` not above `ymin`), a box of which
    nothing is left after the cut, a corner that is missing or not a finite number, an object without
    `<name>`. The error names the file, the object number and the corners.
  - Boxes are painted largest first (by the pixels painted), so where two overlap the smaller one is on top; of
    two equal boxes the later one in the file. An overlapped pixel carries one value and the other box's claim
    to it is lost: a box that others cover completely is not in the plane at all.
  - An XML without `<object>` is an all-background plane. An XML with a `DOCTYPE` or entity declaration, a
    root other than `<annotation>`, or a `<size>` that is missing or not whole numbers raises.
- **The labels are boxes, not masks.** The array says where a box was drawn, not where an object's outline is.
  Whether a binding may call that `instance` or `semantic` is a human's decision.
- **Access.** `plane`: an image is decoded whole whatever the region, and the last plane built is kept, so the c
  planes of one image cost one decode. A box plane costs no bytes: the boxes are read at open. The zip is read
  by range through `io.open` (its directory and the XMLs at open, each image's bytes when `read` asks, in
  `io`'s 1 MiB blocks); a deflated inner zip or a server without Range raises `NeedsFetch` and the whole zip is
  staged with `io.fetch`. A zip that an earlier job fetched whole is read from the cache.
- **dtype.** `uint8` for images, `uint16` for boxes. **Voxel size:** `None`; a JPEG's density is a print size
  and VOC XML has none.

## Choosing params

Nothing has to be measured, and no other tool has to look into the files. Every choice is in an error of
`harness smoke`:

- `images`, `annotations`: leave one out and the error lists what the zip holds as ready patterns with file
  counts, e.g. `'data/A_singlestack/Annotations/*.xml' (720), 'data/A_singlestack/JPEGImages/*.jpg' (719)`. A
  pattern that matches nothing gives the same list.
- `skip`: leave it out. If files lack a partner the error says so and gives the list, e.g. `1 of 720 XMLs have
  no image (0_107) … give every array of the pair params.skip ["0_107"]`. Whether leaving them out is right is
  the binding's reason to give (an XML without image has no pixels to pair with; an image without XML is an
  image nobody annotated, or one whose annotation was lost).
- `boxes`: `instance` or `semantic`, from what the record says the annotation is; an array without it is the
  images.
- `classes`: from the record; give `boxes` without it (or with a wrong list) and the error names every
  `<name>` in the XMLs with its count, e.g. `'Marking' (457)`.
- Several image sizes in one folder: the error lists each `<size>` with its file count and first names. Give
  one array per size by patterns, or `skip` the few of another size.

## Known limits

- One shape per array. Images of differing size on one canvas are `jpeg-voc-zip-canvas-krokicki-28`'s (whole
  corners only).
- The rounding is a choice: it paints every pixel a box touches, so a fractional box is drawn up to one pixel
  larger on each side than its corners say. And a whole far corner is exclusive, so a box that its tool
  clamped at `width - 1` or `height - 1` leaves the image's last column or row unpainted (in the example
  315 boxes end at `xmax` = width - 1 and 8 at `ymax` = height - 1).
- Open reads and parses every XML of the array, for the images as for the boxes, and keeps every box of a
  boxes array in memory. Read by range this costs the 1 MiB blocks the XMLs lie in: a few where a zip stores a
  folder's XMLs together (the example), but up to the whole zip where XMLs and JPEGs alternate.
- Sizes, dtype and grey/colour agreement of the JPEGs are checked at `read`, image by image (the first image's
  header at open).
- Each image is decoded whole; reading a z range stacks that many planes in memory.
- Read by range, an image costs the 1 MiB blocks it lies in (up to 2 MiB of the byte cap for a small one);
  reading every plane costs the zip's size.
- The JPEG is returned as stored; an Exif `Orientation` is neither applied nor looked for. The example's
  JPEGs have no Exif segment.
- VOC fields other than `<size>` (height, width), `<object><name>` and `<bndbox>` are not read (`difficult`,
  `truncated`, `pose`, `<filename>`, `<depth>`).
- More than 65,535 objects in one file raise, as does an XML longer than 16 MiB. No 12-bit or four-sample
  JPEG, no PNG or TIFF, no polygons.
- Grey files, stored (uncompressed) members, a nested zip, boxes past the image, a box hidden by others, the
  `semantic` mode and a set of several sizes were exercised on synthetic zips only; the example is colour JPEGs
  and boxes of one class per array in a plain zip URL whose members are all deflated.

## Example

`examples/figshare-26367562-msc-confluence-abnormal-boxes.yaml`: figshare 26367562, one 388 MB zip (4,435
members, all deflated) of brightfield photographs of mesenchymal stem cell cultures.
`data/A_singlestack/` holds 719 JPEGs (1536x2048) and 720 XMLs, `data/B_multistack/` 413 JPEGs (960x1280) and
413 XMLs. `A_singlestack/Annotations/0_107.xml` has no JPEG (and no `<object>`) and is skipped. Bound as two
`zcyx` raws of `(719, 3, 1536, 2048)` and `(413, 3, 960, 1280)` with one `instance` label each: 230 boxes named
`Flatten` in 165 of A's XMLs, 457 boxes named `Marking` in 377 of B's; the other 554 and 36 planes are
all-background. Every box has at least one fractional corner and none reaches past its image. Nine pairs of boxes overlap
(in 5 planes of A and 3 of B), the smaller on top; no box is hidden completely.

Tested on all files: all 1,132 images and 1,132 box planes were read through the snippet from a downloaded
copy of the zip and compared with a separate reading of it (plain `zipfile`, `imagecodecs`, `ElementTree`, and
a rasterisation that tests each pixel's unit square against each box). Every image plane equals its decoded
JPEG, every JPEG has its XML's `<size>`, and every box plane equals the separate rasterisation. The files the
issue names are among them: A `0_1` (plane 0, no object, all 0), A `0_11` (plane 11: id 1 on columns 844..1107
and rows 461..745, id 2 on columns 0..190 and rows 346..587), A `2_36` (plane 569: columns 302..702, rows
744..896), A `3_55` (plane 689, two boxes) and B `0_1` (plane 0: id 1 on columns 1124..1278 and rows 420..566,
id 2 on columns 1186..1278 and rows 0..43). Read by range, `harness smoke` (four opens and one patch of raw 0
and its label) cost 5.3 MB of the zip, and `harness crop --n 12` 11.6 MB.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
