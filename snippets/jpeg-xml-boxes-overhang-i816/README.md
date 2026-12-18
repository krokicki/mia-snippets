# jpeg-xml-boxes-overhang-i816

Reads a set of numbered 2D files as one array, one file per z plane (`z` is kept for a single file too). The
files of one array are either

- **images**: 8-bit JPEG of one shape (`imagecodecs`, libjpeg). The samples are kept: an RGB file is three `c`
  planes (`zcyx`, c = R, G, B), a grey file none (`zyx`); `uint8`; or
- **XML box annotations** of the VOC-like kind that has **no `<size>`**: a root `<annotation>` with `<object>`s
  holding a class string in `<label>` (or, without one, `<name>`) and a `<bndbox>` of `xmin`/`ymin`/`xmax`/`ymax`,
  whole or fractional. Each file is rasterised (`zyx`, `uint16`, 0 = background) on the grid of **the JPEG of
  the same name** (`<stem>.xml` -> `<stem>.jpg`, extension from `image_ext`). A file without `<object>` is an
  all-background plane.

Which of the two is decided by the first file's leading bytes (`<` or not), never by its name.

It reads what `jpeg-xml-boxes-numbers` reads, and differs where that one raises: there a box that is empty or
reaches outside its JPEG fails the plane it is on, when that plane is read. Here **boxes may reach past their
image**, and everything about the annotation files is settled **at open**, which reads every one of them and
checks every box, so a box that cannot be painted is found when a binding is matched and not when a plane is
staged. The two things a binding has to say about such files are numbers that open measures and holds the
binding to:

- **`overhang`**: a box that reaches past its image is cut to it; `overhang` is the largest number of pixels by
  which any box of the array does.
- **`empty_boxes`**: a box that keeps no pixel on its image (no area, or wholly outside it) is left out, the
  other objects keeping their numbers; `empty_boxes` is how many such boxes the files hold.

The other VOC readers of the catalog take the grid from `<size>`, which these files lack.

## Params and how each is chosen

