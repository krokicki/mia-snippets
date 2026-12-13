# jpeg-voc-zip-action-boxes-krokicki-235

Reads a zip that holds JPEG images of **one height and width** in one folder and a Pascal VOC XML of each
image's name in **another folder**, as arrays of one shape: one image per z plane, and the XML's `<object>`
boxes rasterised on the same plane.

It is for VOC XMLs written from a template, which the catalog's other VOC readers refuse:

- the **class is in `<object><action>`**; `<name>` holds the template's value (`person`) in every object. An
  object's class is its `<action>`, or its `<name>` where it has no `<action>` (or an empty one);
- the **`<bndbox>` corners are fractional pixels** (`<xmin>71.7316</xmin>`), which `tiff-jpeg-voc-zip-glob` and
  `jpeg-voc-zip-canvas-krokicki-28` refuse;
- a **box may reach past the image**;
- the XML lies in another folder than its JPEG, where `jpeg-xml-boxes-numbers` looks for the JPEG beside it.

Nothing is cropped, resampled or padded.

- **URL.** One url: the zip (a plain URL; `<outer zip>::<inner zip member>` for a zip nested in another). The
  files inside it are chosen by params, not by a `::<glob>` url, which raises. Open reads every XML, which is a
  few range requests on the zip (the XMLs of a set lie together) and would be one request per file through
  member urls; and the harness's `fetch` and `stage` fetch every binding url, so the zip is one download.
- **`images`, `annotations`** (both needed by every array). `fnmatch` patterns over the zip's member names (`*`
  also crosses `/`) for the JPEGs and for the XMLs. They must match the same file names (without folder and
  extension): an image without XML or an XML without image raises at open and is named. The sorted names (as
  strings) are the z planes. An array of images and an array of boxes that are given the same two patterns
  therefore hold the same file in the same plane; the snippet checks this within each array, the binding only
  has to repeat the patterns. One folder per pattern: two matches of one file name raise.
- **Shape.** The plane's height and width are the XMLs' `<size>`. Open reads every matched XML, and XMLs of
  more than one `<size>` raise, with each size, its file count and a file that has it: an array has one shape.
- **Images** (no `boxes`): baseline or progressive 8-bit JPEG, grey or three-sample, decoded by libjpeg
  (`imagecodecs`). Axes `zcyx` with c = R, G, B for colour files, `zyx` for grey ones; all files of an array are
  one or the other. A JPEG whose height and width are not the XMLs' `<size>` raises (the first at open, the
  others at `read`, both from the JPEG's header before anything is decoded): the boxes are placed by `<size>`.
- **Boxes** (`boxes` and `classes`): `zyx`, `uint16`, 0 where no box is.
  - `boxes: instance` fills each box with its 1-based `<object>` number in its file (ids restart in every
    plane); `boxes: semantic` with the 1-based position of its class in `classes`.
  - `classes`: every class the XMLs use, in class id order. Open reads every XML, so a missing list or a class
    that is not listed raises there, with all the classes the XMLs use and their object counts.
  - **Rounding rule: a pixel belongs to a box when its centre lies in it.** Pixel `k` of an axis is the
    interval `[k, k + 1)` and its centre is `k + 0.5`; a box holds the pixels whose centres are in
    `[xmin, xmax)` and `[ymin, ymax)`, that is `ceil(xmin - 0.5) .. ceil(xmax - 0.5) - 1`. `xmin 71.7316`,
    `xmax 121.7316` are pixels 72..121. A box with whole-number corners covers `[xmin, xmax)`, as in the
    catalog's other VOC readers, and a box of whole-number width and height keeps that many pixels (a 50x50
    box is 50x50 pixels wherever it lies). `jpeg-xml-boxes-numbers` moves fractional corners outwards instead,
    which adds up to a pixel on each side.
  - **A box that reaches past `<size>` is cut to it**: the part outside is no pixel of the file. A box that
    keeps no pixel raises: one that is empty or reversed, lies wholly outside the image, or is narrower than a
    pixel and holds no pixel centre. So does a corner that is missing or not a finite number.
  - Boxes are painted largest first (by the area the XML gives, before rounding and the cut), so where two
    overlap the smaller one is on top; of two equal boxes the later one in the file. An overlapped pixel carries
    one value and the other box's claim to it is lost: a box that others cover completely is not in the plane
    at all.
  - **An XML without `<object>` is an all-background plane.** An XML with a `DOCTYPE` or entity declaration or
    a root other than `<annotation>` raises.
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
  counts, e.g. `'*.txt' (1), 'annotation/*.xml' (2703), 'images/*.jpg' (2703)`. A pattern that matches nothing
  gives the same list.
- `boxes`: `instance` or `semantic`, from what the record says the annotation is; an array without it is the
  images.
