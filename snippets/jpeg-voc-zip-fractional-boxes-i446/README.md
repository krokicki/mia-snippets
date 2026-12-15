# jpeg-voc-zip-fractional-boxes-i446

Reads a zip that keeps JPEG images in one folder and a Pascal VOC XML per image in another (`JPEGImages/` and
`Annotations/`, the VOC layout), paired by file name: one image per z plane, and the XML's `<object>` boxes
rasterised on the same plane. It reads as `jpeg-voc-zip-canvas-krokicki-28` does, and differs in two things
that the files of its example need:

- **Box corners may be fractions of a pixel** (`<xmin>302.92063492063494</xmin>`). Each corner is moved
  **outwards** to a whole pixel, `xmin` and `ymin` down, `xmax` and `ymax` up, so a box covers every pixel it
  touches (as `jpeg-xml-boxes-numbers` does). `jpeg-voc-zip-canvas-krokicki-28` and `tiff-jpeg-voc-zip-glob`
  refuse such a corner.
- **A file without a partner can be left out.** A plane is a file name that both folders hold. A name only one
  of them holds raises at open and is named; `unpaired: drop` leaves such files out. The example has one XML
  whose image is not in the zip.

`jpeg-xml-boxes-numbers` takes fractional corners too, but looks for the JPEG beside the XML and reads the grid
from it; here the grid is the XML's `<size>` and the images are in another folder.

- **URL.** One url: the zip (a plain URL; `<outer zip>::<inner zip member>` for a zip nested in another). The
  files inside it are chosen by params, not by a `::<glob>` url, which raises: the pairing needs both folders,
  and the harness's `fetch` and `stage` fetch every binding url, where the zip is one download and two member
  globs would be one request per file.
- **`images`, `annotations`** (both needed by every array). `fnmatch` patterns over the zip's member names (`*`
  also crosses `/`) for the JPEGs and for the XMLs. A plane is a file name (without folder and extension) that
  both match; the sorted names (as strings: `0_10` before `0_2`) are the z planes. An array of images and an
  array of boxes that are given the same `images`, `annotations` and `unpaired` therefore hold the same file in
  the same plane. One folder per pattern: two matches of one file name raise.
- **`unpaired`**. Absent: an image without XML or an XML without image raises at open, with the names and the
  counts of both kinds. `drop`: those files are left out, and the array holds the names that have both. An XML
  that is left out is not read, so its classes are not asked for. Where no name has both, open raises whatever
  `unpaired` says.
- **Images** (no `boxes`): baseline or progressive 8-bit JPEG, grey or three-sample, decoded by libjpeg
  (`imagecodecs`). Axes `zcyx` with c = R, G, B for colour files, `zyx` for grey ones; all files of an array are
  one or the other. A JPEG whose height and width are not its XML's `<size>` raises (the first at open, from its
  header; the others at `read`): the boxes are placed by `<size>`. So does a JPEG with an Exif orientation other
  than 1 whose XML has boxes: its stored pixels are turned against the picture a viewer shows, and the XML does
  not say which of the two its coordinates mean.
- **Boxes** (`boxes` and `classes`): `zyx`, `uint16`, 0 where no box is.
  - `boxes: instance` fills each box with its 1-based `<object>` number in its file (ids restart in every
    plane); `boxes: semantic` with the 1-based position of its `<name>` in `classes`.
  - `classes`: every `<name>` the XMLs use, in class id order. Open reads every paired XML, so a missing list or
    a name that is not listed raises there, with all the names the XMLs use and their object counts.
  - A box covers the pixels `[floor(ymin), ceil(ymax)) x [floor(xmin), ceil(xmax))`. For whole corners that is
    `[ymin, ymax) x [xmin, xmax)`, as in `tiff-jpeg-voc-zip-glob` and `jpeg-voc-zip-canvas-krokicki-28`. **A
    painted box is therefore up to one pixel larger on each side than the box the file states**, never smaller.
  - A box that reaches past its image is cut to it. One that keeps no pixel (`xmin >= xmax`, `ymin >= ymax`, or
    wholly outside) raises, as does a corner that is not a finite number.
  - Boxes are painted largest first (by the area the XML gives, before the corners are moved), so where two
    overlap the smaller one is on top; of two equal boxes the later one in the file. An overlapped pixel carries
    one value and the other box's claim to it is lost.
  - **An XML without `<object>` is an all-background plane**: the file says its image was looked at and has
    nothing to mark. An XML with a `DOCTYPE` or entity declaration or a root other than `<annotation>` raises.
- **The grid** is the XML's `<size>` (height, width; whole numbers). Where the XMLs of one array state different
  sizes, every plane is a canvas of the largest height and the largest width among them, a file unchanged at the
  **top left** of its plane (file pixel (y, x) is plane pixel (y, x)) and 0 beyond it, in the images and in the
  boxes; see *Known limits*. In the example every XML of a folder states one size and nothing is added.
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
  counts, e.g. `'data/A_singlestack/Annotations/*.xml' (720), 'data/A_singlestack/JPEGImages/*.jpg' (719)`. A
  pattern that matches nothing gives the same list.
