# jpeg-zip-grey-canvas-glob-krokicki-91

Reads a set of grey 8 bit JPEG images that **differ in height and width**, members of a zip, as one array: one
image per z plane (`zyx`, `uint8`). It was written for object crops cut to the size of each object (35x14 to
1352x833 pixels in the example).

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). An image's pixels sit unchanged in the centre of its plane; the rest of the
plane is `params.fill` (0 unless given). Nothing is cropped or resampled.

It differs from `jpeg-zip-canvas-glob` in that it **reads the JPEG frame header of every image at open** (the
few bytes that state height, width and the number of components; nothing is decoded). The sizes are therefore
known before any pixel is read:

- the canvas need not be measured with another tool, or guessed: without `canvas`, or with one that an image
  does not fit, open fails and states the sizes of the whole array and the smallest canvas that holds it;
- an image that does not fit is an error at open, not in the middle of a crop or stage job;
- a set can be bound as size classes (`skip_larger`, `skip_fitting`), which keeps the planes close to their
  images.

## What it reads

- **URLs.** Each URL names one zip: a plain `<zip url>`, or `<outer zip url>::<inner zip member>` for a zip
  nested in another (an outer member glob is expanded with `io.expand`). Several URLs are concatenated in binding
  order; a zip named twice raises. The image pattern is a param and not a `::<glob>` part of the URL so that the
  URL is the zip: the harness's `fetch` and `stage` fetch every binding URL, and one zip is one download where a
  member glob is one request per image. A URL with two `::` raises with that explanation.
- **Images** (`glob`). Members whose name matches, stored or deflated in the zip, sorted by member name as
  strings. Each must be an 8 bit JPEG with one component (grey). A file that is not a JPEG, a 12 bit JPEG or one
  with four components makes open fail, naming the file and what it is.
- **Three-component JPEGs** (`samples: grey`). A grey image is sometimes saved as a colour JPEG, also among
  one-component files of the same set (138 of the example's 740 debris crops). Open fails on such a file and
  says how many there are, unless `samples: grey` is given: the file is then read as the one plane its R, G and
  B samples are identical copies of. That is checked on every such file when it is read, and a pixel whose
  samples differ raises. The snippet reads no colour: an array of colour JPEGs belongs to `jpeg-zip-canvas-glob`
  or `jpeg-png-zip-canvas-glob-krokicki-65`.
- **Array.** Axes `zyx`; `z` is there for one image too. It is a stack of independent images in name order, not
  depth. dtype `uint8`. `access` is `plane`. Voxel size `None`: a JPEG's JFIF density is a print size.

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them).

- `glob`: the images of one array, anchored at their folder (`data/individual_diatoms/*.jpg`; `*` also crosses
  `/`). Without it, or when it matches nothing, the error lists the zip's folders, each with its number of files
  and its first file; where a zip has more than 30 folders, the deepest are counted into their parents.
- `canvas`: bind without it once. The error states the sizes, e.g. for the example's diatoms: `the 9772 images
  are 35 to 1352 pixels high and 14 to 833 wide (height x width; 465 fit 64x64, 3278 fit 128x128, 7493 fit
  256x256, 9426 fit 512x512, 9736 fit 1024x1024, 9772 fit 2048x2048); the tallest is .../UULN_00033.jpg
  (1352x102), the widest .../AUGR_00004.jpg (149x833); the smallest canvas that holds them all is canvas: [1352,
  833]`. A canvas smaller than the largest image gives the same statement and names one image that does not fit.
  - Where that canvas holds every image without most of every plane being fill, give it.
  - Where a few images are far larger than the rest, it makes every other plane almost entirely fill, and most
    crops drawn on it are empty and fail the harness's content filter. Bind size classes instead: one array with
    `canvas: [256, 256], skip_larger: true`, the next with a larger canvas and `skip_fitting: [256, 256]`, and so
    on, each class leaving out what the class before it holds. A class need not be square (`[512, 256]` for
    tall, narrow objects). For the last class leave out `canvas` once more: with `skip_fitting` the error states
    the sizes of the images that are left, and the smallest canvas that holds them. An array whose canvas is no
    larger than the crop size is cropped whole, one image per crop.
- `skip_larger`, `skip_fitting`: as above. Say in the binding which array holds the images one leaves out.
- `fill`: 0 unless the images have one uniform background value, which the plane then continues (255 for
  vignettes on white; `harness describe --binding` gives a raw's `p50` and `max`).
- `samples: grey`: when the error asks for it, and only then (it raises when no image of the array has three
  components).
- `count`: the number of planes, from a first open (smoke's `shapes`), so a changed zip fails at open instead of
  shifting z.

## What the fill means

- The fill is not data. An image may hold the fill value too, so it cannot be told from data by its value; an
  image's extent on its plane follows from its height and width only (rows `(H - h) // 2` to `+ h`, columns
  `(W - w) // 2` to `+ w`).
- The harness draws crops anywhere on the canvas. A crop shows an image, or a part of it, with the fill around
  it, and its intensity stretch includes the fill. A crop that lies entirely on fill is constant and the
  harness's content filter drops it, as it drops one whose image covers less than 5% of it.
