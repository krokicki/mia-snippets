# tiff-voc-zip-scaled-boxes-krokicki-493

Reads a zip that holds single-page TIFF images in one folder and a Pascal VOC XML (labelImg) for each, of the
same file name, in another (`…/brightfield/r06c04f01p01.tiff`, `…/Annotations/trainval/r06c04f01p01.xml`): one
image per z plane, and the XML's `<object>` boxes rasterised on the same plane, **scaled onto the image's
grid**.

What it adds to the snippets that read such sets (`tiff-jpeg-voc-zip-glob`, `jpeg-voc-zip-canvas-krokicki-28`,
`jpeg-voc-zip-fractional-boxes-krokicki-457`):

- **The XML's frame need not be the image's.** The boxes were drawn on a copy of the image of another size
  (here 540 pixels high for a 1080x1080 TIFF). Each box is multiplied by image size / `<size>`, read from the
  files, not given as a number.
- **Only the images that have an XML are planes**, so a folder of 1,207 images and a folder of 1,087 XMLs give
  two arrays of the same 1,087 planes in the same order, with no list of the 120 names to leave out.
- **A box that reaches past the image is cut to it** instead of raising.
- **TIFF, read member by member.** The urls are member globs, so `harness fetch` and a job read the files the
  binding names and never the whole zip (3.4 GB in the example).

## What it returns

- **URLs.** `<zip url>::<member or glob>`, one or several, all in one zip (`fnmatch` syntax, `*` also crosses
  `/`): the TIFFs for an image array, the XMLs for a box array. A url that is not a zip member raises.
- **Planes.** A plane is an image and the XML of its file name (without folder and extension). The names that
  have both, sorted as strings (`r06c04f100p01` before `r06c04f10p01`), are the z planes. An image array and a
  box array hold the same file in the same plane when each names the other's files: the image array's
  `annotations` is the pattern of the box array's url, the box array's `images` the pattern of the image
  array's url. The snippet cannot check that across arrays; the binding's `reasons` say it.
  - An **image without XML is left out** (nobody annotated it, or its XML is in another folder).
  - An **XML without image raises** at open, named: boxes with no pixels under them mean patterns that do not
    belong together.
  - Two files of one name under one pattern (`Annotations/test/*.xml` over three folders) raise.
- **Images** (no `boxes`): a single-series, single-page `YX` or `YXS` TIFF, not palette. Axes `zyx`, or
  `zcyx` with the samples as c in file order (R, G, B). All images of an array have the first one's shape and
  dtype; one that differs raises at `read` and names itself. Without `annotations` every image the urls match
  is a plane.
- **Boxes** (`boxes`, `classes`, `images`, and `scale_by` where needed): `zyx`, `uint16`, 0 where no box is, on
  the height and width of the first image `images` matches.
  - `boxes: instance` fills each box with its 1-based `<object>` number in its file (ids restart in every
    plane); `boxes: semantic` with the 1-based position of its `<name>` in `classes`.
  - `classes`: every `<name>` the XMLs use, in class id order. Open reads every XML of the array, so a missing
    list or a name that is not listed raises there with all the names and their object counts.
  - **Scale.** Per XML, factor = image side / `<size>` side. Where height and width give the same factor it is
    used. Where they differ, `scale_by` (`height` or `width`) names the side that counts, for both axes;
    without it open raises (see below). The factor may be a fraction, and below 1.
  - **Rounding.** A corner is a position in 0-based coordinates of the XML's frame, pixel `(y, x)` being the
    unit square from `(x, y)` to `(x + 1, y + 1)`. Multiplied by the factor it is a position on the image, and
    a box fills every image pixel it touches: `xmin`, `ymin` floored, `xmax`, `ymax` ceiled. With whole
    corners and factor 2, x 522..543 is columns 1044..1085. The arithmetic is exact (fractions, no floats).
  - **Cut.** The part of a box beyond the image is no pixel and is cut: columns 1044..1085 of a 1080 wide
    image are 1044..1079. Corners below 0 are cut likewise.
  - **What raises:** a box without area, a box with no pixel left after the cut (the error names the factor
    and points to `scale_by`), a corner or `<size>` that is missing or not a number, an object without
    `<name>`, an XML with a `DOCTYPE` or entity declaration or a root other than `<annotation>`.
  - Boxes are painted largest first (by the pixels painted), so where two overlap the smaller one is on top; of
    two equal ones the later in the file. An overlapped pixel carries one value. An XML without `<object>` is an
    all-background plane.
- **The labels are boxes, not masks.** The array says where a box was drawn, not where a cell's outline is.
- **Access.** `plane`. A deflated image member is staged whole by `io.fetch` (one request for its bytes), a
  stored one read by range; of either, `read` decodes only the TIFF strips that hold the rows asked for (a
  tiled page, or one in a single strip, is decoded whole), and the rows decoded last are kept, so the c planes
  of one region cost one decode. A box plane costs no bytes: the XMLs are read at open.
- **The XMLs are read through the zip's range file**, not one `io.fetch` per member: figshare answers 429
  after about a hundred requests a minute, which made the 1,087 XMLs of one array ten minutes. Read in the
  1 MiB blocks `io` keeps, a folder of XMLs is a few blocks (all 1,447 of the example lie in the zip's first
  2 MiB); zipfile inflates each and checks its CRC. A member that `io.open` hands out directly is read through
  it: a stored one, or one that `harness fetch` extracted for a job without network.
