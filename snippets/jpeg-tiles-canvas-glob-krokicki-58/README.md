# jpeg-tiles-canvas-glob-krokicki-58

Reads a set of JPEG images that **differ in height and width**, one file each, as one array: one image per z
plane, a colour JPEG's samples as the c axis. The files are loose files in an HTTP directory index, members of a
zip, or plain URLs. The stacking glob readers (`jpeg-bmp-tiles-glob`, `image-tiles-glob-krokicki-9`) require
every file of an array to have the first file's shape; `jpeg-zip-canvas-glob` takes differing sizes but reads
zips only, and `jpeg-tile-class-csv-i290` takes one file per array. This one is `jpeg-zip-canvas-glob` for a
directory of files, as `tiff-tiles-canvas-glob` is for TIFF, and it measures the canvas itself.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). An image's pixels sit unchanged in the centre of its plane; the rest of the
plane is 0. That is the only way a set of differently sized images fits the `Array` contract without one
binding entry per file, and it has a price: see *What the fill means*.

- **URLs.** Each URL is a glob over an HTTP directory index `<dir url>/::<pattern>`, a zip member glob
  `<zip url>::<pattern>`, a plain file or a zip member (`fnmatch` syntax: `*`, `?`, `[...]`). A glob is expanded
  with `io.expand` and sorted by name (as strings: `10494.jpg, 107942.jpg, ..., 22289.jpg, ..., 4661.jpg`). A
  directory glob does not cross folders (`*/*.jpg` matches nothing), so a set spread over folders is several
  URLs, one per folder; they are concatenated in binding order, and a file named twice raises.
- **`canvas: [height, width]`.** The shape of every plane. An image of `h x w` occupies rows `(height - h) // 2`
  to `+ h` and columns `(width - w) // 2` to `+ w`; every other pixel is 0. An image taller or wider than the
  canvas raises, naming the file and its size: nothing is ever cropped. The first image is checked at open, the
  others when `read` reaches them.
- **The canvas is measured by the snippet, in its error.** The sizes are in the JPEG headers only, so a binding's
  author cannot know the canvas without looking at every file. Leave `canvas` out and run `harness smoke`: the
  open reads the frame header (SOFn) of every file of the array, decodes nothing, and raises

  ```
  ValueError: params.canvas is missing: [height, width] of every plane, at least the largest height and the
  largest width among the array's images. Measured from the JPEG frame header of each of the array's 49 files:
  heights 40 to 119 (the tallest is .../amphipods/125053.jpg, 119x81), widths 31 to 138 (the widest is
  .../amphipods/57419.jpg, 99x138), height x width. The smallest canvas that holds them all is canvas: [119, 138]
  ```

  Copy the last words into the binding. A canvas that an image does not fit ends in the same measurement, after
  naming that image, so one failed read gives the canvas of the whole array and not the next file that is too
  large. The measurement is made on the way to an error only: an array that opens costs its listing and its
  first file. `canvas` is declared optional in `snippet.yaml` for that one reason (the loader refuses a binding
  without a required param before the snippet runs, and the snippet could then not answer); no array opens
  without it.
- **Files.** JPEG, grey `(Y, X)` or three-sample `(Y, X, 3)` as `imagecodecs.jpeg_decode` returns it (YCbCr is
  converted to RGB by libjpeg), any height and width up to the canvas. All images of one array have the first
  image's dtype and are all grey or all colour; one that differs raises at `read`. A file that does not start
  with the JPEG marker raises, and so does a four-sample (CMYK) JPEG.
- **Axes.** `zyx` for grey images, `zcyx` (c = R, G, B) for colour; `z` is there for one image too. The z axis
  is a stack of independent images in name order, not depth.
- **Access.** `plane`: one file is one z plane, fetched and decoded whole whatever the region, through `io.open`
  (a deflated zip member or a server without Range raises `NeedsFetch` and is staged with `io.fetch`). The last
  plane built is kept, so the c planes of one image cost one decode. `open_array` expands the urls and decodes
  the first image (dtype, grey or colour); the other files are fetched when `read` asks for them.
- **dtype.** What the decoder returns: `uint8` (`uint16` for a 12-bit JPEG). **Voxel size:** `None`; a JPEG's
  JFIF density is a print size.

## What the fill means

- The 0 around an image is not data. An image may hold real 0 pixels too, so the fill cannot be told from data
  by its value; the image's extent can be recomputed from its height and width only. In the example the images
  are shadowgraph segments on a white background (median 255), so the fill is a black frame that the images do
  not have, and it is easy to tell from them by eye.