- **URLs.** A plain file, a zip member `<zip url>::<member>`, a zip member glob `<zip url>::<pattern>` or a glob
  over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch`; `*` also crosses `/`). Globs are expanded with
  `io.expand` and sorted **by stem**, so `...-*.jpg` and `...-*.xml` over the same stems pair plane for plane.
  For annotation files that are zip members, open checks that every one has the image of its name in the zip
  (and names those that have none); with the same `count` on both arrays the two globs then hold the same stems.
- **`count`**: the number of files the array must have, from a complete listing; open fails on another number
  and names the first and last file it found.
- **`boxes`** and **`classes`** (both required for annotation files; they, `overhang`, `empty_boxes` and
  `image_ext` are refused for images).
  - `classes`: every class string the files use, in class id order. Open the array without it: the error lists
    every class string of all the files with its box count (`the 1182 annotation files hold 7628 boxes with the
    class strings (<label>, else <name>) 'plasmodium' (7628 boxes)`). A string that is not listed raises the same
    way, so a class the record does not know is found rather than dropped. A class that no box uses may be
    listed.
  - `boxes: instance` fills each box with its 1-based `<object>` number in its file (ids restart in every
    plane); `boxes: semantic` fills it with the 1-based position of its class in `classes`.
  - A box covers every pixel it touches: corners are taken as 0-based with an exclusive far corner, `xmin`/`ymin`
    are floored and `xmax`/`ymax` ceiled, then the box is cut to the image. The files do not say which
    convention their tool used; here the corners are fractional, and one box ends at exactly 750 on a 750 px
    image, which fits edges on a continuous 0..750 axis.
  - Boxes are painted largest first (by the pixels they keep), so where two overlap the smaller one is on top;
    file order breaks ties, so of two equal boxes the later one is seen.
- **`overhang`**, how it is chosen. Open the annotation array without it. Open places every box on the grid of
  the first file's image and, when the largest overhang is not the declared number (0 when the param is absent),
  raises with the count, the files, how many boxes overhang by each number of pixels, the furthest boxes (12
  before the list is cut) and the number to set:
  `params.overhang is None, but 408 of the 7628 boxes, in 306 of the 1182 annotation files, reach past their
  image (750 wide and 750 high, x 0..750, y 0..750), by 20 px at most (px past the edge: boxes) 1: 22, 2: 28,
  ..., 20: 7. The furthest: plasmodium-phonecamera/plasmodium-phone-0234.xml object 6 ('plasmodium') by 20 px:
  pixel edges x 730..770, y 16..57, ... Set params.overhang to 20, ...`.
  The number is exact, not a limit: a larger one raises too, so the binding states what the files hold and a
  changed set is noticed. The overhang of a box is the largest number of whole pixels that one of its edges,
  moved outwards to a pixel boundary, lies past the image (`max(-x0, x1 - X, -y0, y1 - Y)`, the measure of
  `png-yolo-boxes-zip-overhang-i587`). It belongs to the files of one array: with `numbers` or another glob it
  is another number.
- **`empty_boxes`**, how it is chosen. The same way: open raises when the files hold another number of boxes
  without a pixel than the declared one (0 when absent) and lists each with its file, object number, corners and
  which of the two it is (100 before the list is cut):
  `params.empty_boxes is None, but the 3 annotation files hold 3 box(es) with no pixel on their image (32 wide
  and 24 high), among 7 boxes: s/f-1.xml object 3 ('egg', xmin 5, ymin 5, xmax 5, ymax 9): no area, s/f-1.xml
  object 4 ('cyst', xmin 40, ymin 2, xmax 50, ymax 8): wholly outside the image, ... Set params.empty_boxes to 3`.
  A box has no area when `xmax <= xmin` or `ymax <= ymin` as the file states them; it is wholly outside when
  nothing is left of it after the cut. Such a box is not painted and does not count for `overhang`; the objects
  after it keep their numbers, so an instance id is always the object's place in its file. When both numbers are
  wrong, one error says both (`... ALSO: ...`).
- **`numbers`, `skip`**: the files of one array chosen by file number (the last run of digits in the file name),
  as in `jpeg-xml-boxes-numbers`: `numbers: [1, 13, 60-61]` keeps those files, `skip: [...]` all the others; every
  number listed must be a file's (the error says which numbers the files have). For a set whose images come in
  several shapes: an array has one shape, and the image array and its annotation array get the same list.
- **`image_ext`**: the extension of the image an annotation file belongs to, when it is not `jpg`.

## What is checked, and when

- **At open, for every annotation file of the array:** it is well-formed XML with the root `<annotation>` and
  without a `DOCTYPE` or entity declaration; every `<object>` has four finite corners; its class is in `classes`;
  the boxes without a pixel and the overhang are the declared numbers; a zip member has its image in the zip. An
  error names the file and the object.
- **The grid.** Open reads the header of the first annotation file's JPEG (nothing is decoded): that shape is the
  array's, and the boxes are placed on it.
- **At read:** the plane's own file is held against the first. An image's header is read before it is decoded,
  and for a label plane the header of its JPEG; a file of another shape raises, naming both shapes. A decoded
  image has its header's shape.
- **Exif orientation.** The JPEG is returned as stored; an Exif `Orientation` is not applied. A label plane
  *with* boxes whose JPEG has an orientation other than 1 raises at read: its stored pixels are turned against
  the displayed picture, and the file does not say which of the two the boxes were drawn on. A plane without
  boxes is not affected.

## Access and requests

- `plane`: one file is one plane (all of its `c`); the last plane made is kept, so its three `c` planes decode
  once. `uint8` images, `uint16` boxes. **Voxel size:** `None` (JPEG densities are print sizes, the XML has none).
- **Open of an annotation array** reads every annotation file. Those that are members of one zip are read
  through the zip itself (`io.open` of the zip url, the members inflated and CRC-checked by the snippet): members
  less than 1 MiB apart are one read, so annotation files that lie together in their zip cost a request or two
  instead of one each. This is done when it asks the host for no more bytes than the members would one by one
  (`io` gets a small member in one request of its size plus about 1.1 kB); otherwise (few files, or files
  scattered among the images) each member is read on its own, as plain urls and directory files are. A member
  that `io` already holds on this machine (a job without the network after `harness fetch`, which extracts the
  members a glob names) is read from there, and a zip held whole is read in place.
- **A plane.** A stored member or Range-capable URL is read through `io.open`; a deflated member raises
  `NeedsFetch` and is staged whole with `io.fetch`. A label plane costs its JPEG (for the header); `io` keeps it,
  so the raw plane of the same crop costs no more, whichever is read first.

## Known limits

- **The labels are boxes, not masks**: where a box was drawn, not the object's outline, and overlapping boxes
  hide each other (the smaller on top; a box repeated in a file hides its twin). Whether a binding may call that
  `instance` or `semantic` is a human's decision (see the example binding's `reasons`).
- The overhang is declared as its largest value only. How many boxes are cut, and which, is in the error of an
  open without the param and not in the array.
- One shape per array. The boxes of every file are measured on the first file's image; the other images'
  headers are read when their planes are (a deflated member's header costs the member), and one of another
  shape raises there. The shape groups of a mixed set are not discovered: someone reads the headers once and
  writes `numbers`.
- An annotation set is read whole at every open and its boxes held in memory: meant for thousands of small
  files, not for millions of boxes.
- A stored annotation member that is read on its own comes through `io.open`, in 1 MiB blocks of the zip.
- JPEG only (8-bit, 1 or 3 components); no TIFF or PNG, no CMYK, no 12-bit. `<pose>`, `<truncated>`,
  `<occluded>`, `<source>` and `<segmented>` are not read. More than 65,535 objects in a file raise. A zip
  inside a zip is not read.
- Tested on real data on deflated zip members at air.ug. Stored members, scattered members, plain URLs, an HTTP
  directory glob, a zip held whole, a job without the network, grey JPEGs, `<name>` classes, boxes without
  area and wholly outside, Exif orientations, files of another shape, `numbers`/`skip` and every refusal were
  exercised on synthetic files over the harness's local range server.

## Example

`examples/air-ug-plasmodium-phonecamera-boxes.yaml`: `plasmodium-phonecamera.zip` at air.ug (123.9 MB, 2364
deflated members: 1182 JPEGs, then 1182 XMLs, which lie together in the last 0.9 MB of the zip, before its
directory), pictures of Field-stained thick blood smears taken with a smartphone on a microscope adapter, with
one XML of plasmodium boxes each. Bound as one `zcyx` raw of 1182 x 3 x 750 x 750 and one `boxes: instance` label on the
same planes.

Every file of the zip was read while testing:

- all 1182 JPEGs are 750 x 750 x 3, 8-bit baseline, without Exif;
- the 1182 XMLs hold 7628 `<object>`s, all `<label>plasmodium</label>`; 948 files have boxes (27 at most) and 234
  have none (239 bytes each). The record's text gives 7245 boxes; 5 objects repeat a box of their file exactly,
  so 7623 ids are seen on the planes;
- 7626 boxes have fractional corners. 7145 are 40 x 40 px (within float rounding): squares about a clicked
  point. The other 483 were sized by hand, from 1.27 px wide to 71.4 px wide and 62.5 px high;
- **408 boxes in 306 files reach past their image, by 1 to 20 px** (px: boxes, 1: 22, 2: 28, 3: 51, 4: 10,
  5: 53, 6: 32, 7: 21, 8: 32, 9: 31, 10: 14, 11: 27, 12: 27, 13: 3, 14: 23, 15: 6, 16: 7, 17: 8, 18: 4, 19: 2,
  20: 7), never by more than half a 40 px box: `overhang: 20`. None is without area or wholly outside:
  no `empty_boxes`;
- 298 pairs of boxes of a file overlap.

Planes read through the snippet were compared with a separate reading of the same members:

- all 1182 label planes, `instance` and `semantic`, equal the boxes painted by a second implementation (boolean
  masks over the pixels a box touches instead of cut slices), and all 1182 raw planes equal the member decoded
  with `imagecodecs.jpeg_decode` (values 0..237), through the snippet and the harness's `io` from a local copy of
  the zip behind the range server;
- from air.ug itself, in the order the issue asks for: the label plane of `plasmodium-phone-0002.xml` (z 1, 12
  boxes, none overhanging), then `plasmodium-phone-0001.xml` (z 0, 6 boxes; object 5, x 227.0439..267.0439,
  y 720.4983..760.4983, is painted on x 227..268, y 720..750), then the empty `plasmodium-phone-0900.xml`
  (z 899, all background), and the three raw planes. Open cost 1.34 MB in 4 requests (the zip's directory, the
  XMLs in one read, the first JPEG) and each new plane its JPEG, about 0.1 MB;
- a two-file glob (`...-000[12].xml`, `overhang: 11`), whose members are read one by one, gives the same planes.

The boxes were drawn on `plasmodium-phone-0001.jpg` and `-0234.jpg`: each frames one dark parasite dot at its
centre, and the boxes at the border end at it. `harness smoke` on the example fetched 1.34 MB;
`harness crop --n 4` wrote four crops with their labels (1.62 MB). The example binding's `snippets_commit` is
the commit before this snippet's own (a binding can't name the commit that adds it); a binding written by the
worker names a commit that contains the snippet.
