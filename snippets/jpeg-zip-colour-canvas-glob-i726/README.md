# jpeg-zip-colour-canvas-glob-i726

Reads a set of colour 8 bit JPEG images that **differ in height and width**, members of a zip, as one array: one
image per z plane, red, green and blue along c (`zcyx`, `uint8`). It was written for laboratory micrographs cut to
the size of each organism (53x56 to 3611x4011 pixels in the example, 3,248 different sizes among 3,577 files).

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). An image's pixels sit unchanged in the centre of its plane; the rest of the plane
is `params.fill` (0 unless given) in all three channels. Nothing is cropped or resampled.

It is `jpeg-zip-grey-canvas-glob-krokicki-91` with the colour kept, and two things added:

- `skip_fitting` takes **one size or a list of sizes**, so a set can be divided into size classes by height and
  by width, not only into a chain of ever larger canvases. Long, narrow images then get long, narrow planes.
- `staged` takes the zip whole in one download.

Like that snippet it **reads the JPEG frame header of every image at open** (the few bytes that state height,
width and the number of components; nothing is decoded), so the sizes are known before any pixel is read: the
canvas need not be guessed, an image that does not fit is an error at open and not in the middle of a crop job,
and the error says what the classes are.

## What it reads

- **URLs.** Each URL names one zip: a plain `<zip url>`, or `<outer zip url>::<inner zip member>` for a zip
  nested in another (an outer member glob is expanded with `io.expand`). Several URLs are concatenated in binding
  order; a zip named twice raises. The image pattern is a param and not a `::<glob>` part of the URL, so that the
  URL is the zip: one zip is one download, where a member glob is one request per image. A URL with two `::`
  raises with that explanation.
- **Images** (`glob`). Members whose name matches, stored or deflated in the zip, sorted by member name as
  strings. Each must be an 8 bit JPEG with three components (colour, decoded to RGB) or one (grey, given as
  R = G = B, so that a grey file among colour ones does not break the set). A file that is not a JPEG, a 12 bit
  JPEG or one with four components makes open fail, naming the file and what it is.
- **Array.** Axes `zcyx`, c of size 3 (R, G, B); `z` is there for one image too. It is a stack of independent
  images in name order, not depth. dtype `uint8`. `access` is `plane`. Voxel size `None`: a JPEG's JFIF density is
  a print size.

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them).

- `glob`: the images of one array, anchored at their folder (`fuyou_cls_1/*/*.jpg`; `*` also crosses `/`).
  Without it, or when it matches nothing, the error lists the zip's folders, each with its number of files per
  extension and a first file: `fuyou_cls_1/Biddulphia/ (391 .jpg, 21 .png, 1 .db; e.g.
  fuyou_cls_1/Biddulphia/10001_1.jpg)`. Where a zip has more than 20 folders, their names are written `*` from the
  deepest level up (`set/*/ (80 .jpg, 40 .png in 40 folders; ...)`).
