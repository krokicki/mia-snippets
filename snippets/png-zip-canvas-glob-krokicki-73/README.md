# png-zip-canvas-glob-krokicki-73

Reads a set of PNG images that **differ in height and width**, members of a zip, as one array: one image per z
plane. With `masks` it reads the mask file of each of those images on the same planes, so a raw and its label
pair plane for plane. It was written for object vignettes cut to the size of each object (6x12 to 13615x6020
pixels in the example), each with a mask file of its own size.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). A file's pixels sit unchanged in the centre of its plane; the rest of the plane
is `params.fill` (0 unless given). Nothing is cropped or resampled.

It differs from `jpeg-zip-canvas-glob` and `png-zip-canvas-instance-masks-krokicki-56` in that it **reads the
PNG header of every image at open**. The sizes are therefore known before any pixel is read: the array can be
limited to the images of a size class (`skip_larger`, `skip_fitting`), a file that does not fit is an error at
open and not in the middle of a job, and the error for a missing or too small canvas states the sizes, so no
other tool is needed to choose one.

## What it reads

- **URLs.** Each URL names one zip: a plain `<zip url>`, or `<outer zip url>::<inner zip member>` for a zip
  nested in another (an outer member glob is expanded with `io.expand`). Several URLs are concatenated in binding
  order; a zip named twice raises. The image pattern is a param and not a `::<glob>` part of the URL so that the
  URL is the zip: the harness's `fetch` and `stage` fetch every binding URL, and one zip is one download where a
  member glob is one request per image. A URL with two `::` raises with that explanation.
- **Images** (`glob`). 8 or 16 bit grey (colour type 0) or RGB (colour type 2) PNGs, stored or deflated in the
  zip, sorted by member name as strings. All images of one array have the first one's bit depth and colour type;
  one that differs, a palette or alpha PNG, or a file that is not a PNG raises at open and says what the file
  is.
- **Raw form** (no `masks`). Plane k is the k-th chosen image. Axes `zyx` for grey PNGs; `zcyx` with R, G, B as c
  for RGB ones, or `zyx` with `samples: grey` when the three samples are identical copies (checked on every file
  that is read; a pixel whose samples differ raises).
- **Label form** (`masks: [old, new]`). Same urls, `glob`, `canvas`, `skip_larger`, `skip_fitting` and `count`
  as the raw it labels. The planes are chosen from the *images'* headers exactly as in the raw form, so plane k
  of both is the k-th image; plane k is then read from that image's mask, the member whose name is the image's
  with `old` replaced by `new`. A mask is placed where its image is, so it must have its image's height and
  width (checked when it is read). **The stored values are returned unchanged**: the snippet does not threshold.
  The binding's `segmentation_type` says what they mean (*Label values* below).
- **Both:** `z` is there for one image too; it is a stack of independent images in name order, not depth.
  dtype `uint8` or `uint16`, as stored. `access` is `plane`. Voxel size `None`: nothing in a PNG is read as a
  pixel size.

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them); `harness list <zip url>`
shows the member names.

- `glob`: the images of one array, anchored at their folder and the start of the file name
  (`data/train/images/img_*.png`), which keeps out copies in subfolders such as `.ipynb_checkpoints/` (`*`
  crosses `/`). Without it, or when it matches nothing, the error lists the zip's folders with the number of
  files in each.
