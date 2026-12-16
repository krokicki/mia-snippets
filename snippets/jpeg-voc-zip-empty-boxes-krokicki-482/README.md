# jpeg-voc-zip-empty-boxes-krokicki-482

Reads a zip of JPEG images, each with a Pascal VOC XML of its name, as arrays of one shape: one image per z
plane, and the XML's `<object>` boxes rasterised on the same plane. It is what `jpeg-voc-zip-canvas-krokicki-28`
does, with two differences:

- **A box of zero width or height is left out instead of raising.** `jpeg-voc-zip-canvas-krokicki-28`,
  `tiff-jpeg-voc-zip-glob` and `jpeg-xml-boxes-numbers` raise on a box that keeps no pixel, so one stray click
  in one XML stops them from reading a whole set (the example: 1 box of 5,821). See *Boxes of zero width or
  height*.
- **`size`** makes the array the images of exactly one `<size>`, unpadded, as in
  `png-voc-zip-canvas-krokicki-331`. Without it the images of differing size are put on one canvas, as in
  `jpeg-voc-zip-canvas-krokicki-28`.

A VOC XML states its image's `<size>`, the XMLs are small and lie together in the zip, so the snippet **reads
all of them at open** and knows every height, width, class name and box before any pixel (the example: 4,000
XMLs and the zip's directory are 2.9 MB of a 2.0 GB zip).

## Boxes of zero width or height

A box covers the pixels `[ymin, ymax) x [xmin, xmax)`. A box whose `xmin` equals its `xmax`, or whose `ymin`
equals its `ymax`, therefore covers no pixel. The rule for it:

- **It is left out of the plane**: nothing is painted for it, and it is not widened to a line of pixels (the
  XML does not say that a pixel was meant; in the example it is a 0x1 stray click inside another box of the
  same class).
- **The other objects keep their numbers.** With `boxes: instance` a box is filled with the 1-based number of
  its `<object>` in its file, counting the empty ones: in a file whose box 2 is empty, the plane holds ids 1
  and 3.
- **Open counts them.** The array of boxes carries them as `empty_boxes`, a list of
  `<member> box <n> ('<name>', x <xmin>..<xmax>, y <ymin>..<ymax>)`, and the error that lists the class names
  (a `boxes` array without `classes`, or with a name missing) states their number and lists them (the first
  40), so a binding's author sees them without any other tool. It says `0 of the <objects>` where there are
  none.
- Its `<name>` counts as used: `classes` must list it, and the object counts in the error include it.
- An XML whose boxes are all empty is an all-background plane, like one without `<object>`.

Only this is tolerated. A box whose max is **below** its min raises (the snippet does not guess which corners
were meant), as does a box of some width and height that lies wholly outside its image, and a corner that is
not a whole number.

## What it reads

- **URL.** One url: the zip (a plain URL; `<outer zip>::<inner zip member>` for a zip nested in another). The
  files inside it are chosen by params, not by a `::<glob>` url, which raises: the harness's `fetch` and `stage`
  fetch every binding url, and the zip is one download in a few large requests where two member globs would be
  one request per file (8,000 for the example).
- **`images`, `annotations`** (both needed by every array). `fnmatch` patterns over the zip's member names (`*`
  also crosses `/`; the match is case sensitive, `*.JPG` is not `*.jpg`) for the JPEGs and for the XMLs. They
  must match the same file names (without folder and extension): an image without XML or an XML without image
  raises at open and is named. The sorted names (as strings) are the z planes. An array of images and an array
  of boxes that are given the same `images`, `annotations` and `size` therefore hold the same file in the same
  plane and have the same shape; the snippet checks this within each array, the binding only has to repeat the
  params. One folder per pattern: two matches of one file name raise.
- **`size: [height, width]`: one array per size, nothing added.** The array holds only the images whose
  `<size>` is exactly this, in name order. Use it where the files have a few sizes (the example has two).
