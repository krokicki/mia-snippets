# png-zip-canvas-glob-i333

Reads a set of grey PNG images that **differ in height and width**, members of a zip, as one array: one image
per z plane. `image-tiles-glob` requires every file of an array to have the first file's shape, and `jpeg-zip-canvas-glob` reads JPEG only; this one is for sets where
nearly every file has its own size, such as object crops cut to each object. It differs from
`jpeg-zip-canvas-glob` in the format and in that it finds the canvas itself.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas (height,
width). An image's pixels sit unchanged in the centre of its plane; the rest of the plane is 0. That is the only
way a set of differently sized images fits the `Array` contract without one binding entry per file, and it has a
price: see *What the fill means*.

- **URLs.** Each URL names one zip that holds images: a plain `<zip url>`, or `<outer zip url>::<inner zip
  member>` for a zip nested in another. An outer member glob (`<outer zip url>::*/images.zip`) is expanded with
  `io.expand` and stands for every inner zip it matches. Several URLs are concatenated in binding order, and a
  zip named twice raises.
- **`glob`** (required) picks the images inside each zip: an `fnmatch` pattern over member names (`*` also
  crosses `/`), matches sorted by name within a zip (as strings: `a_10.png` before `a_9.png`). Only the pattern
  decides what an image is, so names with dots that are no extension (`Pennales_sp._boxy_1.png`) are read like
  any other. A pattern with no match raises and lists the zip's folders. The pattern is a param and not a
  `::<glob>` part of the URL so that the URL is the zip: `harness fetch` and `stage` fetch every binding URL, and
  one zip is one download in a few large requests, where a member glob is one request per image (63,074 for the
  example). A URL whose `::` part is a pattern over images raises (`... is not a zip`), and so does one with two
  `::`.
- **The canvas.** Without `params.canvas`, `open_array` reads the PNG header (IHDR: width, height, bit depth,
  colour type) of every matched image and the canvas is the largest height and the largest width among them
  (not always those of one image). Stored members are read where they lie in the zip, neighbours in pieces of up
  to 32 MiB, so this costs about the bytes of the zip that the matched images span (the whole zip when the glob
  takes every member: 508.9 MB and 16 s for the example), once per job, and nothing when the zip is in the raw
  cache. A deflated member is inflated from its start. Images far apart in the zip are read each on their own.
- **`canvas: [height, width]`** (optional) gives the canvas and spares that read: only the first image's header
  is read at open, the others are checked when `read` decodes them. Give the numbers the snippet measured (see
  *Choosing params*). An image of `h x w` occupies rows `(height - h) // 2` to `+ h` and columns
  `(width - w) // 2` to `+ w`; every other pixel is 0. An image taller or wider than a given canvas raises at
  `read`, naming the file and its size: nothing is ever cropped.
- **Files.** Grey PNG (colour type 0) of 8 or 16 bits, interlaced or not, any height and width. Every image of
  one array has the first image's bit depth. RGB, palette and alpha PNGs, grey PNGs of 1, 2 or 4 bits, and files
  that are not PNG raise with the file's name and what it is: at open when the canvas is measured, at `read` when
  it is given.
  A grey PNG with a transparent value (a tRNS chunk, which the header does not show) raises at `read`.
- **Axes.** `zyx`; `z` is there for one image too. The z axis is a stack of independent images in name order,
  not depth.
