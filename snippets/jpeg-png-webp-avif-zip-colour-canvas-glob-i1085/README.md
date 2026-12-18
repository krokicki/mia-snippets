# jpeg-png-webp-avif-zip-colour-canvas-glob-i1085

Reads a set of colour pictures that **differ in height and width and in kind of file**, members of a zip, as one
array: one picture per z plane, red, green and blue along c (`zcyx`, `uint8`). It was written for a zip of 550
micrographs collected from the web: JPEGs (one of them a four-component Adobe YCCK file, four of them named
`.png`), PNGs (RGB, RGB with alpha, palette), three WEBPs and one AVIF, 82x65 to 3000x4000 pixels.

It is for sets that the other canvas readers refuse:

- **JPEG, PNG, WEBP or AVIF by the first bytes, never by the name**, mixed in one array.
  `jpeg-zip-colour-canvas-glob-i726` reads JPEGs only, `tiff-jpeg-png-zip-colour-canvas-glob-i966` no WEBP and no
  AVIF.
- **Every picture is given as R, G, B, whatever its file stores**: a four-component JPEG, a palette PNG and a grey
  picture too (see *What it reads*). The two snippets above and `jpeg-png-zip-sizes-glob-i565` stop at the first
  four-component JPEG or palette PNG.
- **Every file that is not a picture is named in one error at open**, not one file per attempt, and `exclude`
  leaves files out that the glob cannot avoid.
- **The kinds of file and the sizes of the whole set are stated at open**, so the canvas and the size classes are
  chosen from one error.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). A picture's pixels sit unchanged in the centre of its plane; the rest of the plane
is `params.fill` (0 unless given) in all three channels. Nothing is cropped or resampled.

## What it reads

- **URLs.** Each URL names one zip: a plain `<zip url>`, or `<outer zip url>::<inner zip member>` for a zip
  nested in another (an outer member glob is expanded with `io.expand`). Several URLs are concatenated in binding
  order; a zip named twice raises. The picture pattern is a param and not a `::<glob>` part of the URL, so that
  the URL is the zip: one zip is one download, where a member glob is one request per picture. A URL with two
  `::` raises with that explanation.
- **Pictures** (`glob`, less `exclude`). Members whose name matches, stored or deflated in the zip. What a file is
  is decided by its first bytes, and its header says the rest:

  | kind (first bytes) | read | given as |
  |---|---|---|
  | JPEG (`FF D8`), 8 bit, three components | baseline or progressive | R, G, B as libjpeg converts them from YCbCr |
  | JPEG, one component | | grey, R = G = B |
  | JPEG, four components with an Adobe (APP14) segment, transform 0 (CMYK) or 2 (YCCK) | libjpeg gives C, M, Y, K as stored: inverted, 255 for no ink | R = C·K/255, G = M·K/255, B = Y·K/255, rounded |
  | PNG, 8 bit, colour type 2 or 6 | RGB, with alpha or without | R, G, B |
  | PNG, colour type 3, 1 to 8 bits | palette | each pixel's palette colour |
  | PNG, 8 bit, colour type 0 or 4 | grey, with alpha or without | R = G = B |
  | WEBP (`RIFF....WEBP`): `VP8 `, `VP8L` or `VP8X` | lossy, lossless, extended; with alpha or without | R, G, B as libwebp decodes them |
  | AVIF (`ftyp` box with the brand `avif`), 8 bit | colour or monochrome | R, G, B as libavif converts them |

  The four-component rule is the one Pillow and the browsers use for a JPEG without a usable colour profile. It
  takes the Adobe convention from the Adobe segment: a four-component JPEG without one does not say whether its
  samples are ink or its inverse, and is refused.

  Anything else that the glob matches makes open fail: a spreadsheet, a text file, a macOS `._` sidecar, a 12 bit
  JPEG, a 16 bit PNG, a grey PNG of fewer than 8 bits, an animated WEBP, an AVIF of 10 or 12 bits, a HEIC, an
  encrypted member. The error names every such file (the first 20, and their number) with what each is, and the
  kinds of the others.
- **Alpha** (PNG, WEBP, AVIF; a PNG's `tRNS` too) is never returned. See *Alpha*.
- **Order.** Within a zip, by the whole member name, compared folder by folder with digit runs as numbers
  (`a/Asc 2.avif` before `a/Asc 10.jpg`, both before `b/B coli 1.jpg`); a capital sorts before a small letter
  (`ASc 27.jpeg` before `Asc 1.jpg`).
- **Array.** Axes `zcyx`, c of size 3 (R, G, B); `z` is there for one picture too. It is a stack of independent
  pictures in name order, not depth. dtype `uint8`. No colour profile, gamma or orientation tag is applied.
  `access` is `plane`. Voxel size `None`: the files of one array need not share a pixel size, and what a JPEG or a
  PNG states is a print resolution.

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them); none needs `harness
describe`.

