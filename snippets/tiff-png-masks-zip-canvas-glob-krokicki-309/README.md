# tiff-png-masks-zip-canvas-glob-krokicki-309

Reads a set of single-page TIFF images that **differ in height and width**, members of one or more zips, as one
array: one image per z plane, RGB samples as the c axis. With `images` it reads the PNG mask of each of those
images on the same planes, so a raw and its label pair plane for plane by file name. It was written for stitched
RGB darkfield images of seedlings (1079x1917 to 3216x11112 pixels in the example), each with a binary
mask of its own size, spread over six zips whose members are deflated.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). A file's pixels sit unchanged in the centre of its plane; the rest of the plane
is `params.fill` (0 unless given). Nothing is cropped or resampled.

It **reads the first image file directory (IFD) of every image at open**, without staging the images: the first
bytes of a deflated member are read from the zip by range and inflated. The sizes are therefore known before any
pixel is read:

- without `canvas`, or with one that an image does not fit, open fails and states the sizes of the whole array
  and the smallest canvas that holds it, so no other tool is needed to choose one;
- an image that does not fit, has several pages or is another kind of image is an error at open, not in the
  middle of a crop or stage job;
- a set can be bound as size classes (`skip_larger`, `skip_fitting`), which keeps the planes close to their
  images.

## What it reads

- **URLs.** Each url is `<zip url>::<member name or glob>` (`fnmatch` syntax; `*` also crosses `/`) and names
  files inside one zip. Several urls, over one zip or several, are concatenated in binding order, the files of
  each sorted by member name as strings. A file named twice raises. A url without a member part raises and lists
  the zip's folders, each with its number of files and its first file. The urls name the files that are read
  (images in the raw form, masks in the label form), so `harness fetch` stages exactly those members and a
  staged volume's provenance names them.
- **Images.** Single-page TIFFs, stored or deflated in the zip: 8 or 16 bit unsigned, grey (min-is-black, one
  sample) or RGB (three samples, interleaved or as three planes), either byte order, uncompressed or compressed
  in any way tifffile decodes. All images of one array must have one dtype and one number of samples; open
  fails otherwise and says how many are which, naming one of each. A file with several pages (a stack), a
  palette, alpha, min-is-white or float image, and a file that is not a TIFF (a macOS `__MACOSX/.../._x.tif`
  sidecar) raise, naming the file and what it is.
- **Raw form** (no `images`). Plane k is the k-th chosen image. Axes `zcyx` with R, G, B as c for RGB images,
  `zyx` for grey ones. The stored values are returned.
- **Label form** (`images: [mask text, image text]`, e.g. `['--msk.png', '--img.tif']`). The urls are the raw's
  with the image text replaced by the mask text, so they name the masks:
  `<zip url>::Figure*--msk.png` for the raw's `<zip url>::Figure*--img.tif`. The snippet puts the image text
  back to find the images, measures those, and chooses and places the planes by them exactly as the raw form
  does (give `canvas`, `skip_larger`, `skip_fitting` and `count` as the raw has them). Plane k is then read from
  the mask of the k-th image: the member whose name is the image's with the image text replaced by the mask
  text. Open fails, naming the file, when an image has no mask or a mask that the url matches has no image; a
  mask whose height and width are not its image's raises when it is read. Masks are 8 or 16 bit grey PNGs (an
  RGBA or palette picture of the labels raises). **The stored values are returned unchanged** (0 and 255 in the
  example): the snippet does not threshold, and the binding's `segmentation_type` says what they mean. Axes
  `zyx`.
- **Both:** `z` is there for one image too; it is a stack of independent images in name order, not depth.
  dtype `uint8` or `uint16`, as stored. `access` is `plane`.