- **dtype.** The TIFF's own for images, `uint16` for boxes. **Voxel size:** `None`. TIFF resolution tags are a
  print size (the example's say 6.45 µm, not a sample-plane calibration) and VOC XML has none.

## Choosing params

Nothing has to be measured and no other tool has to look into the files; every choice is in an error of
`harness smoke`.

- `annotations` (image array): the pattern of the label's url. A pattern that matches nothing lists what the
  zip holds as ready patterns with file counts (`'…/Annotations/trainval/*.xml' (1087)`).
- `images` (box array): the pattern of the paired raw's url. Leave it out and the error gives the same list.
- `boxes`: `instance` or `semantic`, from what the record says the annotation is.
- `classes`: from the record; leave it out (or give a wrong list) and the error names every `<name>` with its
  count: `'G' (27834), 'U' (27710), 'R' (25623)`.
- `scale_by`: leave it out. If the two sides of some `<size>` disagree, the error states each `<size>` with its
  file count, the factor either side gives and how far the boxes reach: `<size> 1080x540 in 1036 files: height
  gives 2, width gives 1; its boxes reach x 579 and y 540`. The side the boxes fill is the frame they were
  drawn in: boxes that reach the stated height but only half the stated width were drawn on a frame as wide
  as it is high, so `height`. The choice is the binding's reason to give, and is worth one look at an overlay.

## Known limits

- One shape per array, no canvas; images of several sizes are one array per size.
- One factor for both axes of a file. An annotation frame that was stretched differently in x and y is not
  read (`scale_by` would misplace it, and nothing in the files tells).
- Open of a box array reads and parses every XML and keeps every box in memory; it also stages the first image
  for its header (2.4 MB in the example). Reading the XMLs by range needs the zip's directory twice in memory
  (once in `io`, once in zipfile): about 3 s per box array for the example's 166,228 entries.
- An image array checks shape and dtype of the images after the first at `read`, and whether a file is a TIFF
  at all only then. A box array takes the image size from the first image alone.
- No multi-page, planar (`SYX`) or palette TIFF, no pyramid levels, no JPEG or PNG, no polygons. VOC fields
  other than `<size>` (height, width), `<object><name>` and `<bndbox>` are not read; `<filename>` is not
  checked against the image.
- More than 65,535 objects in one file raise, as does an XML longer than 16 MiB.
- Stored members, strips of several rows in big-endian and predictor-coded files, tiled pages, fractional
  factors and corners, and a box outside the image were exercised on synthetic zips only. The example's
  members are all deflated; its brightfield TIFFs are one LZW strip each, its fluorescence TIFFs 540 strips of
  two rows.

## Example

`examples/figshare-19960232-cca-organoid-cells-bf-fluorescence.yaml`: figshare 19960232, one 3.4 GB zip
(166,228 entries, all deflated) of cholangiocarcinoma organoid cells on an Opera Phenix. 1,207 fields, each a
brightfield TIFF (1080x1080 `uint16`) and a fluorescence TIFF (1080x1080x3 `uint8`) of the same name; labelImg
XMLs for 1,087 of them in `Annotations/trainval/` (81,167 boxes named R, G or U) and for the other 120 in
`Annotations/test/Unioned/` (3,338 boxes, all R).

What the XMLs state is not what the issue expected from one file: **51 trainval XMLs have `<size>` 540x540 and
1,036 have 1080x540** (width x height), yet in both the boxes lie in a 540x540 frame (x up to 579, y up to
540); the labelled picture of those 1,036 was twice as wide as the field. So the factor image / `<size>` is 2
by height in all 1,087 and 1 by width in 1,036, and the binding sets `scale_by: height`. The `Unioned` XMLs
state 1080x1080 and their corners are all even and reach 1088: factor 1, no `scale_by`. Both were checked on
overlays (boxes on cells, R on red and G on green fluorescence) of r06c04f01p01, r06c04f100p01 and
r06c04f525p01. 168 trainval boxes and 79 Unioned boxes reach past the frame and are cut.

Bound as four raws (brightfield and fluorescence, for the trainval and for the test names) of 1,087 and 120
planes, the trainval boxes twice (`instance`, `semantic`) and the Unioned boxes once.

Tested: all 2,294 box planes (1,087 x 2 and 120) read through the snippet equal a separate rasterisation of
the XMLs (plain `ElementTree`, corners times 1080 / height); the images of r06c04f01p01 (plane 0, the XML that
failed before: 105 boxes, 105 ids, 192 pixels of the last column painted), r06c04f100p01 (plane 9),
r08c04f38p01 (plane 1086), r06c04f525p01 and r08c04f564p01 (test planes 0 and 119) equal `tifffile.imread` of
the member, whole and by region. `harness smoke` cost 35.8 MB, 27.6 MB of it the zip's directory, in 14 s;
`harness crop --n 4` 38.2 MB in 15 s, and the only finding of `harness verify` on its four crops was the
licence, which the record block used for the test does not carry.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