- `canvas`: bind without it and the error states the sizes, e.g. `the 14199 images are 6 to 13583 pixels high and
  12 to 6020 wide (height x width; 1546 fit 64x64, 6333 fit 128x128, 11002 fit 256x256, 13160 fit 512x512, ...)`
  (the example's train split). A canvas smaller
  than the largest image gives the same statement and names one image that does not fit.
  - Where one canvas holds every image without most of every plane being fill, give that.
  - Where a few images are far larger than the rest, a canvas that holds them makes every other plane almost
    entirely fill (crops drawn on it are then mostly empty and fail the harness's content filter). Bind size
    classes instead: one array with `canvas: [256, 256], skip_larger: true`, the next with `canvas: [1024, 1024],
    skip_larger: true, skip_fitting: [256, 256]`, and so on. An array whose canvas is no larger than the crop
    size is cropped whole, one image per crop. Say in the binding how many images no array holds.
- `skip_larger`, `skip_fitting`: as above. Give the label the same values as its raw.
- `fill`: 0 unless the images have a uniform background of another value, which the plane then continues (255
  for white-background vignettes: bind without it and look at the raw's `max` and `p99` in `harness describe
  --binding`). Leave it 0 for a label.
- `samples: grey`: for RGB PNGs that are grey images. The array without it is `zcyx`; `harness describe
  --binding` gives each channel's values, and with `samples: grey` every file read is checked.
- `masks`: the piece of an image's member name that differs from its mask's, and what replaces it
  (`['/images/img_', '/masks/msk_']`). A mask that is not in the zip raises at open, naming the image and the
  member looked for.
- `count`: the number of planes, from a first open (smoke's `shapes`), so a changed zip fails at open instead of
  shifting z.

## Label values

The snippet returns what the mask files hold. For the example dataset that is 0 for background and, for the
objects, the values 94 to 254 (measured on all 19,239 masks). The publisher calls the files binary masks and
documents no values. What was measured:

- every mask holds 0 and one or more other values; none is all 0;
- the 6,097 `msk_solo_*` masks (vignettes of a single object) hold exactly one nonzero value, and every other
  mask holds two or more (9,379 hold two, 3,763 more, up to 107);
- the values of a mask count down from 254 (254, 253, 252, ... without a gap in 18,780 of the 19,146 masks with
  at most 11 of them);
- pixels of different nonzero values never touch, also not diagonally (2,500 masks checked): the operator's
  separation lines are 0 between them;
- a value is one 8-connected region in 86% of cases (4,137 of 4,800 values in those 2,500 masks) and several
  fragments in the rest.

So **a binary mask is `value != 0`**, which is what the harness writes for `segmentation_type: binary`, and it
keeps the separation between touching objects as background lines. The values look like a number per object
(254 the first), and a binding may instead declare `segmentation_type: instance` with the same snippet and
params; that reading is not documented by the publisher, and an object would then be several fragments under one
id in about one case in seven.

## What the fill means

- The fill is not data. An image may hold the fill value too, so it cannot be told from data by its value; an
  image's extent on its plane follows from its height and width only (rows `(H - h) // 2` to `+ h`, columns
  `(W - w) // 2` to `+ w`).
- With a fill equal to the images' background the plane looks like a larger vignette of the same object. A crop
  that lies entirely on fill is constant and the harness's content filter drops it, as it drops one where a
  small object covers too little.
- The planes are independent images. z is the order of the member names, and position on the canvas says nothing
  about where an object lay in the scan it was cut from.

## Known limits

- **Open costs the image part of the zip.** A PNG's size is in the file only, so `open_array` reads the first
  bytes of every image the glob matches. `io` reads in 1 MiB blocks, so for small images that are stored one
  after another this is nearly every block of their part of the zip (about 360 MB of the example's 470 MB, once per
  job: blocks are cached, and the arrays of one job share them). Headers closer together than 1 MiB are read in
  one request of up to 64 MiB; a member longer than 1 MiB is not read through.
- The label form chooses its planes from the images, not from the masks; a mask of another size than its image
  is noticed when it is read, not at open. Only the first mask's header is read at open (for the dtype).
- Each file is inflated and decoded whole when a region meets it; the last one decoded is kept, so the patches
  and c planes of one image cost one decoding. A region that lies on the fill reads nothing.
- Read by range, a file costs the 1 MiB blocks it lies in. A deflated inner zip, or a server ignoring Range, is
  fetched whole at open.
- The size classes are squares or rectangles given by the binding; images no class holds are not in any array.
- Grey and RGB PNGs of 8 or 16 bit only; a PNG with a transparent colour (tRNS) decodes with an alpha sample and
  raises at read. 16 bit files, the RGB c axis, nested zips, deflated header scans and the error paths were
  exercised on synthetic data only; the example is 8-bit RGB-stored grey images and 8-bit grey masks in a plain
  zip URL, about a fifth of whose members are deflated.

## Example

`examples/seanoe-99663-zooscan-segmentation-masks.yaml`: SEANOE 99663, `109693.zip` (470 MB, 38,502 members),
ZooScan vignettes of zooplankton and the masks of the objects in them after an operator separated touching
objects. 19,239 image/mask pairs in three split folders (train 14,199, valid 2,515, test 2,525).

Measured on all files (the record describes one sampled pair):

- **Images**: 8-bit RGB PNGs whose three samples are identical in every pixel of every file; values 11..255, the
  background 255 (the most frequent border value of every image; every image's maximum). 6x12 to 13615x6020
  pixels, median 122x120: 14,806 fit 256x256, 18,952 fit 1024x1024, 287 are larger.
- **Masks**: 8-bit grey PNGs, each exactly its image's size; values as under *Label values*.
- **Names**: `<split>/images/img_<id>.png` with `<split>/masks/msk_<id>.png`, and `img_solo_<id>.png` with
  `msk_solo_<id>.png`; every image has its mask. 24 copies under `.ipynb_checkpoints/` are not matched by the
  globs.

Bound as six raws and six labels: per split, the vignettes that fit 256x256 on a 256x256 canvas (11,002 / 1,883
/ 1,921 planes, each cropped whole) and those that fit 1024x1024 but not 256x256 on a 1024x1024 canvas (2,982 /
597 / 567). Raw: `samples: grey`, `fill: 255`. The 287 vignettes larger than 1024x1024 (1.5%) are in no array.
79% of the 256 arrays and 86% of the 1024 arrays is fill.

All 18,952 raw planes and 18,952 label planes were read through the snippet from `www.seanoe.org` (398 MB) and
compared with a separate decoding of the downloaded zip, the planes chosen there independently: every raw plane
is its image's sample 0 at the stated place and 255 elsewhere, every label plane its mask's stored values there
and 0 elsewhere. Train plane 0 is `img_00000.png` (75x50), plane 1331 `img_02788.png` / `msk_02788.png` (61x60)
and plane 6879 `img_solo_00515.png` / `msk_solo_00515.png` (30x42). `harness crop --n 4` made 4 of 4 crops (7
draws rejected for content, 1 for overlap), all from the train 1024 array: the harness draws a volume in
proportion to its crop positions, and a 256x256 plane has one. Of the whole-plane crops of the 256 arrays, 54%
would pass the content filter (7,993 of 14,806; the others are small objects on more than 95% white). The
example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