- `canvas`: bind without it once. The error states the sizes, for the example: `the 3577 images are 53 to 3611
  pixels high and 56 to 4011 wide (height x width; 1 fit 128x128, 144 fit 256x256, 1488 fit 512x512, 3244 fit
  1024x1024, 3547 fit 2048x2048, 3577 fit 4096x4096); the tallest is .../1117_1.jpg (3611x4011), the widest ...
  Counted by the smallest [height, width] of 64, 128, 256, ... that holds each, the size classes are: [64, 512] 5,
  ..., [512, 512] 883, [512, 1024] 295, ..., [4096, 4096] 9. The smallest canvas that holds them all is canvas:
  [3611, 4011], of which 98% would be fill`.
  - Where that canvas has a small share of fill, give it.
  - Where it is mostly fill, **do not bind it**: nearly every crop drawn on it is empty and fails the harness's
    content filter (the example's set on one canvas made 1 crop of 16). Bind size classes instead, one array
    each, from the classes the error counts.
- **Size classes** (`canvas` + `skip_fitting` + `skip_larger`). Choose steps for the height and for the width,
  e.g. 256, 512, 1024, 2048 and the largest image's side. The class of canvas `[H, W]` is

  ```yaml
  params: {glob: ..., canvas: [H, W], skip_fitting: [[H/2, W], [H, W/2]], skip_larger: true, count: ...}
  ```

  with `H/2` and `W/2` the next smaller step: it holds the images higher than `H/2` and wider than `W/2` that fit
  `[H, W]`, so each image fills more than a quarter of its plane and every image is in exactly one class. At the
  smallest step of a side there is no smaller one, and `skip_fitting` has one size (`canvas: [256, 512],
  skip_fitting: [[256, 256]]`); the smallest class has none. The class whose canvas is the largest image takes no
  `skip_larger`, so an image that were larger still fails the open. Add the error's counts under the steps you
  merge (with steps from 256, `[256, 512]` is the error's `[64, 512]` + `[128, 512]` + `[256, 512]`), or take each
  class's `count` from smoke's `shapes`; a class that holds no image raises `no image is left` and is not bound.
  A chain of classes as `krokicki-91` binds them (`skip_fitting: [256, 256]`, one size) reads the same here.
- `skip_larger`, `skip_fitting`: as above. Say in the binding which arrays hold the images one leaves out.
- `fill`: 0 unless the images have one uniform background value, which the plane then continues.
- `count`: the number of planes, from a first open (smoke's `shapes`), so a changed zip fails at open instead of
  shifting z. A wrong count's error states the right one and the array's share of fill.
- `staged: true`: where the binding's arrays need most of the zip anyway (see Known limits) and it fits the byte
  cap. Put such an array first: the arrays after it, of other snippets too, then read the local file.

## What the fill means

- The fill is not data. An image may hold the fill value too, so it cannot be told from data by its value; an
  image's extent on its plane follows from its height and width only (rows `(H - h) // 2` to `+ h`, columns
  `(W - w) // 2` to `+ w`).
- The harness draws crops anywhere on the canvas, of one channel of one plane. A crop shows an image, or a part
  of it, with the fill around it, and its intensity stretch includes the fill. A crop that lies entirely on fill
  is constant and the harness's content filter drops it, as it drops one whose image covers less than 5% of it.
- `harness crop` draws an array in proportion to its crop positions, and a plane no larger than the crop has one.
  With size classes, most crops therefore come from the arrays with the largest canvases, however few images
  they hold (see the example).
- The planes are independent images. z is the order of the member names, and position on the canvas says nothing
  about where an object lay in the picture it was cut from.

## Known limits

- **Open costs the image part of the zip, or the zip.** A JPEG's size is in the file only, so `open_array` reads
  the start of every image the glob matches (4096 bytes; the whole file where the frame header lies later, behind
  an EXIF block or a colour profile). Read by range, members closer together than 1 MiB are read in one request
  of up to 64 MiB, and `io` keeps what was read in 1 MiB blocks for the job: the example's 3,577 headers cost
  88,161,520 bytes at the first array's open (5 s) and nothing after it, the images' own bytes included. With
  `staged: true` the zip is one download of its whole size (385,957,104 bytes for the example), once per job,
  and nothing when it is in the raw cache; a zip in the raw cache is read in place either way.
- Each array of a binding reads the headers again (from the job's cache): 0.3 s per array for the example.
- Each file is inflated and decoded whole when a region meets it; the last one decoded is kept, so the three
  channels and the patches of one image cost one decoding. A region that lies on the fill reads nothing.
- A deflated inner zip, or a server ignoring Range, is fetched whole at open.
- 8 bit only, no labels. A class given by a folder name has no representation in the binding format; one array
  per folder (by `glob`) keeps classes apart, at one binding entry per folder and size class.
- The size classes are rectangles given by the binding; images no class holds are in no array, and nothing but
  `count` (and the sum of the counts against the number of files) says so.
- JPEG is lossy: values carry compression noise, and the colour of a three-component file is what libjpeg's
  conversion from YCbCr gives.
- Baseline three-component JPEGs, deflated members of a plain zip URL, read staged and by range, are the
  example's. Grey files among colour ones, stored members, nested zips, a server without Range, `fill`, a frame
  header behind long segments and the error paths for other files were exercised on synthetic data only;
  progressive JPEGs were not exercised (their frame header has the same layout, and `imagecodecs.jpeg_decode`
  reads them).

## Example

`examples/figshare-29447705-hybrid-phytoplankton-98-classes.yaml`: Figshare 29447705, `fuyou_cls_1.zip`
(385,957,104 bytes, 27,699 members), laboratory bright-field micrographs of phytoplankton as colour JPEGs beside
IFCB and box crops as PNGs.

Measured on all files: `fuyou_cls_1/*/*.jpg` is 3,577 baseline JPEGs with three components (YCbCr 4:2:0), all
deflated in the zip, 53x56 to 3611x4011 pixels (median 474x470), 0.06 to 18 times as high as wide, 3,248
different sizes.

The 3,577 JPEGs are bound as 22 raws, the classes of the steps 256, 512, 1024, 2048 and the largest image (3611
high, 4011 wide) that hold an image, every image in exactly one (planes per class; rows are canvas height,
columns canvas width):

| height \ width | 256 | 512 | 1024 | 2048 | 4011 |
|---|---|---|---|---|---|
| 256 | 144 | 193 | 139 | 40 | 0 |
| 512 | 268 | 883 | 295 | 54 | 4 |
| 1024 | 208 | 376 | 738 | 186 | 1 |
| 2048 | 0 | 4 | 7 | 12 | 5 |
| 3611 | 0 | 1 | 4 | 6 | 9 |

The arrays are 30% to 69% fill, 48% over all. On one canvas (3611x4011) the array would be 98% fill; as five
square classes, the 303 images of the 2048x2048 class would be on planes 79% fill. The 24,118 PNGs are raws 22 to
31, read by `png-zip-canvas-glob-krokicki-73` as the issue's draft bound them.

Tested on the real zip, from `ndownloader.figshare.com`:

- All 3,577 planes were read through the snippet and the harness's `IO` (one channel of the whole plane, as the
  crop job asks; every seventh plane also all channels and a 256x256 region) and compared with a separate
  decoding of the downloaded zip, the classes chosen there from separately measured sizes: every plane holds its
  file's pixels at the stated place and 0 elsewhere, and every member is in exactly one array.
- By range from an empty cache, on one canvas of 3611x4011 that holds all 3,577: plane 0,
  `fuyou_cls_1/Biddulphia/10001_1.jpg` (444x404, rows 1583 to 2026 and columns 1803 to 2206), then plane 2808,
  `fuyou_cls_1/ceratium trichoceros/1117_1.jpg` (3611x4011, the largest, the whole plane), then plane 0 again:
  all equal to the separate decoding.
- `harness smoke` from an empty cache: ok, 32 shapes, 0 warnings, 385,957,104 bytes fetched (the zip, once), 17 s.
- `harness crop --n 16` with three seeds made 16 of 16 crops each (0 or 1 draw rejected for content, 2 to 6 for
  overlap), and `--n 4` with three seeds 4 of 4; `harness verify` passed every crop (run with a licence added to
  the record: the issue's record block has none, and verify asks for one). 44 of the 48 crops came from JPEG
  arrays: the classes [1024, 1024], [1024, 2048] and [3611, 4011] have 36%, 21% and 9% of the binding's crop
  positions and the PNG arrays 5%. A human should decide whether that weighting is wanted.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