- `glob`: the pictures of one array, by folder and not by extension, since the extension says nothing about the
  kind of file and a pattern's letters match in their own case only (`Parasitc Egg Image Database/*/*`; `*` also
  crosses `/`). Without it, or when it matches nothing, the error lists the zip's folders, each with its number
  of files per extension as written and a first file.
- `exclude`: only when the error that names the files that are not pictures names files the glob cannot avoid
  (`*.xlsx` in the example).
- `canvas`: bind without it once. The error states the kinds and sizes, for the example: `the 550 pictures are 1
  AVIF (1 colour; named 1 .avif), 490 JPEG (489 three-component, 1 four-component Adobe YCCK; named 408 .jpg, 73
  .jpeg, 5 .JPG, 4 .png), 56 PNG (43 RGB with alpha, 9 palette, 4 RGB; named 56 .png), 3 WEBP (2 extended, 1
  lossy; named 3 .webp), by their first bytes; they are 82 to 3000 pixels high and 65 to 4000 wide (height x
  width; 2 fit 128x128, 60 fit 256x256, 164 fit 512x512, 223 fit 1024x1024, 247 fit 2048x2048, 550 fit
  4096x4096); the tallest is ... Counted by the smallest [height, width] of 64, 128, 256, ... that holds each, the
  size classes are: [128, 128] 2, [128, 256] 6, ..., [4096, 4096] 300. The smallest canvas that holds them all is
  canvas: [3000, 4000], of which 66% would be fill`.
  - Where that canvas has a small share of fill, give it.
  - Where it is mostly fill, **do not bind it**: nearly every crop drawn on it is empty and fails the harness's
    content filter. Bind size classes instead, one array each.
- **Size classes** (`canvas` + `skip_fitting` + `skip_larger`), from the counts the error gives.
  - A chain of squares: `canvas: [S, S], skip_fitting: [[S/2, S/2]], skip_larger: true` holds the pictures that
    fit `SxS` and not the next smaller square. The smallest class has no `skip_fitting`. The last class takes the
    canvas of the largest picture and no `skip_larger`, so a picture that were larger still fails the open. The
    "N fit SxS" numbers give the counts by subtraction (164 - 60 = 104 for 512x512 above).
  - By height and by width, where pictures are long and narrow: `canvas: [H, W], skip_fitting: [[H/2, W],
    [H, W/2]], skip_larger: true` holds the pictures higher than `H/2` and wider than `W/2` that fit `[H, W]`.

  Every picture is then in exactly one array. A class that holds no picture raises `no picture is left` and is
  not bound.
- `count`: the number of planes, from a first open (smoke's `shapes`), so a changed zip fails at open instead of
  shifting z. A wrong count's error states the right one and the array's share of fill.
- `alpha`: leave it out. Give `ignore` only after a read raised for a picture that is not opaque, from what the
  error says about it (below).
- `fill`: 0 unless the pictures have one uniform background value, which the plane then continues.
- `staged: true`: where the binding's arrays need most of the zip anyway (see *Known limits*) and it fits the byte
  cap. The arrays after the first, of other snippets too, then read the local file.

## Alpha

A PNG, a WEBP or an AVIF may hold an alpha sample beside its colours. The array has three channels and no way to
say which pixels a file does not show, so:

- Where alpha is **255 on every pixel** of a picture, it says nothing and is left out.
- A picture with **other values** raises when a region that meets it is read, with the number of such pixels, the
  alpha values, how many are 0, the rows and columns they lie in, whether they all lie on the picture's outermost
  rows and columns, and the range of the colour samples under them: `...q 3 clear.png: 97 of the picture's 792
  pixels (12.25%) are not opaque: its alpha is 0..100 there (1 pixels are 0), in rows 0..8 and columns 0..19 of
  22x36, 96 of them inside the picture's outermost rows and columns, over stored colour samples 0..119`.
- **`alpha: ignore`** reads the stored colours of every pixel as they are and leaves alpha out whatever it holds.
  Choose it from that error: where the colours under the transparent pixels are picture content, the picture is
  whole without it; where they are a constant (0 or 255 behind a cut-out) the transparent part becomes a flat
  area of that colour. Give the reason in the binding.

Whether a picture has alpha is known for certain only when it is decoded (a PNG's `tRNS` chunk and an AVIF's alpha
item are not in the header that open reads), so the check is made at read.

## What the fill means

- The fill is not data. A picture may hold the fill value too, so it cannot be told from data by its value; a
  picture's extent on its plane follows from its height and width only (rows `(H - h) // 2` to `+ h`, columns
  `(W - w) // 2` to `+ w`).
