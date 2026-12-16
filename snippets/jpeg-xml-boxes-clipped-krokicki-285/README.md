# jpeg-xml-boxes-clipped-krokicki-285

Reads a set of numbered 2D files as one array, one file per z plane (`z` is kept for a single file too). The
files of one array are either

- **images**: 8-bit JPEG (`imagecodecs`, libjpeg). The samples are kept: an RGB file is three `c` planes
  (`zcyx`, c = R, G, B), a grey file none (`zyx`); or
- **XML box annotations** of the VOC-like kind that has **no `<size>`**: a root `<annotation>` with `<object>`s
  holding a class string in `<label>` (or, without one, `<name>`) and a `<bndbox>` of
  `xmin`/`ymin`/`xmax`/`ymax`, whole or fractional. Each file is rasterised (`zyx`, `uint16`) on the grid of
  **the JPEG of the same name** (`<stem>.xml` -> `<stem>.jpg`, extension from `image_ext`), whose header is read
  for it. A file without `<object>` is an all-background plane.

Which of the two is decided by the first file's leading bytes (`<` or not), never by its name.

It reads what `jpeg-xml-boxes-numbers` reads, with one difference: **a box that reaches past the edge of its
JPEG is cut to the image** instead of raising. On a file whose boxes all lie inside the image the two snippets
return the same plane. `tiff-jpeg-voc-zip-glob` and `jpeg-voc-zip-canvas-krokicki-28` (which also cuts) take
the grid from `<size>` and the class from `<name>`, and refuse a file without `<size>`.