- The harness draws crops anywhere on the canvas. A crop therefore shows an image, or a part of it, with black
  around it, and its intensity stretch includes the fill. A canvas smaller than the crop size is cropped whole.
  A crop that holds no image pixel is constant and the harness's content filter drops it.
- Keep the canvas tight: the largest height and the largest width among the array's images, which is what the
  measurement gives. One large image makes every other plane of the array mostly fill. The urls are the only
  way to split a set, so images of very different sizes can be bound as several arrays only where folders or
  file names tell them apart.
- The planes are independent images. z is the order of the file names, not depth, and position on the canvas
  says nothing about where a segment lay in the frame it was cut from.

## Choosing params

- `canvas`: bind the array without it, run `harness smoke`, and copy `canvas: [H, W]` from the end of the error.
  With several arrays (one per class folder) smoke stops at the first array that fails, so measure them in one
  binding each, or add the canvases one array at a time. Nothing else has to be known about the files, and no
  other tool has to read them. Measuring costs one read of each file's first bytes; the harness reads in 1 MiB
  blocks, so a file under 1 MiB is fetched whole (a HEAD and a GET per file).

## Known limits

- The fill, above. A set whose images share one shape belongs to `jpeg-bmp-tiles-glob` or
  `image-tiles-glob-krokicki-9`, which add nothing.
- JPEG is lossy: values carry compression noise.
- The canvas, dtype and grey/colour agreement are checked at `read`, image by image, not at `open` (except for
  the first image). A canvas larger than needed is not noticed at all.
- A missing or too small canvas costs a read of every file of the array before the error comes: about 0.2 s per
  file from `www.ncei.noaa.gov` (11 s for 49 files, some minutes for a folder of 2,000). It is one job, once per
  array; nothing is cached for the next.
- The measurement trusts the frame header. A JPEG whose height is defined after its scan (a DNL segment, height
  0 in the header) is refused there.
- A listing is trusted as the server gives it; a file added to a folder later joins the array, and may be larger
  than the canvas (the read of it then raises).
- Each image is decoded whole and each plane is a full canvas in memory; reading a z range stacks that many
  canvases. Each plane read costs a HEAD and a GET, so reading every plane of a large set is many small
  requests.
- No labels: this snippet reads images only. A class given by the folder name (the example) has no
  representation in the binding format; one array per folder keeps the classes apart.
- Colour images, zip members (stored and deflated), a server without Range and a frame header that lies behind
  large APP segments were exercised on synthetic data only; the example is grey baseline JPEGs in HTTP
  directory indexes. Progressive JPEGs were not exercised.

## Example

`examples/ncei-0127422-planktonset-1-0-isiis-121-classes.yaml`: PlanktonSet 1.0 (NOAA NCEI accession 0127422),
the train half of the 2015 Data Science Bowl: grey `uint8` baseline JPEG segments of plankton imaged in situ
with the ISIIS-2 shadowgraph imager, each cut to its object on a white background, loose files in 121 class
folders `train/<class>/` served as HTTP directory indexes. Bound as 121 raws, one per folder, each `zyx` with
its own canvas: 30,075 files, 9 (`hydromedusae_haliscera_small_sideview`) to 1,979 (`trichodesmium_puff`) per
folder, 21 to 428 pixels high and 31 to 424 wide; canvases from `[52, 58]` (`protist_star`) to `[422, 424]`
(`tunicate_salp_chains`), 47 of them over 256 pixels in height or width.

- Every canvas was measured by the snippet: each folder bound without `canvas`, `harness smoke` run on it, and
  the canvas copied from the error. The 121 folders took 28 minutes, six at a time.
- `train/amphipods/` (49 files, canvas `[119, 138]`) holds the files the issue names: plane 0 is `10494.jpg`
  (46x58) and plane 24 is `22289.jpg` (78x41), which the stacking readers refuse.
- All planes of four folders (`amphipods` 49, `heteropod` 10, `hydromedusae_haliscera_small_sideview` 9,
  `tunicate_salp_chains` 73; 141 files) were read through the snippet and compared with files downloaded apart
  and decoded with `imagecodecs`: every plane holds its file's pixels at the stated place and 0 elsewhere, and
  the largest decoded height and width of each folder are its measured canvas. 31% to 76% of those arrays is
  fill. The other folders were opened (first file) and one middle plane of each was read; their other files
  were measured, not decoded.
- `harness crop --n 4` made 4 of 4 crops, after 12 draws rejected for content (boxes that held little but
  fill) on the canvases larger than 256 pixels.
- `www.ncei.noaa.gov` answered one of some 200 plain downloads with a `502 Proxy Error` page while this was
  tested; the harness asks again after a 5xx, and no read through the snippet failed.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
