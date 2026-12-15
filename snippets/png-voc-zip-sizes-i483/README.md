# png-voc-zip-sizes-i483

Reads a zip of PNG images that **differ in height and width**, each with a Pascal VOC XML of its name, as arrays
of one shape: one image per z plane, and the XML's `<object>` boxes rasterised on the same plane.

Other readers each do part of it. `png-yolo-zip-glob` and `tiff-jpeg-voc-zip-glob` need every file of an array to
have the first file's shape and raise at `read` on another. `jpeg-voc-zip-canvas-krokicki-28` pairs images of
differing size with VOC boxes, but reads JPEG only and always pads. The PNG canvas snippets centre the image
and read no boxes. This snippet reads PNG, and lets the binding **choose between one array per image size and
one padded canvas** with `size`. It reads every XML at open, so it knows each image's size without fetching an
image: a VOC XML states its image's `<size>`, the XMLs are small and lie together in the zip (2,365 XMLs are
1.1 MB of the example's 5.3 GB zip).

- **URL.** One url: the zip (a plain URL; `<outer zip>::<inner zip member>` for a zip nested in another). The
  files inside it are chosen by params, not by a `::<glob>` url, which raises: which files an array holds
  depends on what the XMLs say, which a glob over names cannot express.
- **`images`, `annotations`** (both needed by every array). `fnmatch` patterns over the zip's member names (`*`
  also crosses `/`) for the PNGs and for the XMLs. They must match the same file names (without folder and
  extension): an image without XML or an XML without image raises at open and is named. Pairing is by member
  name only; an XML's `<filename>`, `<path>` and `<folder>` are not read (in the example they say `EMDS6`, the
  member names `EMDS7`). One folder per pattern: two matches of one file name raise.
- **`size`** says which of the matched files the array holds.
  - `size: [height, width]`: the files whose XML states that `<size>`. **Each plane is exactly its file**;
    nothing is added. One array per size reads the whole set.
  - `size: canvas`: all files. Every plane is the largest `<size>` height and the largest `<size>` width among
    the XMLs; a file sits unchanged at the **top left** of its plane (file pixel (y, x) is plane pixel (y, x),
    so a box's coordinates are plane coordinates) and the rest of the plane is 0, in the images and in the
    boxes. **This adds pixels the files do not hold**; see *What the fill means*.
  - Left out: all files where every XML states one size, and an error where they differ. The error, like the
    one for a size that no XML states, lists every size with its file count and first file.
  - Nothing is cropped or resampled either way.
- **Planes.** The chosen files in the order of their names as strings (`G006-001`, `G006-0011`, `G006-002`). An
  array of images and an array of boxes that are given the same `images`, `annotations` and `size` hold the
  same file in the same plane and have the same height and width; the binding only has to repeat the three.
- **Images** (no `boxes`): 8- or 16-bit grey or RGB PNG, interlaced or not, decoded by libpng (`imagecodecs`).
  Axes `zcyx` with c = R, G, B for RGB files, `zyx` for grey ones; `uint8` or `uint16`; all files of an array
  are of one kind. A PNG with a palette, with alpha, with 1-, 2- or 4-bit samples, or whose height and width
  are not its XML's `<size>`, raises and says what the file is (the first file at open, from its header; the
  others at `read`): the planes and the boxes are placed by `<size>`.
- **Boxes** (`boxes` and `classes`): `zyx`, `uint16`, 0 where no box is.
  - `boxes: instance` fills each box with its 1-based `<object>` number in its file (ids restart in every
    plane); `boxes: semantic` with the 1-based position of its `<name>` in `classes`.
  - `classes`: the `<name>`s in class id order; every name the array's XMLs use must be in it, and it may hold
    names that only the files of another size use. Give the arrays of all sizes the same list and they have
    the same ids.
  - A box covers the pixels `[ymin, ymax) x [xmin, xmax)`, as in `tiff-jpeg-voc-zip-glob` and
    `jpeg-voc-zip-canvas-krokicki-28` (labelImg, whose XML layout the example's files have, stores the corners
    of the drawn rectangle in 0-based image coordinates). On the same XMLs this snippet's `canvas` boxes equal
    `jpeg-voc-zip-canvas-krokicki-28`'s on every plane.
  - A box that reaches past its image is cut to it. A box that keeps no pixel (empty, or wholly outside)
    raises, as does a corner that is not a whole number.
  - Boxes are painted largest first (by the area the XML gives), so where two overlap the smaller one is on
    top; of two equal boxes the later one in the file. An overlapped pixel carries one value and the other
    box's claim to it is lost: a box that others cover completely is not in the plane at all.
  - An XML without `<object>` is an all-background plane. An XML with a `DOCTYPE` or entity declaration or a
    root other than `<annotation>` raises.
- **The labels are boxes, not masks.** The array says where a box was drawn, not where an object's outline is.
  Whether a binding may call that `instance` or `semantic` is a human's decision.
- **Access.** `plane`: a PNG is one deflate stream and is decoded whole whatever the region; the last plane
  built is kept, so the c planes of one image cost one decode. A plane of boxes costs no bytes (the XMLs were
  read at open). The zip is read by range through `io.open` (its directory and the XMLs at open, plus the start
  of the first PNG for its header; each image's bytes when `read` asks, in `io`'s 1 MiB blocks); a deflated
  inner zip or a server without Range raises `NeedsFetch` and the whole zip is staged with `io.fetch`.
- **Voxel size:** `None`. A PNG's `pHYs` is a print density and VOC XML has none.

## Choosing params

