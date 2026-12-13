# png-zip-canvas-grey-glob-krokicki-334

Reads a set of PNG files that **differ in height and width**, members of a zip, as one array: one file per z
plane on a canvas the binding gives. With `samples: grey` the files may also **differ in PNG colour type**: each
is one grey plane, whether it was saved as grey or as RGB with three equal samples.

It was written for a folder of binary vessel masks of which 277 are 8 bit grey PNGs and 332 are 8 bit RGB PNGs
with R = G = B, 377 to 1920 pixels high and 635 to 2560 wide, each the size of its image in another zip.
`png-zip-canvas-glob-krokicki-73` places files of differing size but takes the first file's colour type for the
whole array; `png-zip-grey-glob-krokicki-92` reads mixed colour types but has no canvas; and
`jpeg-png-zip-canvas-glob-krokicki-65` returns such masks as three identical channels.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). A file's pixels sit unchanged in the centre of its plane, at row
`(height - h) // 2` and column `(width - w) // 2`; the rest of the plane is `params.fill` (0 unless given).
Nothing is cropped or resampled. The placement is the one of `png-zip-canvas-glob-krokicki-73`.

## What it reads

- **URLs.** Each url names one zip: a plain `<zip url>`, or `<outer zip url>::<inner zip member>` for a zip
  nested in another (an outer member glob is expanded with `io.expand`). Several urls are concatenated in binding
  order; a zip named twice raises. The file pattern is a param and not a `::<glob>` part of the url, so that the
  url is the zip: one zip is one download where a member glob is one request per file. A url with two `::`
  raises with that explanation.
- **Files** (`glob`). 8 or 16 bit PNGs, stored or deflated in the zip, sorted by member name as strings. All
  files of one array have one bit depth.
- **Without `samples`** the files are all grey (`zyx`) or all RGB (`zcyx`, R, G, B as c). A mix raises at open
  and says how many files there are of each type.
- **With `samples: grey`** the array is `zyx` and a file is one plane whatever its colour type:

  | PNG colour type | plane |
  |---|---|
  | 0, grey | the stored values |
  | 2, RGB | the value the three samples share; a file where they differ raises at read |
  | 4, grey with alpha | the grey sample |
  | 6, RGB with alpha | as RGB |

- **Alpha is never data here.** An alpha sample (stored, or made by the decoder from a `tRNS` chunk) is left
  out, with or without `samples`, and must be opaque on every pixel; a file with a pixel that is not raises at
  read and says how many there are.
- **Values are returned as stored**: nothing is scaled, mixed or thresholded, so a mask's 0 and 255 stay 0 and
  255, and the binding's `segmentation_type` says what they mean.
- `z` is there for one file too; it is a stack of independent pictures in name order, not depth. dtype `uint8`
  or `uint16`, as stored. `access` is `plane`. Voxel size `None`: nothing in a PNG is read as a pixel size.

`open_array` reads each zip's directory and the PNG header (IHDR) of every file the glob chooses, no pixel.
`read` inflates and decodes the files of the planes it is asked for; a region that lies on the fill reads
nothing.

## A raw and its label

Each array places a file by that file's own height and width. A raw and a label bound to two zips (or two
folders of one) therefore pair plane for plane when

- both globs choose the same file names, so that both sort alike (`images/<name>.png`, `masks/<name>.png`);
- every mask has the height and width of its image;
- both arrays have the same `canvas` (and `count`).

The snippet sees one array at a time and cannot check the first two; the binding's `reasons` say how they were
checked. A mask of another size than its image would sit centred on its own extent, off its image.

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them); `harness list <zip url>`
shows the member names.

- `glob`: the files of one array, anchored at their folder (`masks/*.png`; `*` crosses `/`). Without it, or
  when it matches nothing, the error lists the zip's folders with the number of files in each.
- `canvas`: bind without it and the error states what the files are, e.g. `the 609 files are 377 to 1920 pixels
  high and 635 to 2560 wide (height x width; the smallest canvas that holds them all is [1920, 2560]; 29 fit
  1024x1024, 279 fit 2048x2048, 609 fit 4096x4096); by PNG type they are 277 8 bit grey (the first is
  masks/JK01_26.04_DA3_21.png), 332 8 bit RGB (the first is masks/JK01_26.04_DA3_16.png)` (the example's
  masks). Give the smallest canvas that holds them all, and the same one to a raw and its label. A canvas
  smaller than a file gives the same statement and names one file that does not fit. Where a few files are far
  larger than the rest, most planes would be almost all fill; `png-zip-canvas-glob-krokicki-73` binds size
  classes (`skip_larger`, `skip_fitting`), this snippet does not.