- **URLs.** A plain file, a zip member `<zip url>::<member>`, a zip member glob `<zip url>::<pattern>` or a
  glob over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch`; `*` also crosses `/`). Globs are
  expanded with `io.expand` and sorted **by stem** (the name without its extension, as a string), so `…-*.jpg`
  and `…-*.xml` over the same stems pair plane for plane. The snippet cannot check that across arrays; the
  binding's `reasons` say why they pair.
- **Boxes** (`boxes` and `classes`: required for XML, refused for images):
  - `classes`: every class string the files use, in class id order. An object with a string that is not listed
    raises, so a class the record does not know is found rather than dropped.
  - `boxes: instance`: each box is filled with its 1-based `<object>` number in its file; ids restart in every
    file (plane). `boxes: semantic`: each box is filled with the 1-based position of its class in `classes`.
  - Background is 0. Corners are taken as 0-based image coordinates, x to the right and y down, with pixel
    `(y, x)` the unit square from `(x, y)` to `(x + 1, y + 1)`. The files do not say which convention their
    tool used.
  - **The cut.** The part of a box outside `0..width` and `0..height` of its JPEG is no pixel of the file and
    is dropped: `xmin`/`ymin` below 0 become 0, `xmax`/`ymax` beyond the image its width and height. The box
    then fills **every pixel it touches**: a fractional corner is moved outwards (`xmin`/`ymin` floored,
    `xmax`/`ymax` ceiled), so a box of y 720.4983..760.4983 on a 750-row image fills rows 720..749.
  - **What still raises:** a box with no area in the file (`xmax` not above `xmin`, or `ymax` not above
    `ymin`), a box of which nothing is left after the cut (wholly outside, or touching the image only along an
    edge), and a corner that is missing or not a finite number. The error names the file, the object number
    and the corners.
  - Boxes are painted largest first, by the area of the rectangle painted (after the cut), so where two overlap
    the smaller one is on top; of two equal ones the later in the file. An overlapped pixel carries one value,
    and a box that others cover completely (a box written twice, say) is not in the plane at all.
  - **Exif orientation.** The JPEG is returned as stored; an Exif `Orientation` is not applied. An annotation
    file *with* boxes whose JPEG has an orientation other than 1 raises: its stored pixels are turned against
    the displayed picture, and the file does not say which of the two the boxes were drawn on. A file without
    boxes is not affected.
  - An XML with a `DOCTYPE` or entity declaration, or a root other than `<annotation>`, raises.
- **The labels are boxes, not masks**: where a box was drawn, not an object's outline. Whether a binding may
  call that `instance` or `semantic` is a human's decision (see the example binding's `reasons`).
- **One array per shape: `numbers`, `skip`, `count`.** An array has one shape, and every file must have the
  first file's. A set of one shape needs neither `numbers` nor `skip`. For a set of several, a file's number is
  the last run of digits in its name: `numbers: [1, 13, 60-61]` keeps those files, `skip: [...]` keeps all the
  others; both take numbers and inclusive `a-b` runs, and every number listed must be a file's (a file that
  went missing raises instead of shifting z). `count` is the number of files the array must end up with. Give
  the image array and its annotation array the same `numbers`/`skip`.
- **Access.** `plane`: one file is one plane (all of its `c`). A stored member or Range-capable URL is read
  through `io.open`; a deflated member raises `NeedsFetch` and is staged whole with `io.fetch`. `open_array`
  reads the first file (annotations: the first XML and its JPEG), decoding nothing. Reading an annotation
  plane also gets its JPEG (for the header); `io` keeps it, so the raw plane of the same crop costs no more.
  The last decoded file is kept, so its three `c` planes decode once.
- **dtype.** `uint8` for images, `uint16` for boxes. **Voxel size:** `None` (JPEG densities are print sizes,
  and the XML has none).

## Choosing params

No other tool has to look into the files; the snippet's own errors say what they offer.

- `boxes`: `instance` or `semantic`, from what the record says the annotation is. An image array has neither
  `boxes` nor `classes`.
- `classes`: from the record. Bind the XMLs without it and open raises with the class strings of the first
  file and their object counts. A string that is not listed raises where it is met (the first file at open,
  the others at `read`), with all the class strings of that file; add it and run again. The snippet does not
  read every XML at open: each is a zip member of its own, and a set has thousands.
- `count`: the number of files from a complete listing (the record's, or `harness list <zip>::<glob>`). A
  wrong number raises at open and says how many files the urls choose.
- `numbers` / `skip`: only for a set of several image shapes. A file of another shape raises at `read`, naming
  the file and both shapes; a number that is no file's raises at open with the numbers there are (`1-1182`).
  Shapes are in the JPEG headers only, so someone has to read them once to write the list.
- `image_ext`: only when the JPEGs do not end in `.jpg`. A zip that has no image of an XML's name with that
  extension raises with the members it holds under the name (`…-0001.jpeg, …-0001.xml`).

## Known limits

- Shape and class checks beyond the first file, and every box check, happen at `read`, not at `open`: a bad
  box in file 900 is found when plane 899 is read.
- The cut loses the part of a box outside the image, and the painting loses what an overlapping box covers;
  both are in the nature of a raster of boxes.
- The shape groups of a mixed set are not discovered (see `numbers`).
- JPEG only (8-bit, 1 or 3 components); no TIFF or PNG, no CMYK, no 12-bit.
- `<pose>`, `<truncated>`, `<occluded>` and `<source>` are not read. More than 65,535 objects in a file raise.
- Tested on real data with zip members only (all deflated). Grey JPEGs, an Exif orientation, `<name>` in place
  of `<label>`, boxes that are empty or wholly outside and the other refusals were exercised on synthetic files
  through a stand-in for `io`; plain URLs and directory globs go through the same `io` calls but were not
  exercised.

## Example

`examples/air-ug-plasmodium-phonecamera-boxes.yaml`: a 124 MB zip (2364 deflated members) of 1182
smartphone-microscope JPEGs of Field-stained thick blood smears and one XML each. Every JPEG is 750x750, three
components, without Exif: one `zcyx` raw of `(1182, 3, 750, 750)` and one `zyx` label of `(1182, 750, 750)`,
`boxes: instance`.

948 XMLs hold 7628 boxes, all with `<label>plasmodium`; 234 have no `<object>`. 7626 boxes have fractional
corners and 7186 are 40x40 px squares. **408 boxes in 306 files reach past the image**, by up to 20 px (none
is empty or wholly outside); cut, each keeps at least 20 px of each side. 321 pairs of boxes overlap, and 5
boxes repeat another box of their file exactly and are covered by it, so 7623 ids appear in the planes.

While testing, every plane of both arrays was read through the snippet from a local copy of the zip and
compared with a separate reading of it (plain `zipfile`, `imagecodecs`, `ElementTree`, a per-pixel test of
which unit squares a box overlaps): all 1182 raw planes and all 1182 label planes are equal, in `instance` and
in `semantic` mode. `plasmodium-phone-0001.xml`, the file `jpeg-xml-boxes-numbers` fails on (object 5,
x 227.0439..267.0439, y 720.4983..760.4983), was read after `plasmodium-phone-0002.xml`: its box 5 fills rows
720..749 and columns 227..267. On the 876 files without a box past the edge the planes equal those of
`jpeg-xml-boxes-numbers`, which raises on the other 306. Box outlines drawn on three images (0001, 0010,
0234: boxes cut at the bottom, left and right edge) surround the stained dots. `harness smoke` on the binding
passes over the network (1.3 MB fetched), and `harness crop --n 4` wrote four crops whose previews show the
boxes about the parasites. The example binding's `snippets_commit` is the commit before this snippet's own (a
binding can't name the commit that adds it); a binding written by the worker names a commit that contains the
snippet.