- `unpaired`: leave it out first. If the two folders do not hold the same names the error says so, e.g. `0 of
  719 images have no XML (none) and 1 of 720 XMLs have no image (0_107); 719 names have both`. Set `drop` when
  leaving those files out is what the dataset means (an XML whose image was not deposited), on the raw and on
  its label alike, and give the names and counts as the reason. Many lone files usually mean a wrong pattern.
- `boxes`: `instance` or `semantic`, from what the record says the annotation is; an array without it is the
  images.
- `classes`: from the record; give `boxes` without it (or with a wrong list) and the error names every `<name>`
  in the XMLs with its count, e.g. `'Flatten' (230)`.
- The grid is not a param. The array's shape, which `harness smoke` prints, shows it.

## Known limits

- **Rounding outwards makes boxes larger.** A corner at 302.92 paints column 302 whole. A set whose corners are
  fractions because the boxes were scaled from another image size (the example) has no exact pixel box.
- **The corners are taken as the file gives them**, as edges between pixels counted from 0. A tool that clamps a
  box to `width - 1` and `height - 1` (the example's does: 315 of its 687 boxes end at `xmax = width - 1`, 8 at
  `ymax = height - 1`) leaves the last column or row of the image outside the box; the snippet does not guess
  that the box was meant to reach the edge.
- **The canvas** for XMLs of differing `<size>` adds pixels the files do not hold: the 0 beyond an image is not
  data, the harness draws crops anywhere on the canvas, and one large image sets the canvas for all.
  `jpeg-voc-zip-canvas-krokicki-28`'s README says what that means for crops. It was exercised here on a
  synthetic zip only.
- A box that others cover completely is not in the plane at all.
- Open reads and parses every paired XML of the array, for the images as for the boxes, and keeps every box of
  a boxes array in memory.
- Sizes, dtype, grey/colour agreement and the Exif orientation of the JPEGs are checked at `read`, image by
  image (the first image's header at open). An array of boxes reads no JPEG: a turned or mis-sized image is
  found when the raw is read.
- Each image is decoded whole and each plane is a full grid in memory; reading a z range stacks that many.
- Read by range, an image costs the 1 MiB blocks it lies in; reading every plane costs the zip's size.
- VOC fields other than `<size>` (height, width), `<object><name>` and `<bndbox>` are not read (`difficult`,
  `truncated`, `pose`, `<filename>`, `<depth>`).
- More than 65,535 objects in one file raise. No 12-bit or four-sample JPEG, no PNG or TIFF, no polygons.
- Grey files, differing sizes, a turned JPEG, stored (uncompressed) members and a zip that must be staged whole
  were exercised on synthetic zips only; the example is colour JPEGs, deflated, in a plain zip URL.

## Example

`examples/figshare-26367562-msc-confluence-abnormal-boxes.yaml`: figshare 26367562, one 388 MB zip (4,435
members, all deflated) of brightfield photographs of mesenchymal stem cell cultures.

- `data/A_singlestack/`: 719 JPEGs (1536x2048 RGB) and 720 XMLs. `Annotations/0_107.xml` has no JPEG (it
  holds no object) and is left out with `unpaired: drop`. The 719 paired XMLs hold 230 boxes named `Flatten`
  in 165 files; 554 have no `<object>` and are background planes.
- `data/B_multistack/`: 413 JPEGs (960x1280 RGB) and 413 XMLs with 457 boxes named `Marking` in 377 files; 36
  have no `<object>`.

Every one of the 687 boxes has a fractional corner (`2_36.xml`: x 302.92..702.92, y 744.38..896.76, painted as
x 302..703, y 744..897). No box reaches past its image, 4 pairs of boxes in A and 3 in B overlap, and every
XML's `<size>` is its JPEG's height and width. Bound as two `zcyx` raws of `(719, 3, 1536, 2048)` and `(413,
3, 960, 1280)` with one `instance` label each.

All 1,132 images and 1,132 label planes were read through the snippet (the harness's loader and `io`, the zip
from the harness cache) and compared with a separate reading of the zip (plain `zipfile`, `imagecodecs`,
`ElementTree`, and a rasterisation written another way: a pixel is in a box when its unit square overlaps the
open box): none differs. Among them are the files the issue names: A `0_1.xml` (plane 0, no object, all 0), A
`2_36.xml` (plane 569), A `0_119.xml` (plane 21, x 1385..1799, y 433..601), A `3_55.xml` (plane 689, two
boxes) and B `0_1.xml` (plane 0, two boxes, x 1124..1279). `harness smoke` on the example fetched 5.3 MB of
the zip's 388 MB. The example binding's `snippets_commit` is the commit before
this snippet's own (a binding can't name the commit that adds it); a binding written by the worker names a
commit that contains the snippet.
