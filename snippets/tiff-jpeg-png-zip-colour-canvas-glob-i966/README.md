# tiff-jpeg-png-zip-colour-canvas-glob-i966

Reads a set of colour 8 bit pictures that **differ in height and width and in format**, members of a zip, as one
array: one picture per z plane, red, green and blue along c (`zcyx`, `uint8`). It was written for a zip of
micrographs cut to the size of each pollen grain, 73 folders of TIFFs and JPEGs in which 57 files named `.jpg` are
TIFFs and every folder has a `Figura1.TIF`.

It is for sets that the other canvas readers refuse:

- **JPEG, TIFF or PNG by the first bytes, never by the name**, mixed in one array. `jpeg-zip-colour-canvas-glob-i726`
  reads JPEGs only and stops at the first TIFF named `.jpg`; `tiff-png-rgb-zip-canvas-glob-i418` reads no JPEG.
- **Ordered by the whole member name, folder included.** `tiff-png-rgb-zip-canvas-glob-i418` keys a plane by its
  base name, so one glob over folders that each hold `Figura1.TIF` raises there.
- **Every file that is not a picture is named in one error at open**, not one file per attempt, and `exclude`
  leaves files out that the glob cannot avoid.
- **3 and 4 samples a pixel in one array.** A fourth sample (alpha) is never returned. See *The fourth sample*.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). A picture's pixels sit unchanged in the centre of its plane; the rest of the plane
is `params.fill` (0 unless given) in all three channels. Nothing is cropped or resampled.

It **reads the header of every picture at open** (nothing is decoded), so formats and sizes are known before any
pixel is read: the canvas need not be guessed, a picture that does not fit is an error at open and not in the
middle of a crop job, and the error says what the size classes are.

## What it reads

- **URLs.** Each URL names one zip: a plain `<zip url>`, or `<outer zip url>::<inner zip member>` for a zip
  nested in another (an outer member glob is expanded with `io.expand`). Several URLs are concatenated in binding
  order; a zip named twice raises. The picture pattern is a param and not a `::<glob>` part of the URL, so that
  the URL is the zip: one zip is one download, where a member glob is one request per picture. A URL with two
  `::` raises with that explanation.
- **Pictures** (`glob`, less `exclude`). Members whose name matches, stored or deflated in the zip. What a file is
  is decided by its first bytes:
  - JPEG (`FF D8`): 8 bit, three components (decoded to RGB) or one (grey, given as R = G = B).
  - TIFF (`II*\0`, `MM\0*`, BigTIFF): one page in one series, 8 bits a sample, PhotometricInterpretation RGB, 3
    samples a pixel or 4, the samples together (`YXS`) or in separate planes; any compression `tifffile` and
    `imagecodecs` decode, strips or tiles.
  - PNG: colour type 2 (RGB) or 6 (RGB with alpha), 8 bits. An RGB PNG that names a transparent colour (tRNS) is
    decoded with an alpha sample, treated as any other.

  Anything else that the glob matches (a text file, a macOS `._` sidecar, a grey, palette, 16 bit or multi-page
  TIFF, a grey or palette PNG, a 12 bit or four-component JPEG, an encrypted member) makes open fail. The error
  names every such file (the first 20, and their number) with what each is, and the formats of the others.
- **Order.** Within a zip, by the whole member name, compared folder by folder with digit runs as numbers
  (`a/Figura2.TIF` before `a/Figura10.TIF`, both before `b/Figura1.TIF`).
- **Array.** Axes `zcyx`, c of size 3 (R, G, B); `z` is there for one picture too. It is a stack of independent
  pictures in name order, not depth. dtype `uint8`; the samples are returned as stored (a JPEG's as libjpeg
  converts them from YCbCr): no colour profile and no orientation tag is applied. `access` is `plane`. Voxel size
  `None`: the files of one array need not share a pixel size, and what a TIFF or a JPEG states is a print
  resolution (the example's TIFFs state 100 pixels per inch).

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them); none needs `harness
describe`.