- `classes`: give `boxes` without it (or with a wrong list) and the error names every class in the XMLs with
  its count, e.g. `'Trophozoite' (49323), 'Gamaetocyte' (408), 'Plasmodium' (169)`. The record's classes may
  come from a few sampled files; the error's list is from all of them.
- The shape is not a param. `harness smoke` prints it.

## Known limits

- **Where the coordinates start is not in the files.** Corners are read as 0-based with pixel `k` covering
  `[k, k + 1)`, as the catalog's other VOC readers read them. A tool that counts pixels from 1, or puts pixel
  centres on whole numbers, wrote boxes that lie half a pixel to a pixel further up and left than they are
  painted. In the example the box centres lie between 0.5 and 1024.0 in x and 0.5 and 768.0 in y, which does
  not settle it; the boxes there are 50 pixels wide around parasites a few pixels across.
- One shape per array. Images of differing size raise at open; a snippet that puts them on a canvas
  (`jpeg-voc-zip-canvas-krokicki-28`, for whole-number corners) is another reader.
- Small boxes are painted like any other, down to one pixel, and nothing is left out by size, by `<truncated>`
  or by any other field. VOC fields other than `<size>` (height, width), `<object><action>`, `<object><name>`
  and `<bndbox>` are not read (`<difficult>`, `<truncated>`, `<occluded>`, `<pose>`, `<bad>`, `<filename>`,
  `<depth>`).
- The class is `<action>` wherever an object has one. A set whose `<action>` means something else than the
  class (and whose `<name>` is the class) is not for this snippet.
- Open reads and parses every XML of the array (under a second for 2,703 XMLs from a local file; 4.5 MB over HTTP
  with the zip's directory), for the images as for the boxes, and keeps every box of a boxes array in memory.
- Sizes and grey/colour agreement of the JPEGs are checked at `read`, image by image (the first image's header
  at open). An Exif orientation is not read or applied (the example's JPEGs carry JFIF only, no Exif).
- Each image is decoded whole; reading a z range stacks that many planes in memory.
- Read by range, an image costs the 1 MiB blocks it lies in (up to 2 MiB of the byte cap for a small one);
  reading every plane costs the zip's size.
- More than 65,535 objects in one file raise. No 12-bit or four-sample JPEG, no PNG or TIFF, no polygons.
- Grey files, stored (uncompressed) members, a server without Range, the fallback to `<name>` and every error
  were exercised on synthetic zips over a local range server only; a nested zip was not exercised. The example
  is colour JPEGs and XMLs, all deflated, in a plain zip URL.

## Example

`examples/air-ug-plasmodium-thick-smear-boxes.yaml`: the Makerere AIR lab's plasmodium set, one 148 MB zip
(5,407 members, all deflated) of 2,703 photographs of Field-stained thick blood smears, `images/plasmodium-NNNN.jpg`
(768x1024, three samples, 8-bit baseline), and one VOC XML each, `annotation/plasmodium-NNNN.xml`, all with
`<size>` 1024x768. Read over all XMLs:

- 49,900 objects, `<name>` `person` in every one; `<action>` is `Trophozoite` in 49,323 (2,383 files),
  `Gamaetocyte` in 408 (24 files; the files' spelling) and `Plasmodium` in 169 (13 files). The record names
  `Trophozoite` only, from three sampled files.
- 285 XMLs have no `<object>`; the largest has 111.
- All but one box have fractional corners. 44,371 are exactly 50x50, a fixed box placed on a parasite; 536 have
  a side under 10 pixels, 450 of them under 2 pixels (1.19 pixels is one step of the annotation tool).
- 3,539 boxes reach past the image, by up to 25 pixels; none lies wholly outside and none is left without a
  pixel.
- 47 boxes have exactly the corners of another box of their file and are painted over by it; no other box is
  hidden. 5.6% of the pixels lie in a box.

Bound as one `zcyx` raw of `(2703, 3, 768, 1024)` with two labels of `(2703, 768, 1024)`, `instance` and
`semantic` (ids 1 Trophozoite, 2 Gamaetocyte, 3 Plasmodium). `harness smoke` on the binding, over the network,
fetched 4.5 MB. All 2,703 image planes and all 2,703 planes of both labels were read through the snippet from a
downloaded copy of the zip and compared with a separate reading of it (plain `zipfile`, `imagecodecs`,
`ElementTree` and a rasteriser that tests each pixel's centre against the box): every plane is equal. The pair
the issue names, `annotation/plasmodium-0000.xml` (20 boxes) with `images/plasmodium-0000.jpg`, is plane 0. Box
outlines drawn on `plasmodium-0000` and `plasmodium-0005` and on the crops of a test `harness crop` lie around
the parasites. The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't
name the commit that adds it); a binding written by the worker names a commit that contains the snippet.