- **No `size`: one canvas. This adds pixels the files do not hold.** Every plane is the largest `<size>` height
  and the largest `<size>` width among the array's XMLs. A file sits unchanged at the **top left** of its plane
  (file pixel (y, x) is plane pixel (y, x), so a box's coordinates are plane coordinates) and the rest of the
  plane is 0, in the images and in the boxes. See *What the fill means*. Where all files have one size the
  canvas is that size and nothing is added.
- **Images** (no `boxes`): baseline or progressive 8-bit JPEG, grey or three-sample, decoded by libjpeg
  (`imagecodecs`). Axes `zcyx` with c = R, G, B for colour files, `zyx` for grey ones; `uint8`. All files of an
  array are one or the other, as the first is. A JPEG whose height and width are not its XML's `<size>` raises
  (the first at open, from its header; the others at `read`): the planes and the boxes are placed by `<size>`.
  An EXIF orientation is not applied (the pixels are as stored, which is what `<size>` is checked against).
- **Boxes** (`boxes` and `classes`): `zyx`, `uint16`, 0 where no box is.
  - `boxes: instance` fills each box with its 1-based `<object>` number in its file (ids restart in every
    plane); `boxes: semantic` with the 1-based position of its `<name>` in `classes`.
  - `classes`: every `<name>` the array's XMLs use, in class id order. Open reads every XML, so a missing list
    or a name that is not listed raises there, with all the names the array's XMLs use, their object counts and
    the empty boxes. Names that no XML of the array uses may be listed: arrays of several sizes share one list,
    and an id means the same class in each.
  - A box covers the pixels `[ymin, ymax) x [xmin, xmax)`, as in `tiff-jpeg-voc-zip-glob`,
    `jpeg-voc-zip-canvas-krokicki-28` and `png-voc-zip-canvas-krokicki-331` (labelImg stores the corners of the
    drawn rectangle; in the example no corner is below 1 and 462 boxes touch an edge of their image).
  - **A box that reaches past its image is cut to it**; the part outside is no pixel of the file. The example
    has none.
  - Boxes are painted largest first (by the area the XML gives), so where two overlap the smaller one is on
    top; of two equal boxes the later one in the file. An overlapped pixel carries one value and the other
    box's claim to it is lost: a box that others cover completely is not in the plane at all.
  - An XML with a `DOCTYPE` or entity declaration or a root other than `<annotation>` raises.
- **The labels are boxes, not masks.** The array says where a box was drawn, not where an object's outline is.
  Whether a binding may call that `instance` or `semantic` is a human's decision.
- **Access.** `plane`: a JPEG is decoded whole whatever the region, and the last plane built is kept, so the c
  planes and patches of one image cost one decode. A region that lies wholly on the fill (canvas form) is
  answered without reading the file. The zip is read by range through `io.open`: its directory and the XMLs at
  open, and an image's bytes in one read when `read` asks (its local header and data, in `io`'s 1 MiB blocks;
  length and CRC-32 are checked against the zip's directory). A deflated inner zip or a server without Range
  raises `NeedsFetch` and the whole zip is staged with `io.fetch`.
- **Voxel size:** `None`; a JPEG's density is a print size and VOC XML has none.

## Choosing params

Nothing has to be measured, and no other tool has to look into the files:

- `images`, `annotations`: leave one out and the error lists what the zip holds as ready patterns with file
  counts, e.g. `'train_val_test/images/*.JPG' (4000), 'train_val_test/labels/*.xml' (4000)`. A pattern that
  matches nothing gives the same list.
- `size`: give one that no file has, `size: [1, 1]`, and the error lists every `<size>` of the matched XMLs
  with its file count, most frequent first, e.g. `[1216, 1824] (3989), [1824, 2736] (11)`. A few sizes: bind
  one raw (and its labels) per size. One size: leave `size` out. Hundreds of sizes: leave `size` out and take
  the canvas; the array's shape, which `harness smoke` prints, shows it.
- `boxes`: `instance` or `semantic`, from what the record says the annotation is; an array without it is the
  images.
- `classes`: from the record; give `boxes` without it (or with a wrong list) and the error names every
  `<name>` in the array's XMLs with its count, and the boxes that are left out, e.g. `The 4000 XMLs of the array
  use, with their object counts: 'Ar' (2808), 'Do' (1352), 'Eu' (432), 'Mo' (669), 'Ne' (560). Boxes of zero
  width or height, which hold no pixel and are left out of the planes: 1 of the 5821
  (train_val_test/labels/230220095405.xml box 2 ('Ar', x 766..766, y 110..111))`. A binding says in its
  `reasons` how many boxes are left out.

## What the fill means

Only without `size`, and only where the sizes differ:

- The 0 beyond an image is not data, and an image may hold real 0 pixels too. A plane's image extent is its
  XML's `<size>`; the plane does not carry it.
- The harness draws crops anywhere on the canvas. A crop can therefore show the right or bottom edge of an
  image with black beyond it, and its intensity stretch includes the fill. Where the images have a bright
  background (the example: brightfield micrographs) that is a black frame the photograph does not have. A crop
  that lies wholly in the fill is constant and the harness's content filter drops it; a crop aimed at an
  annotation always holds image.
- One large image sets the canvas for all. In the example the canvas would be 1824x2736 for 11 images, the
  other 3,989 would fill four ninths of their planes, and 55% of the array would be fill; hence `size` there.

## Known limits

- An empty box is dropped without a trace in the plane: the plane does not say that an object was annotated
  there. `empty_boxes` and the error above are the only record; nothing counts them at `read`.
- With `size`, a set is as many arrays as it has sizes, and the snippet does not join sizes that differ by a
  pixel. Without it, the fill, above.
- Open reads and parses every XML the pattern matches (under a second for the example's 4,000 once the bytes
  are there; 2.9 MB over HTTP with the zip's directory), for the images as for the boxes and whatever `size`
  says, and keeps every box of a boxes array in memory. Arrays of one job share the downloaded blocks, not the
  parsing.
- Height, width and grey/colour agreement of the JPEGs are checked at `read`, image by image (the first
  image's header at open, for which its member is read whole).
- Each image is decoded whole and each plane is in memory whole; reading a z range stacks that many.
- Read by range, an image costs the 1 MiB blocks it lies in; reading every plane costs the zip's size.
- VOC fields other than `<size>` (height, width), `<object><name>` and `<bndbox>` are not read (`difficult`,
  `truncated`, `pose`, `<filename>`, `<depth>`). In the example `<filename>` says `.jpg` where the member is
  `.JPG`; the member names pair the files.
- More than 65,535 objects in one file raise. No 12-bit or four-sample JPEG, no PNG or TIFF, no polygons.
- Grey files, stored members, the canvas form, a zero-height box, boxes reaching past their image, a nested
  zip, a server without Range and the errors were exercised on synthetic zips only (15 tests over a local
  range server). The example is colour JPEGs, deflated, in a plain zip URL, bound with `size`, with one
  zero-width box.

## Example

`examples/zenodo-15210103-md-as-2025-activated-sludge-microfauna.yaml`: MD-AS-2025, one 2.0 GB zip on Zenodo
(8,000 files, all deflated): `train_val_test/images/` holds 4,000 RGB `uint8` JPEGs of activated sludge
(brightfield, 10x) and `train_val_test/labels/` their labelImg XMLs with 5,821 boxes under five names: `Ar`
(2,808), `Do` (1,352), `Mo` (669), `Ne` (560) and `Eu` (432), abbreviations whose key is not in the archive.
The XMLs state two sizes: 1216x1824 (3,989 files, 5,804 boxes) and 1824x2736 (11 files, 17 boxes). Bound with
`size` as two `zcyx` raws, `(3989, 3, 1216, 1824)` and `(11, 3, 1824, 2736)`, each with an `instance` and a
`semantic` label of the same planes.

One box is empty: `train_val_test/labels/230220095405.xml`, box 2, `Ar`, x 766..766, y 110..111 (zero width).
It lies in the bottom right corner of box 3 of the same file (`Ar`, x 697..768, y 40..113). The file is plane
3284 of raw 0, whose instance plane holds ids 1 and 3 and whose semantic plane holds id 1 (`Ar`).

Tested on the real zip:

- `harness smoke` of the example binding, read by range through the harness's `io`: all six arrays open and a
  patch of raw 0 and its two labels is read, for 6.1 MB (the zip's directory, the 4,000 XMLs and two JPEGs).
  `harness crop --n 4` and `--n 8` made every crop they were asked for (7.1 MB and 9.2 MB), the overlays were
  looked at, and `harness verify` found one fault in each crop, `crop.json has no licence`: the record block
  of the issue has no licence field, which is not the snippet's.
- **All 4,000 images and all 8,000 label planes** (instance and semantic) were read through the snippet from a
  copy of the zip that `io.fetch` staged, and compared with a separate reading of it (plain `zipfile`,
  `imagecodecs`, `ElementTree`, and a rasterisation written apart from the snippet's: each pixel takes the
  smallest box that covers it, the later of equal ones): every plane equals it, every JPEG is colour and has
  its XML's `<size>`. The decoder is the same library on both sides, so this checks the placing of files and
  boxes, not libjpeg.
- The issue's order: `220614141750_1200` (plane 0 of raw 0; one `Do` box, instance id 1, semantic id 2) was
  read first, then `230220095405` (plane 3284; instance ids 1 and 3, semantic id 1), and both were looked at
  with their boxes drawn: the boxes lie on the organisms, and nothing is painted at x 766, y 110.
- Windows, single channels, a z range and an empty z range of raw 0 agree with the whole planes.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