- `glob`: the pictures of one array, by folder and not by extension, since the extension says nothing about the
  format and a pattern's letters match in their own case only (`POLLEN73S/*/*`; `*` also crosses `/`). Without
  it, or when it matches nothing, the error lists the zip's folders, each with its number of files per extension
  as written and a first file. Where a zip has more than 20 folders, their names are written `*` from the deepest
  level up: `POLLEN73S/ (1 .txt; e.g. POLLEN73S/_README.txt); POLLEN73S/*/ (1537 .TIF, 843 .jpg, 142 .tif, 1 .JPG
  in 73 folders; e.g. POLLEN73S/acrocomia_aculeta/Figura1.TIF)`.
- `exclude`: only when the error that names the files that are not pictures names files the glob cannot avoid.
- `canvas`: bind without it once. The error states the formats and sizes, for the example: `the 2523 pictures
  (787 JPEG, 1736 TIFF (1155 of them with a fourth sample), by their first bytes) are 43 to 1280 pixels high and
  60 to 1706 wide (height x width; 128 fit 128x128, 1218 fit 256x256, 2206 fit 512x512, 2516 fit 1024x1024, 2523
  fit 2048x2048); the tallest is ... Counted by the smallest [height, width] of 64, 128, 256, ... that holds
  each, the size classes are: [64, 128] 1, [128, 64] 3, [128, 128] 124, ..., [1024, 1024] 249, [1024, 2048] 1,
  [2048, 2048] 6. The smallest canvas that holds them all is canvas: [1280, 1706], of which 95% would be fill`.
  - Where that canvas has a small share of fill, give it.
  - Where it is mostly fill, **do not bind it**: nearly every crop drawn on it is empty and fails the harness's
    content filter. Bind size classes instead, one array each.
- **Size classes** (`canvas` + `skip_fitting` + `skip_larger`), from the counts the error gives.
  - A chain of squares: `canvas: [S, S], skip_fitting: [[S/2, S/2]], skip_larger: true` holds the pictures that
    fit `SxS` and not the next smaller square. The smallest class has no `skip_fitting`. The last class takes the
    canvas of the largest picture and no `skip_larger`, so a picture that were larger still fails the open. The
    "N fit SxS" numbers give the counts by subtraction (1218 - 128 = 1090 for 256x256 above).
  - By height and by width, where pictures are long and narrow: `canvas: [H, W], skip_fitting: [[H/2, W],
    [H, W/2]], skip_larger: true` holds the pictures higher than `H/2` and wider than `W/2` that fit `[H, W]`.

  Every picture is then in exactly one array. A class that holds no picture raises `no picture is left` and is
  not bound.
- `count`: the number of planes, from a first open (smoke's `shapes`), so a changed zip fails at open instead of
  shifting z. A wrong count's error states the right one and the array's share of fill.
- `alpha`: leave it out. Give `ignore` only after a read raised for a picture that is not opaque, from what the
  error says about it (below).
- `fill`: 0 unless the pictures have one uniform background value, which the plane then continues.
- `staged: true`: where the binding's arrays need most of the zip anyway (a set of TIFFs: see *Known limits*) and
  it fits the byte cap. The arrays after the first, of other snippets too, then read the local file.

## The fourth sample

A TIFF of 4 samples a pixel or a PNG with alpha holds R, G, B and one more. The array has three channels and no
way to say which pixels a file does not show, so:

- Where the fourth sample is **255 on every pixel** of a picture, it says nothing and is left out.
- A picture with **other values** raises when a region that meets it is read, with the number of such pixels, the
  alpha values, how many are 0, the rows and columns they lie in, whether they all lie on the picture's outermost
  rows and columns, and the range of the colour samples under them. For the example: `...piper_aduncum (32).tif:
  164 of the picture's 6776 pixels (2.42%) are not opaque: its fourth sample (ExtraSamples: associated
  (premultiplied) alpha) is 64..128 there (0 pixels are 0), in rows 0..87 and columns 0..76 of 88x77, all of them
  on the picture's outermost rows and columns, over stored colour samples 99..159`.
- **`alpha: ignore`** reads the stored R, G, B of every pixel as they are and leaves the fourth sample out
  whatever it holds. Choose it from that error: where the colour samples under the transparent pixels are picture
  content (an alpha that marks a border or a region), the picture is whole without it; where they are a constant
  (0 or 255 behind a cut-out) the transparent part becomes a flat area of that colour; where the alpha is truly
  premultiplied, the stored colours of partly transparent pixels are darkened by it. Give the reason in the
  binding.

Pictures of 3 samples are read the same either way.

## What the fill means

- The fill is not data. A picture may hold the fill value too, so it cannot be told from data by its value; a
  picture's extent on its plane follows from its height and width only (rows `(H - h) // 2` to `+ h`, columns
  `(W - w) // 2` to `+ w`).