- The harness draws crops anywhere on the canvas, of one channel of one plane. A crop shows a picture, or a part
  of it, with the fill around it, and its intensity stretch includes the fill. A crop that lies entirely on fill
  is constant and the harness's content filter drops it.
- `harness crop` draws an array in proportion to its crop positions, and a plane no larger than the crop has one.
  With size classes, most crops therefore come from the arrays with the largest canvases (see the example).
- The planes are independent pictures. z is the order of the member names, and position on the canvas says
  nothing about where an object lay on its slide.

## Known limits

- **Open costs the headers, and by range that is most of the zip.** A header is in a file's first bytes (4096 are
  read; a JPEG whose frame header lies later, behind an EXIF block or a colour profile, or an AVIF whose `meta`
  box is longer, is read whole: 32 of the example's 550). Read by range, members closer together than 1 MiB are
  read in one request of up to 64 MiB, and `io` reads in 1 MiB blocks and keeps them for the job, so a zip of
  pictures smaller than 1 MiB is read nearly whole: 361,285,189 of the example's 379,110,981 bytes, 27 s.
  `staged: true` takes the whole zip in one download (the example's smoke, download included, took 8 s). A zip
  in the raw cache is read in place and costs nothing.
- Each array of a binding reads the headers again (from the job's cache or the local file).
- Each file is inflated and decoded whole when a region meets it; the last one decoded is kept, so the three
  channels and the patches of one picture cost one decoding. A region that lies on the fill reads nothing, so a
  picture that is not opaque raises only when a region meets it.
- Only the header is read at open. A file cut short after its header fails when it is read, with its name (PNG,
  WEBP, AVIF); a JPEG cut short is decoded by libjpeg without an error, grey below the cut. A zip member's length
  and CRC are checked, so this can only be a file that was damaged before it was zipped.
- **Colours are the file's samples, not colour-managed.** An embedded ICC profile (16 of the example's JPEGs and
  one PNG have one), a PNG's gamma and an AVIF's or a JPEG's orientation or mirror property are not applied:
  pixels are in file order. A four-component JPEG's profile is not applied either: its R, G, B are the plain
  products above, which is what a viewer without colour management shows.
- An AVIF's size and bit depth are those of its primary item (`pitm`, `ipma`, `ispe`, `av1C` or `pixi`); a
  decoded picture of another size or of 16 bit samples raises at read. An AVIF image sequence (brand `avis`
  without `avif`), an animated WEBP and an animated PNG's later frames are not read.
- Alpha is all or nothing per picture: opaque everywhere, or the binding ignores it for the whole array. The
  snippet does not blend a picture onto a background.
- 8 bit only, no stacks, no labels. A class given by a folder name has no representation in the binding format;
  one array per folder (by `glob`) keeps classes apart, at one binding entry per folder and size class.
- The size classes are rectangles given by the binding; pictures no class holds are in no array, and nothing but
  `count` (and the sum of the counts against the number of files) says so.
- JPEG, lossy WEBP and AVIF are lossy.
- A deflated inner zip, or a server ignoring Range, is fetched whole at open.
- The example is deflated members of a zip at a plain URL. Grey JPEGs, Adobe CMYK (transform 0), grey and
  grey-with-alpha PNGs, palettes of 1 and 4 bits and with `tRNS`, lossless WEBP, alpha that is not opaque (PNG,
  WEBP, AVIF), monochrome AVIF, stored members, `fill`, `skip_fitting` with one size on its own, a zip that
  cannot be read by range and the refused kinds of file were exercised on synthetic zips only; nested zips and
  several URLs are the code of `tiff-jpeg-png-zip-colour-canvas-glob-i966` unchanged and were not exercised here.

## Example

`examples/mendeley-wbvb4whbks-ruminant-parasite-eggs.yaml`: Mendeley Data wbvb4whbks, `Parasitc Egg Image
Database.zip` (379,110,981 bytes, 555 files, all deflated), bright-field micrographs of parasite eggs in ruminant
faeces, one folder per class: five parasite folders of 50 pictures and an `.xlsx` each, and `Negative Control`
with 300. The zip is read at its S3 location; the record's Mendeley `download_url` answers the harness 403.

Measured on all files, outside the snippet: 550 pictures, 82x65 to 3000x4000 pixels. By their first bytes 490 are
JPEG (408 `.jpg`, 73 `.jpeg`, 5 `.JPG` and **4 named `.png`**: `Fasciola spp/Fas G 41.png` and `Param 1.png`,
`Param 3.png`, `Param 41.png` of `Paramphistomum spp`), 56 PNG, 3 WEBP (`Asc 19.webp` lossy, `Asc 28.webp` and
`Asc 50.webp` extended, none with alpha) and 1 AVIF (`Asc 2.avif`, 8 bit). Of the JPEGs 469 are baseline and 21 progressive; one,
`Paramphistomum spp/Param 42.jpg` (162x300), has four components and an Adobe segment with transform 2 (YCCK) and
no colour profile. Of the PNGs 9 are 8 bit palette files without `tRNS` (`Ascaris spp/Asc 11.png`, 452x850, is
one), 4 RGB and 43 RGB with alpha, **every one of them opaque**, so the binding gives no `alpha`. No JPEG states
an EXIF orientation that turns it (1 in 25 of them, 0 in two, none in the others).

One canvas of 3000x4000 would be 66% fill and a 162x300 picture a speck on it. The binding has five raws, a chain
of squares over the one glob `Parasitc Egg Image Database/*/*` less `*.xlsx`, every picture in exactly one:

| canvas | pictures | fill |
|---|---|---|
| 256x256 | 60 | 39% |
| 512x512 | 104 | 62% |
| 1024x1024 | 59 | 62% |
| 2048x2048 | 24 | 67% |
| 3000x4000 | 303 | 40% |

The last class is the 300 pictures of `Negative Control` (1852 to 3000 pixels high, 2456 to 4000 wide), two of
`Balantidium coli` and `Ascaris spp/Asc 19.webp` (2340x1080).

Tested on the real zip, from `prod-dcd-datasets-public-files-eu-west-1.s3.eu-west-1.amazonaws.com`:

- All 550 planes of the five arrays were read through the snippet and the harness's `IO` (one channel of the whole
  plane, as the crop job asks; every seventh plane also all channels and a region with a step) and compared with
  a separate decoding of the downloaded zip, the classes and the plane order computed there from separately
  measured sizes: every plane holds its file's pixels at the stated place and 0 elsewhere, and every member is in
  exactly one array. The separate decoding is `imagecodecs` called per file for JPEG, RGB PNG, WEBP and AVIF; the
  9 palette PNGs were decoded by hand (inflate, undo the row filters, look the palette up) and the YCCK JPEG
  converted in floating point from libjpeg's CMYK.