- **Access.** `plane`: a PNG is decoded whole whatever the region (`imagecodecs.png_decode`; `zipfile` inflates a
  deflated member and checks every member's CRC). The last plane built is kept. A zip that `io.open` can read by
  range (a plain URL, a stored member of an outer zip) is read that way: its directory at open, each image's
  bytes when `read` asks (in `io`'s 1 MiB blocks). A deflated inner zip, or a server ignoring Range, raises
  `NeedsFetch` and the whole zip is staged with `io.fetch` at open. No pixel is decoded at open.
- **dtype.** `uint8` or `uint16`, from the first image's bit depth. **Voxel size:** `None`. A PNG's only
  calibration is the pHYs chunk, a print density where it is present at all (the example's files have none);
  the snippet does not read it.

## What the fill means

- The 0 around an image is not data. An image may hold real 0 pixels too, so in general the fill cannot be told
  from data by its value; an image's extent can be recomputed from its height and width only. (In the example no
  image pixel is 0: the 898,344,394 pixels of its 63,074 images range from 4 to 255, so there every 0 is fill.)
- The harness draws crops anywhere on the canvas. A crop therefore shows an image, or a part of it, with black
  around it, and its intensity stretch includes the fill. A crop that holds no image pixel is constant and the
  harness's content filter drops it; so is a crop whose image covers less than 5% of it.
- One large image makes every other plane of the array mostly fill. The glob is the only way to split a set, so
  images of very different sizes can be bound as several arrays only where the member names tell them apart (one
  array per folder, say). The harness draws its crops from several arrays in proportion to their planes times
  the positions of a crop on one, so arrays with large canvases then take most of the crops; within one array
  every image is as likely as any other.
- The planes are independent images. z is the order of the member names, not depth, and position on the canvas
  says nothing about where an image lay in the field it was cut from.

## Choosing params

No param needs `harness describe`: the snippet says what the zip offers.

- `glob`: the record's path pattern for the images, anchored at their folder. A pattern that matches nothing
  raises with the folders of the zip (up to 60), to choose from.
- `canvas`: leave it out, and `harness smoke` reports the array's shape `[n, height, width]` as the snippet
  measured it. To spare later jobs the read of every header, put that height and width in the binding as
  `canvas`, with a reason. A canvas that is too small cannot give a wrong plane, only an error that names the
  first image that does not fit; a canvas larger than measured only adds fill.

## Known limits

- The fill, above. A set whose images share one shape belongs to a reader that adds nothing (`image-tiles-glob`
  for one file per plane).
- With a given `canvas`, the size, bit depth and colour type of every image but the first are checked at `read`,
  image by image, not at open.
- Each image is decoded whole and each plane is a full canvas in memory (`height x width` bytes for `uint8`);
  reading a z range stacks that many canvases.
- Read by range, an image costs the 1 MiB blocks it lies in, so a small image costs up to 2 MiB of the job's
  byte cap; measuring the canvas of a glob over the whole zip costs the zip's size.
- A deflated inner zip is fetched whole at open even when one image is wanted, since its directory is at its
  end.
- No labels and no class: this snippet reads images only. A class given by the folder name (the example) has no
  representation in the binding format; the folder of plane z is that of the z-th matched name, sorted.
- No colour: an RGB or palette PNG raises. Colour PNG sets of one shape have `jpeg-png-zip-rgb-glob`.
- 16-bit images, interlaced images, the refused kinds of PNG, nested zips, a server without Range, images scattered through a zip and
  local headers with long extra fields were exercised on synthetic zips over a local range server only; the
  example is 8-bit grey images, 62,943 stored and 131 deflated, in a zip at a plain URL.

## Example

`examples/b2share-xvnrp-7ga56-syke-ifcb-2022.yaml`: B2SHARE record xvnrp-7ga56 (SYKE-plankton_IFCB_2022),
`phytoplankton_labeled.zip` (508.9 MB): 63,074 grey `uint8` PNG crops of single phytoplankton cells, chains and
filaments from an Imaging FlowCytobot in 50 class folders, each cut to its object, 18x56 to 522x1359 pixels
(median 58x136; 85 are at least 256 pixels both high and wide). Bound as one raw, `(63074, 522, 1359)`: the
largest height is that of `Nodularia_spumigena/Nodularia_spumigena_153.png` (522x584), the largest width that
of `Aphanizomenon_flosaquae/Aphanizomenon_flosaquae_2.png` (114x1359). 98.0% of the array is fill.

Tested from b2share.eudat.eu by range requests: without `canvas` the snippet measured `[522, 1359]` (smoke:
508,905,214 bytes, 16 s); with it, smoke cost 10.8 MB and 4 s, `harness describe --binding` read the middle
plane z=31537 (`Dolichospermum-Anabaenopsis/Dolichospermum_Anabaenopsis_7000.png`, 66x152, the file the readers
of one shape fail on), and `harness crop --n 4` made 4 crops (18 boxes rejected for content, 1 for overlap).
All 63,074 planes were then read through the snippet from a local copy of the zip and compared with a separate
decoding of every member: each plane holds its file's pixels at the stated place and 0 elsewhere. The example
binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds
it); a binding written by the worker names a commit that contains the snippet.