- The harness draws crops anywhere on the canvas, of one channel of one plane. A crop shows a picture, or a part
  of it, with the fill around it, and its intensity stretch includes the fill. A crop that lies entirely on fill
  is constant and the harness's content filter drops it.
- `harness crop` draws an array in proportion to its crop positions, and a plane no larger than the crop has one.
  With size classes, most crops therefore come from the arrays with the largest canvases, however few pictures
  they hold (see the example).
- The planes are independent pictures. z is the order of the member names, and position on the canvas says
  nothing about where an object lay on its slide.

## Known limits

- **Open costs the headers, and a TIFF's header costs the TIFF.** A JPEG's and a PNG's size are in their first
  bytes (4096 are read; a JPEG whose frame header lies later, behind an EXIF block or a colour profile, is read
  whole). A TIFF's tags may follow its pixels (they do in 1,679 of the example's 1,736), and a deflated member
  cannot be read from its end, so every TIFF member is read and inflated whole at open. Read by range, members
  closer together than 1 MiB are read in one request of up to 64 MiB, and `io` keeps what was read for the job.
  For the example either way is the whole zip, 416,037,513 bytes once per job: 40 s by range; staged, the
  download took 8 s. A zip in the raw cache is read in place and costs nothing.
- Each array of a binding reads the headers again (from the job's cache or the local file): 3 s per array for
  the example.
- Each file is inflated and decoded whole when a region meets it; the last one decoded is kept, so the three
  channels and the patches of one picture cost one decoding. A region that lies on the fill reads nothing, so a
  picture that is not opaque raises only when a region meets it.
- Only the header is read at open. A file cut short after its header fails when it is read, with its name; a
  JPEG cut short is decoded by libjpeg without an error.
- The fourth sample is all or nothing per picture: opaque everywhere, or the binding ignores it for the whole
  array. The snippet does not blend a picture onto a background.
- 8 bit colour only: no grey TIFF or PNG, no 16 bit, no palette, no stacks, no labels. A class given by a folder
  name has no representation in the binding format; one array per folder (by `glob`) keeps classes apart, at one
  binding entry per folder and size class.
- The size classes are rectangles given by the binding; pictures no class holds are in no array, and nothing but
  `count` (and the sum of the counts against the number of files) says so.
- JPEG is lossy, and a JPEG's EXIF orientation and a TIFF's Orientation tag are not applied: pixels are in file
  order.
- A deflated inner zip, or a server ignoring Range, is fetched whole at open.
- The example is deflated members of a zip at a plain URL: little-endian TIFFs with their tags after their
  pixels (1,674 LZW with a horizontal predictor, 5 uncompressed; 1,155 of 4 samples), 57 big-endian uncompressed
  ImageJ TIFFs named `.jpg`, and 787 baseline three-component JPEGs (one with its frame header at byte 17,178).
  PNGs, grey JPEGs, BigTIFF, samples in separate planes, opaque alpha, alpha inside a picture, stored members,
  nested zips, several URLs, a server without Range, `exclude`, `fill`, `skip_fitting` with two sizes and the
  refused kinds of file were exercised on synthetic zips over a local range server only.

## Example

`examples/figshare-12536573-pollen73s-brazilian-savannah.yaml`: Figshare 12536573, `POLLEN73S.zip` (416,037,513
bytes, 2,524 files, all deflated), bright-field micrographs of pollen grains of 73 types, one folder per type,
each picture cut to its grain.

Measured on all files, outside the snippet: 2,523 pictures, 43x60 to 1280x1706 pixels (median 249x247). By their
first bytes 1,736 are TIFF and 787 JPEG: the 1,679 files named `.TIF`/`.tif` are TIFFs, and of the 844 named
`.jpg`/`.JPG`, **57 are TIFFs** (30 of `cecropia_pachystachya`, 26 of `poaceae_sp`, 1 of `serjania_sp`). 1,155
TIFFs (all 35 files of 33 folders) have 4 samples a pixel, `ExtraSamples` associated alpha: 127 or 128 on the
leftmost column and the bottom row, 63 or 64 in their corner, 255 on every other pixel, in every one of them. The
stored colours of those pixels are not darkened (their mean brightness is 0.99 to 1.02 of the next column's or
row's), so they are read as stored: `alpha: ignore`.

One canvas of 1280x1706 would be 95% fill. The binding has five raws, a chain of squares over the one glob
`POLLEN73S/*/*`, every picture in exactly one:

| canvas | pictures | fill |
|---|---|---|
| 128x128 | 128 | 30% |
| 256x256 | 1,090 | 43% |
| 512x512 | 988 | 57% |
| 1024x1024 | 310 | 58% |
| 1280x1706 | 7 | 39% |

Tested on the real zip, from `ndownloader.figshare.com`:

- All 2,523 planes were read through the snippet and the harness's `IO` (one channel of the whole plane, as the
  crop job asks; every seventh plane also all channels and a region with a step) and compared with a separate
  decoding of the downloaded zip (`tifffile.imread`, `imagecodecs.jpeg_decode`), the classes and the plane order
  computed there from separately measured sizes: every plane holds its file's pixels at the stated place and 0
  elsewhere, and every member is in exactly one array.
- By range from an empty cache, on one canvas of 1280x1706 that holds all 2,523, these planes in this order, each
  equal to the separate decoding: `cecropia_pachystachya (31).jpg` (a JPEG), `cecropia_pachystachya (11).jpg`
  (TIFF bytes `MM\0*`), `serjania_sp (28).jpg` (JPEG), `serjania_sp (29).jpg` (TIFF bytes), `Figura1.TIF` of
  `acrocomia_aculeta` (plane 0) and of `arachis_sp` (plane 70), `piper_aduncum (32).tif` (88x77, 4 samples),
  `ochroma pyramidale/Figura14.TIF` (the largest, the whole plane), `guapuruvu_23.JPG`, and the first again.
  (`cecropia_pachystachya (1).jpg`, which the issue took for an ordinary JPEG, is a TIFF too; the folder's five
  JPEGs are (31) to (35).)
- `harness smoke` from an empty cache: ok, shapes `[128, 3, 128, 128]`, `[1090, 3, 256, 256]`, `[988, 3, 512,
  512]`, `[310, 3, 1024, 1024]`, `[7, 3, 1280, 1706]`, 0 warnings, 416,037,513 bytes fetched (the zip, once), 24 s.
- `harness crop --n 4` with two seeds made 4 of 4 crops each and `--n 16` made 16 of 16 (1 draw rejected for
  content, 4 for overlap); `harness verify` passed every crop (run with a licence added to the record: the
  issue's record block has none, and verify asks for one). Of the 24 crops, 19 came from the 1024x1024 array, 3
  from 1280x1706, 2 from 512x512 and none from the two smallest classes, which hold 1,218 of the pictures and
  0.0005% of the binding's crop positions. A human should decide whether that weighting is wanted.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