- `Param 42.jpg` as the snippet gives it was looked at: a grey-brown egg on a light bright-field background with
  black lettering, as the neighbouring pictures; read as ink without the inversion it is black.
- By range from an empty cache, on one canvas of 3000x4000 that holds all 550, these planes in this order, each
  equal to the separate decoding: `Ascaris spp/Asc 1.jpg` (460x612, the record's sample, 0..255), `Asc 11.png`
  (palette), `Paramphistomum spp/Param 42.jpg` (YCCK), `Asc 2.avif`, `Asc 19.webp`, `Fasciola spp/Fas G 41.png`
  (a JPEG), `Negative Control/Neg 01.jpg` (2093x2767, 0..226 as the record says), `Balantidium coli/B coli 4.jpg`
  (3000x4000, the whole plane), and the first again.
- `harness smoke` from an empty cache: ok, shapes `[60, 3, 256, 256]`, `[104, 3, 512, 512]`, `[59, 3, 1024,
  1024]`, `[24, 3, 2048, 2048]`, `[303, 3, 3000, 4000]`, 0 warnings, 379,110,981 bytes fetched (the zip, once),
  8 s.
- `harness crop --n 8` with two seeds made 8 of 8 crops each (1 and 3 draws rejected for content); `harness
  verify` passed every crop (run with a licence added to the record: the issue's record block has none, and
  verify asks for one). **All 16 crops came from the 3000x4000 array**, which has 94% of the binding's crop
  positions and is `Negative Control` but for three pictures; the 247 pictures of the four smaller classes, among
  them nearly all the parasite eggs, are drawn very rarely. A human should decide whether that weighting is
  wanted.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