- **Voxel size.** `{y, x}` in nm where ImageJ calibrated every image of the array, and all alike: the TIFF's
  description names a unit of length (`unit=micron`, `um`, `nm`, `mm`, `cm`) and its resolution tags give pixels
  per unit. `None` where an image states none (resolution tags without ImageJ's unit describe a print size and
  are not read) or where the images of the array differ; the label form reports its images' value. There is no
  `z` entry: z is the images' order.

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them); `harness list <zip url>`
shows the member names.

- The urls' **patterns**: the images of one array, anchored at their top folder and ending in what only the
  images end in (`Figure*--img.tif`). A bare `*--img.tif` also matches macOS sidecars
  (`__MACOSX/a/._b--img.tif`), which are not TIFFs and make open fail with that explanation. A pattern that
  matches nothing raises and lists the zip's folders with a file name of each, which also shows how images and
  masks are named.
- `canvas`: bind without it once. The error states the sizes, e.g. `the 42 images are 1079 to 3504 pixels high
  and 1432 to 11112 wide (height x width; 5 fit 2048x2048, 21 fit 4096x4096, 21 fit 8192x8192, 42 fit
  16384x16384); the tallest is .../First repetition/qua2-1_esmd1-1--Stained--rep_1--img.tif (3527x9996), the
  widest .../Third repetition/Col-0--Stained--rep_3--img.tif (3216x11112); the smallest canvas that holds them
  all is canvas: [3527, 11112]; each image is uint8 RGB (the c axis)` (the example). A canvas smaller than the largest image gives the same statement and
  names one image that does not fit.
  - Where that canvas holds every image without most of every plane being fill, give it.
  - Where the sizes spread widely, it makes most planes mostly fill, and the harness's content filter drops a
    crop of which one value is more than 95%. Bind size classes instead: one array with `canvas: [4096, 4096],
    skip_larger: true`, the next with a larger canvas and `skip_fitting: [4096, 4096]`, and so on, each class
    leaving out what the class before it holds. For the last class leave out `canvas` once more: with
    `skip_fitting` the error states the sizes of the images that are left.
- `skip_larger`, `skip_fitting`: as above. Say in the binding which array holds the images one leaves out, or
  how many none holds. Give the label the same values as its raw.
- `fill`: 0 unless the images have a uniform background of another value, which the plane then continues (0 for
  darkfield and fluorescence, 255 for a white brightfield background). Leave it 0 for a label.
- `images`: the piece of a mask's member name that differs from its image's, and the image's piece
  (`['--msk.png', '--img.tif']`); take the longest ending that tells the masks from every other file (the
  example also has `--img.png`, an RGBA picture that is not the mask). The label's urls are the raw's with the
  second replaced by the first.
- `count`: the number of planes, from a first open (smoke's `shapes`), so a changed zip fails at open instead of
  shifting z.

Byte-identical copies of an image under two folders (the zip's directory gives each member's CRC) are separate
planes unless the patterns leave one out; the snippet does not look for them.

## What the fill means

- The fill is not data. An image may hold the fill value too, so it cannot be told from data by its value; an
  image's extent on its plane follows from its height and width only (rows `(H - h) // 2` to `+ h`, columns
  `(W - w) // 2` to `+ w`).
- The harness draws crops anywhere on the canvas. A crop that lies entirely on fill is constant and the content
  filter drops it; it costs no read.
- The planes are independent images. z is the order of the member names, and position on the canvas says nothing
  about where an image lay on the microscope stage.

## Known limits