- `samples: grey`: for masks and grey pictures of which some or all files are RGB. Without it a folder that
  mixes grey and RGB files fails at open with the counts shown above, and that error names this param. Every
  RGB file read is checked: a pixel whose R, G and B differ raises, with the number of such pixels and the first
  of them. Do not give it for a colour image.
- `fill`: 0 unless the images have a uniform background of another value, which the plane then continues (255
  for white-background pictures). Leave it 0 for a label.
- `count`: the number of planes, from a first open (smoke's `shapes`), so a changed zip fails at open instead of
  shifting z.

## Known limits

- **Open costs a block per file.** A PNG's size is in the file only, so `open_array` reads the first bytes of
  every file the glob matches, and `io` reads in 1 MiB blocks: for files larger than that, open costs about
  1 MiB each (644 MB for the example's 609 images of 2 to 8.6 MB in a 3.0 GB zip, once per job: blocks are
  cached). Headers
  closer together than 1 MiB are read in one request of up to 64 MiB (the example's 2.9 MB mask zip is one).
- A file whose RGB samples differ, or with a pixel that is not opaque, is noticed when its plane is read, not at
  open. A binding is safe once every plane has been read, or the files are known to be alike.
- No param reads one sample of an RGB file whose samples differ, or ignores an alpha that is not opaque;
  `png-zip-grey-glob-krokicki-92` has both (`rgb`, `alpha`), for files of one size.
- Palette PNGs raise: a pixel there is an index into a colour table, and the file does not say whether the
  index or the colour is the value. 1, 2 and 4 bit grey PNGs raise: the decoder rescales them to 0..255, so the
  stored values would be lost. Mixed bit depths raise.
- Each file is inflated and decoded whole when a region meets it; the last one decoded is kept, so the patches
  and c planes of one file cost one decoding.
- The fill is not data. A file may hold the fill value too, so its extent on its plane follows from its height
  and width only.
- 16 bit files, alpha and `tRNS` files, stored members, nested zips and the error paths were exercised on
  synthetic data only; the example is 8 bit grey and RGB files, deflated in two plain zip urls.

## Example

`examples/figshare-24968940-rat-pulmonary-vessels-he-masks.yaml`: H&E lung sections of rats with pulmonary
hypertension and masks of their vessels (figshare 24968940). `images.zip` (3.0 GB) holds 609 RGB PNGs under
`images/`, `masks.zip` (2.9 MB) the 609 masks of the same names under `masks/`.

Measured on all files (the record describes one sampled pair):

- **Images**: 609 8 bit RGB PNGs, 377 to 1920 pixels high and 635 to 2560 wide; 185 are 1920x2560 and 90 are
  960x1280. Read as `zcyx` `[609, 3, 1920, 2560]`, `uint8`; 34% of the array is fill.
- **Masks**: 277 8 bit grey PNGs and 332 8 bit RGB PNGs, mixed through the folder (plane 0,
  `masks/JK01_26.04_DA3_16.png`, is RGB and plane 1, `masks/JK01_26.04_DA3_21.png`, grey). R = G = B on every
  pixel of every RGB file. Read with `samples: grey` as `zyx` `[609, 1920, 2560]`, `uint8`.
- **Values**: 590 masks hold exactly 0 and 255. The other 19 also hold in-between values on 18 to 872 pixels a
  file, nearly all on the soft edges of their 255 regions; they are returned as stored, and the binding's `binary` type
  reads nonzero as vessel. No mask is empty (0.2% to 37% of a file is nonzero, median 1.5%).
- **Pairing**: the 609 member names under `masks/` are those under `images/`, and every mask has exactly its
  image's height and width (all 1218 PNG headers, read through the snippet). 320 of the names are not ASCII
  (`MA19_33L3_16_σ10.png`); both zips sort alike.

How it was tested:

- All 609 label planes were read through the snippet and compared with a separate decoding of the downloaded
  `masks.zip` placed at `(1920 - h) // 2`, `(2560 - w) // 2`: equal on every pixel, the RGB plane 0 and the
  grey plane 1 among them.
- Seven raw planes (0, 1, 121, 243, 364, 486, 608; 960x900 to 1920x2560) were compared with the member fetched
  whole by `io.fetch` and decoded apart: equal. On each the image under the mask is darker than outside it
  (mean 94 to 158 against 144 to 195), as stained vessel wall is against lung tissue and background.
- `harness smoke`: ok, raw `[609, 3, 1920, 2560]`, label `[609, 1920, 2560]`, no warnings, 647 MB fetched.
  `harness describe --binding --planes 5`: one id (255) on each label plane, 0.5% to 9.5% nonzero in the central
  1024x1024. `harness crop --n 4`: 4 of 4 crops, none rejected; the overlays show the mask outlining a vessel
  wall.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