Nothing has to be measured, and no other tool has to look into the files; each error lists the choices:

- `images`, `annotations`: leave one out and the error lists what the zip holds as ready patterns with file
  counts: `'EMDS7/*.png' (2365), 'EMDS7xml/*.xml' (2365)`. A pattern that matches nothing gives the same list.
- `size`: give `images` and `annotations` alone. Where the images differ the error lists the sizes as the
  values to give: `[1536, 2048] (1088 files, the first EMDS7-G001-001-0400), [768, 1024] (336 files, the first
  EMDS7-G001-026-0400), ...`, and names the canvas (`1536x2048`). Few sizes: one raw per size, each with its
  labels, and nothing is padded. Many sizes (hundreds of arrays otherwise): `canvas`, with what the fill means.
- `boxes`: `instance` or `semantic`, from what the record says the annotation is; an array without it is the
  images.
- `classes`: from the record; give `boxes` without it (or with a wrong list) and the error names every `<name>`
  in the matched XMLs of every size, sorted, with its object count: `'G001' (178), ..., 'unknown' (8088)`.
- The array's shape, which `harness smoke` prints, shows the planes a size has.

## What the fill means (`size: canvas` only)

- The 0 beyond an image is not data, and an image may hold real 0 pixels too. A plane's image extent is its
  XML's `<size>`; the plane does not carry it.
- The harness draws crops anywhere on the canvas. A crop can show the right or bottom edge of an image with
  black beyond it, and its intensity stretch includes the fill; on a bright background that is a black frame
  the photograph does not have. A crop wholly in the fill is constant and the harness's content filter drops
  it.
- One large image sets the canvas for all. In the example a canvas would be 1536x2048 and 40% of it fill
  (1,277 of the 2,365 images cover a quarter of their plane), which is why the example binds one array per size.

## Known limits

- One array per size means as many raws as there are sizes, each with its labels; the planes of a size are not
  contiguous in name order, and a class of objects can be spread over several arrays.
- Open reads and parses every matched XML, for each array and whatever its `size` (2,365 XMLs: 0.2 s from a
  local file, 2.3 MB over HTTP with the zip's directory, which `io` fetches once for all arrays of a job), and
  keeps every box of a boxes array in memory.
- Sizes, bit depth and grey/RGB agreement of the PNGs are checked at `read`, image by image (the first image's
  header at open).
- Each image is decoded whole and each plane is in memory whole; reading a z range stacks that many.
- Read by range, an image costs the 1 MiB blocks it lies in; reading every plane costs the zip's size.
- No palette, alpha, tRNS transparency or samples below 8 bits; no JPEG or TIFF (`jpeg-voc-zip-canvas-krokicki-28`,
  `tiff-jpeg-voc-zip-glob`); no polygons.
- VOC fields other than `<size>` (height, width), `<object><name>` and `<bndbox>` are not read (`difficult`,
  `truncated`, `pose`, `<depth>`, `<filename>`, `<path>`).
- More than 65,535 objects in one file, or classes, raise.
- The box convention is not stated in the files. In the example no `xmin` or `ymin` is 0: the smallest are 1
  (in 2,364 boxes) and the largest `xmax` and `ymax` are the image's width and height, so a box drawn from an
  image's left or top edge leaves that edge's first pixel column or row unpainted. Read as 1-based inclusive
  corners instead, every box would be one column and one row larger at its left and top.
- A scale bar drawn into the pixels (the example's images have one, `10um`) is image content to this snippet.
- Grey and 16-bit files, `canvas` on files that need no size, a nested zip and the refusals were exercised on
  synthetic zips only; the example is 8-bit RGB PNGs in a plain zip URL.

## Example

`examples/figshare-16869571-emds-7-microorganism-detection.yaml`: EMDS-7, one 5.3 GB zip (all members
deflated) of brightfield photographs of environmental microorganisms. `EMDS7/` holds 2,365 8-bit RGB PNGs and
`EMDS7xml/` one VOC XML per image, 13,216 boxes in 42 names (`G001`..`G041`, `unknown`). The XMLs state five
sizes: 1536x2048 (1,088 files), 768x1024 (336), 768x1025 (331), 769x1025 (316) and 769x1024 (294). Bound as
five `zcyx` raws, one per size, each with an `instance` and a `semantic` label.

Tested on all files, from a downloaded copy of the zip: every plane of the fifteen arrays read through the
snippet (2,365 images, and the `instance` and `semantic` box planes of each) equals a separate reading of the
zip (plain `zipfile`, `imagecodecs`, `ElementTree` and a separate rasterisation; 27 of the PNGs also decoded
with `pypng`, a pure Python decoder). Every PNG is 8-bit RGB, not interlaced, and has the height and width of
its XML's `<size>`; no box reaches past its image, and every box keeps at least one pixel of its own in the
`instance` planes. With `size: canvas` the array is `(2365, 3, 1536, 2048)`; its box planes equal
`jpeg-voc-zip-canvas-krokicki-28`'s on all 2,365 planes, and 44 of its image planes were compared, each file at
the top left with 0 beyond it. The files the issue names were also read over the network, by range, each with
its XML's boxes: `EMDS7-G001-001-0400` (1536x2048, plane 0 of raw 0), then `EMDS7-G022-115-0400` (768x1024,
plane 152 of raw 1) and `EMDS7-G003-152-0400` (769x1024, plane 40 of raw 3), and `EMDS7-G006-0011-0400`, the
one name with a four-digit number (plane 156 of raw 0). `harness smoke` on the binding fetched 13.8 MB.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