- **Open costs one 1 MiB request per image, in every job.** A TIFF's size is in the file only. For a deflated
  member the snippet reads the start of its data from the zip by range (`io.open` of the zip) and inflates the
  first 4096 bytes; `io` serves ranges in 1 MiB blocks, so an image costs the block its member starts in (two
  where it starts at a block's end), and images that start less than 1 MiB apart share one request. The blocks
  live for one job, and the arrays of one job (size classes, a raw and its label) measure each image once. The
  example's 42 images cost 44 MB in 43 requests per job, where staging them costs 617 MB. Against a host that
  limits requests that takes long: Zenodo answered most requests of the test runs with 429 and a wait, and
  measuring the 42 images took 872 seconds. The 326 images of the example's whole record would cost about 340
  MB and over an hour per job at that rate, which is why the example binds one zip of six. A stored member is read with `io.open` of the member (its block, and a 30 byte request for its
  local header). A TIFF whose first IFD does not lie in its first 4096 bytes, a BigTIFF and a file with several
  IFDs are staged whole at open and read by tifffile.
- **Reading a plane stages its member whole** (`io.fetch`: a deflated member cannot be read by range). An
  uncompressed TIFF is then memory-mapped, so only the rows asked for are read from disk; a compressed one is
  decoded whole. The last file is kept, so the patches and c planes of one image cost one opening. A region that
  lies on the fill reads nothing.
- In a job without network (a stage from the raw cache), the images' first bytes come from the members
  `harness fetch` staged: the label form therefore needs the raw's urls fetched as well as its own, which a
  binding that holds both does.
- The label form chooses its planes from the images, not from the masks; a mask of another size than its image
  is noticed when it is read, not at open. Only the first mask is opened at open (for the dtype).
- The size classes are rectangles given by the binding, each leaving out one smaller rectangle; images no class
  holds are in no array.
- Grey and RGB only; no `samples: grey` reading of RGB files whose samples are copies, no TIFF masks, no stacks.
- The example is big-endian ImageJ TIFFs (uncompressed, RGB, one strip) and 8-bit grey PNG masks, all deflated
  in plain zip URLs. Stored members, grey and 16 bit images, compressed and planar TIFFs, TIFFs staged whole at
  open, jobs without network and the error paths were exercised on synthetic data only.

## Example

`examples/zenodo-15303477-ruthenium-red-hypocotyls-darkfield.yaml`: Zenodo 15303477, darkfield images of
four-day-old dark-grown Arabidopsis hypocotyls, stained with ruthenium red or not, each with a binary mask of
the hypocotyls (RootPainter segmentation converted by the authors' MaskConvert). Six zips (5.7 GB) hold 326
`<name>--img.tif` / `<name>--msk.png` pairs; every member is deflated.

Bound: the 42 pairs of `Figure 2 and Figure S3.zip` (0.63 GB) under `Figure 2/{First,Second,Third}
repetition/`, as two size classes. The snippet's header scan gives 42 uint8 RGB images, all calibrated by ImageJ
at 6290.02 nm per pixel, in two groups: 21 non-stained images 1079x1917 to 3504x1572 (no wider than 2344) on a
canvas of 3504x2344, and 21 stained ones 1784x9752 to 3527x9996 (the widest 3216x11112) on a canvas of
3527x11112. The other five zips bind the same way with one more url each (`<zip url>::Figure*--img.tif`); they
are left out for the cost of opening them (*Known limits*). 12 images of `Figure 3 and 4 S6 S8.zip` are stored
twice (same size and CRC under `Figure 4 and S8/RR quant_combined/` and `Figure 3 and S6/EBR/RR
quant_combined/`); a binding of that zip should name one copy.

Checked against a separate decoding (tifffile and imagecodecs on the members as `io.fetch` staged them): the
whole raw and label planes of `Second repetition/mur1-2_esmd1-1--NonStained--rep_2` (1079x1917, values 3..255,
mask 0/255 with 3.2% set) and of `First repetition/Col-0--Stained--rep_1` (3456x10176, values 0..255, mask
0/255 with 5.6% set), bound as two planes of one 3456x10176 canvas, are the files' pixels at the stated place
and 0 elsewhere, and a 256x256 patch read on its own equals the same part of the plane. The R, G and B samples
differ (true RGB). `harness smoke` of the example binding: raw shapes (21, 3, 3504, 2344) and (21, 3, 3527,
11112), label shapes (21, 3504, 2344) and (21, 3527, 11112), no warnings. The example binding's
`snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds it); a
binding written by the worker names a commit that contains the snippet.