- `harness crop` draws an array in proportion to its crop positions, and a plane no larger than the crop has
  one. With size classes, nearly all of its crops therefore come from the arrays with the largest canvases,
  however few images they hold (see the example).
- The planes are independent images. z is the order of the member names, and position on the canvas says nothing
  about where an object lay in the picture it was cut from.

## Known limits

- **Open costs the image part of the zip.** A JPEG's size is in the file only, so `open_array` reads the start
  of every image the glob matches (4096 bytes; the whole file where the frame header lies later, behind an EXIF
  block or a colour profile). `io` reads in 1 MiB blocks, so for small images stored one after another that is
  every block of their part of the zip: all 50 MB of the example, once per job (blocks are cached, and the
  arrays of one job share them). Members closer together than 1 MiB are read in one request of up to 64 MiB,
  not one per member: 1,500 members took 2 requests in a test. For a zip of large JPEGs, where only the canvas
  of a known size is wanted, `jpeg-zip-canvas-glob` opens without reading them.
- Each file is inflated and decoded whole when a region meets it; the last one decoded is kept, so the patches
  of one image cost one decoding. A region that lies on the fill reads nothing. Read by range, a file costs the
  1 MiB blocks it lies in.
- A deflated inner zip, or a server ignoring Range, is fetched whole at open.
- Grey only, 8 bit only, no labels. A class given by a folder name has no representation in the binding format;
  one array per folder (by `glob`) keeps classes apart, at one binding entry per folder and size class.
- The size classes are rectangles given by the binding, each leaving out one smaller rectangle; images no class
  holds are in no array.
- JPEG is lossy: values carry compression noise.
- Baseline JPEGs in a plain zip URL, stored and deflated members, and three-component grey files are the
  example's. `fill`, nested zips, a server without Range, a frame header behind long segments and the error
  paths for other files were exercised on synthetic data only; progressive JPEGs were not exercised (their
  frame header has the same layout, and `imagecodecs.jpeg_decode` reads them).

## Example

`examples/recherche-data-gouv-uadenq-diatom-atlas-images.yaml`: Recherche Data Gouv doi:10.12763/UADENQ,
`data_individual_images.zip` (50,188,610 bytes, 11,033 entries), crops of single freshwater diatoms scraped from
atlas plates, and debris crops used as distractors.

Measured on all files (the record describes three):

- **Diatoms**, `data_aishwarya/individual_diatoms/<taxon>/<atlas>/<taxon>_<n>.jpg`: 9,772 baseline JPEGs with
  one component, 35x14 to 1352x833 pixels (median 166x60: most are tall and narrow; 2,250 are higher than 256,
  74 wider), values 0..255, the background a grey level that differs from crop to crop (about 100 to 215 at the
  borders).
- **Debris**, `data_aishwarya/individual_debris/<n>.jpg`: 740 baseline JPEGs, 19x17 to 764x786; `0.jpg` to
  `601.jpg` have one component and `602.jpg` to `739.jpg` three, with R, G and B equal in every pixel.
- 183 members are deflated (the 138 three-component debris files and 45 diatoms) and the others stored; the
  record calls the zip stored.

Bound as six raws, every image in exactly one:

| raw | glob | canvas | images | planes that are fill |
|---|---|---|---|---|
| 0 | diatoms | 256x256 (`skip_larger`) | 7,493 | 86% |
| 1 | diatoms | 512x256 (`skip_fitting` 256x256, `skip_larger`) | 1,867 | 77% |
| 2 | diatoms | 1352x256 (`skip_fitting` 512x256, `skip_larger`) | 338 | 83% |
| 3 | diatoms | 1082x833 (`skip_fitting` 1352x256) | 74 | 90% |
| 4 | debris | 256x256 (`skip_larger`, `samples: grey`) | 699 | 79% |
| 5 | debris | 764x786 (`skip_fitting` 256x256) | 41 | 80% |

On one canvas per glob (1352x833 and 764x786) the planes would be 99% and 97% fill.

All 10,512 planes were read through the snippet from `entrepot.recherche.data.gouv.fr` (the zip's 50 MB) and
compared with a separate decoding of the downloaded zip, the classes chosen there independently from the decoded
sizes: every plane holds its file's pixels at the stated place and 0 elsewhere, and every member is in exactly
one array. Plane 0 of raw 0 is `AAMB/BRG/AAMB_00041.jpg` (240x58, rows 8 to 247 and columns 99 to 156 of its
plane), read after plane 1257, `CAEX/IDF/CAEX_00036.jpg` (185x73). `harness smoke` passes (0 warnings), and
`harness crop --n 4` made 4 of 4 crops with each of three seeds (3 to 5 draws rejected for content, 0 to 2 for
overlap). All twelve crops came from raws 3 and 5: they have 98% of the binding's crop positions and 115 of its
10,512 images, since the 256x256 planes of raws 0 and 4 have one position each. A human should decide whether
that weighting is wanted, or whether raws 0 and 4 alone (78% of the images, one whole object per crop) are the
better binding. The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't
name the commit that adds it); a binding written by the worker names a commit that contains the snippet.
