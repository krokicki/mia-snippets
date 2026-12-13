# png-voc-zip-canvas-krokicki-331

Reads a zip of PNG images that **differ in height and width**, each with a Pascal VOC XML of its name, as
arrays of one shape: one image per z plane, and the XML's `<object>` boxes rasterised on the same plane. It is
what `jpeg-voc-zip-canvas-krokicki-28` does, for PNG: that snippet reads JPEG only, `tiff-jpeg-voc-zip-glob`
needs every file of an array to have one shape, and the PNG canvas snippets (`png-zip-canvas-glob-krokicki-73`
and kin) read no boxes and centre the image, so they cannot be paired with a VOC reader.

A VOC XML states its image's `<size>`, the XMLs are small and lie together in the zip, so the snippet **reads
all of them at open** and knows every height and width before any pixel (the example: 2,365 XMLs and the zip's
directory are 2.3 MB of a 5.3 GB zip; the PNG headers of the same files would cost 2.3 GB of requests). It
offers two ways to make arrays of one shape from them:

- **`size: [height, width]`: one array per size, nothing added.** The array holds only the images whose
  `<size>` is exactly this, in name order. Use it where the files have a few sizes (the example has five).
- **No `size`: one canvas. This adds pixels the files do not hold.** Every plane is the largest `<size>` height
  and the largest `<size>` width among the array's XMLs. A file sits unchanged at the **top left** of its plane
  (file pixel (y, x) is plane pixel (y, x), so a box's coordinates are plane coordinates) and the rest of the
  plane is 0, in the images and in the boxes. See *What the fill means*.

Nothing is cropped or resampled in either.

- **URL.** One url: the zip (a plain URL; `<outer zip>::<inner zip member>` for a zip nested in another). The
  files inside it are chosen by params, not by a `::<glob>` url, which raises: the harness's `fetch` and `stage`
  fetch every binding url, and the zip is one download in a few large requests where two member globs would be
  one request per file.
- **`images`, `annotations`** (both needed by every array). `fnmatch` patterns over the zip's member names (`*`
  also crosses `/`) for the PNGs and for the XMLs. They must match the same file names (without folder and
  extension): an image without XML or an XML without image raises at open and is named. The sorted names (as
  strings) are the z planes. An array of images and an array of boxes that are given the same `images`,
  `annotations` and `size` therefore hold the same file in the same plane and have the same shape; the snippet
  checks this within each array, the binding only has to repeat the params. One folder per pattern: two matches
  of one file name raise.
- **Images** (no `boxes`): 8 or 16 bit, grey or RGB PNG, decoded by libpng (`imagecodecs`). Axes `zcyx` with
  c = R, G, B for RGB files, `zyx` for grey ones; `uint8` or `uint16`. All files of an array have the bit depth
  and colour type of the first. A PNG whose height and width are not its XML's `<size>` raises (the first at
  open, from its header; the others at `read`): the planes and the boxes are placed by `<size>`. Palette PNGs,
  PNGs with an alpha sample or a transparent colour (`tRNS`), and 1, 2 and 4 bit ones raise and say what they
  are.
- **Boxes** (`boxes` and `classes`): `zyx`, `uint16`, 0 where no box is.
  - `boxes: instance` fills each box with its 1-based `<object>` number in its file (ids restart in every
    plane); `boxes: semantic` with the 1-based position of its `<name>` in `classes`.
  - `classes`: every `<name>` the array's XMLs use, in class id order. Open reads every XML, so a missing list
    or a name that is not listed raises there, with all the names the array's XMLs use and their object counts.
    Names that no XML of the array uses may be listed: arrays of several sizes share one list, and an id means
    the same class in each.
  - A box covers the pixels `[ymin, ymax) x [xmin, xmax)`, as in `tiff-jpeg-voc-zip-glob` and
    `jpeg-voc-zip-canvas-krokicki-28` (labelImg stores the corners of the drawn rectangle; in the example no
    corner is below 1 and 2,365 boxes end exactly at their image's width or height).
  - **A box that reaches past its image is cut to it**; the part outside is no pixel of the file. A box that
    keeps no pixel (empty, or wholly outside) raises, as does a corner that is not a whole number. The example
    has neither.
  - Boxes are painted largest first (by the area the XML gives), so where two overlap the smaller one is on
    top; of two equal boxes the later one in the file. An overlapped pixel carries one value and the other
    box's claim to it is lost: a box that others cover completely is not in the plane at all (none in the
    example).
  - An XML without `<object>` is an all-background plane. An XML with a `DOCTYPE` or entity declaration or a
    root other than `<annotation>` raises.
- **The labels are boxes, not masks.** The array says where a box was drawn, not where an object's outline is.
  Whether a binding may call that `instance` or `semantic` is a human's decision.
- **Access.** `plane`: a PNG is one deflate stream, so an image is inflated and decoded whole whatever the
  region, and the last plane built is kept, so the c planes and patches of one image cost one decode. A region
  that lies wholly on the fill (canvas form) is answered without reading the file. The zip is read by range
  through `io.open`: its directory and the XMLs at open, and an image's bytes in one read when `read` asks (its
  local header and data, in `io`'s 1 MiB blocks; length and CRC-32 are checked against the zip's directory). A
  deflated inner zip or a server without Range raises `NeedsFetch` and the whole zip is staged with `io.fetch`.
- **Voxel size:** `None`; a PNG's `pHYs` is a print size and VOC XML has none.

## Choosing params

Nothing has to be measured, and no other tool has to look into the files:

- `images`, `annotations`: leave one out and the error lists what the zip holds as ready patterns with file
  counts, e.g. `'EMDS7/*.png' (2365), 'EMDS7xml/*.xml' (2365)`. A pattern that matches nothing gives the same
  list.
- `size`: give one that no file has, `size: [1, 1]`, and the error lists every `<size>` of the matched XMLs
  with its file count, most frequent first, e.g. `[1536, 2048] (1088), [768, 1024] (336), [768, 1025] (331),
  [769, 1025] (316), [769, 1024] (294)`. A few sizes: bind one raw (and its labels) per size. Hundreds of
  sizes: leave `size` out and take the canvas; the array's shape, which `harness smoke` prints, shows it.
- `boxes`: `instance` or `semantic`, from what the record says the annotation is; an array without it is the
  images.
- `classes`: from the record; give `boxes` without it (or with a wrong list) and the error names every
  `<name>` in the array's XMLs with its count.

## What the fill means

Only without `size`:

- The 0 beyond an image is not data, and an image may hold real 0 pixels too. A plane's image extent is its
  XML's `<size>`; the plane does not carry it.
- The harness draws crops anywhere on the canvas. A crop can therefore show the right or bottom edge of an
  image with black beyond it, and its intensity stretch includes the fill. Where the images have a bright
  background (the example: brightfield micrographs) that is a black frame the photograph does not have. A crop
  that lies wholly in the fill is constant and the harness's content filter drops it; a crop aimed at an
  annotation always holds image.
- One large image sets the canvas for all. In the example the canvas is 1536x2048, the 1,277 images of about
  768x1024 fill a quarter of their planes, and 40.5% of the array would be fill; hence `size` there.

## Known limits

- With `size`, a set is as many arrays as it has sizes, and the snippet does not join sizes that differ by a
  pixel (the example's 768x1024, 768x1025, 769x1024 and 769x1025 are four arrays). Without it, the fill, above.
  A set whose images share one shape needs neither, and `tiff-jpeg-voc-zip-glob` reads it as well.
- Open reads and parses every XML the pattern matches (about a second for the example's 2,365; 2.3 MB over HTTP), for
  the images as for the boxes and whatever `size` says, and keeps every box of a boxes array in memory. Arrays
  of one job share the downloaded blocks, not the parsing.
- Height, width, bit depth and colour type of the PNGs are checked at `read`, image by image (the first
  image's header at open).
- Each image is decoded whole and each plane is in memory whole; reading a z range stacks that many.
- Read by range, an image costs the 1 MiB blocks it lies in; reading every plane costs the zip's size.
- VOC fields other than `<size>` (height, width), `<object><name>` and `<bndbox>` are not read (`difficult`,
  `truncated`, `pose`, `<filename>`, `<depth>`). In the example `<filename>` names an EMDS6 file, so it could
  not pair the files; the member names do.
- More than 65,535 objects in one file raise. No palette, alpha, `tRNS` or sub-byte PNG, no JPEG or TIFF, no
  polygons.
- Grey and 16 bit files, stored members, a local header with a long extra field, a nested zip, a server
  without Range, boxes reaching past their image and the errors were exercised on synthetic zips only
  (17 tests over a local range server, PNGs written by a separate encoder); interlaced PNGs not at all. The
  example is 8 bit RGB PNGs, deflated, in a plain zip URL.

## Example

`examples/figshare-16869571-emds-7-microorganism-detection.yaml`: EMDS-7, one 5.3 GB zip on figshare (4,730
members, all deflated): `EMDS7/` holds 2,365 RGB `uint8` PNGs of environmental microorganisms and `EMDS7xml/`
their labelImg XMLs with 13,216 boxes under 42 names (`G001` to `G041` and `unknown`). The XMLs state five
sizes: 1536x2048 (1,088 files), 768x1024 (336), 768x1025 (331), 769x1025 (316) and 769x1024 (294). Bound with
`size` as five `zcyx` raws, `(1088, 3, 1536, 2048)` to `(294, 3, 769, 1024)`, each with an `instance` and a
`semantic` label of the same planes.

Tested on the real zip, read by range through the harness's `io`:

- `harness smoke` and `harness crop --n 8` of the example binding (crops, their labels and overlays looked at);
  `harness smoke` of the canvas form too, `(2365, 3, 1536, 2048)` with labels `(2365, 1536, 2048)`.
- 154 files, the four the issue names and 30 drawn at random of each size, read through the snippet in **both**
  forms and compared with a separate reading (the member fetched whole by the harness, decoded apart, the
  boxes rasterised apart): in the canvas form every plane holds its file at the top left and 0 elsewhere, with
  `size` every plane is its file, every PNG has its XML's `<size>`, and every box plane equals the separate
  rasterisation. The canvas form read `EMDS7-G001-001-0400` (1536x2048, plane 0) and then
  `EMDS7-G003-102-0400` (769x1024, plane 147), `EMDS7-G022-066-0400` (768x1024, plane 1330) and
  `EMDS7-G038-034-0400` (769x1025, plane 2217), also by window, by channel, on the fill and across the image's
  edge.
- `EMDS7-G001-001-0400` and `EMDS7-G003-102-0400` were also compared with a PNG decoder written for the test
  (zlib and the row filters), so that the comparison does not rest on `imagecodecs` alone.

Not every file was read: the other 2,211 PNGs are known by their XML's `<size>` and by the header scan the
issue reports (`png-zip-canvas-glob-krokicki-73` read all 2,365 headers, which it does only where they agree in
bit depth and colour type), and a file that differs raises at `read`. The example binding's
`snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds it); a
binding written by the worker names a commit that contains the snippet.
