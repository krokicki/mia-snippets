# jpeg-zip-png-threshold-masks-stem-canvas-i1628

Colour JPEG pictures of differing sizes in a zip, and for each picture one PNG in a sibling folder of the same
zip that marks something on it (an object mask, an edge map), read as a binary label on the picture's grid.
Written for TVMI3K (Zenodo 6813974): `TVMI3K/{Train,Test/Test1,Test/Test0}/{images,masks,edges}/`, 3158
pictures with a mask and an edge map each.

## What it reads

| `array` | urls | result |
|---|---|---|
| `pictures` | `<zip>::<folder>/images/*.jpg` | `zcyx` uint8, c = R, G, B; one picture per z plane |
| `masks` | `<zip>::<folder>/masks/*.png`, with `pictures`: the raw's urls | `zyx` uint8, 1 where the PNG's grey is at least `threshold`, 0 elsewhere |

- **Order.** The planes are the pictures in the order the urls give them; a glob's matches come sorted by member
  name (as strings). This is a stack of independent pictures, not a time series: the snippet has no `t`.
- **Pairing.** The PNG of `<folder>/<any name>/<stem>.jpg` is `<folder>/<another name>/<stem>.png` in the same
  zip: same stem, same folder above the one the file lies in, so `Train/masks/01(44).png` and
  `Train/edges/01(44).png` both belong to `Train/images/01(44).jpg` and never to a picture of `Test/`. Stems are
  compared as plain text (brackets are not glob syntax here). Open raises unless every picture has exactly one
  PNG among the label's urls and every PNG a picture. Two labels of one raw are two `masks` arrays.
- **Canvas.** An array has one shape, so every plane is `canvas` [height, width]. A picture sits unchanged in the
  centre, at row `(height - h) // 2` and column `(width - w) // 2`; its PNG at the same place; 0 around. Nothing
  is cropped or resampled: a picture larger than the canvas raises when it is read. The fill is not data.
- **A PNG is read by its own header**, since one folder mixes layouts (TVMI3K's `Train/masks`: 1956 palette,
  333 grey, 9 grey with alpha, 7 RGB): palette of 1 to 8 bits, or 8 bit grey, grey with alpha, RGB, RGB with
  alpha. A palette file gives the grey of each pixel's palette colour, never the stored index (the palettes
  differ from file to file: background is index 0 in one file and 255 in the next). Only the colours a file
  uses count; unused palette entries are never looked at. Bytes after the IEND chunk are not read.
- **Threshold.** A pixel is 1 where its grey is at least `threshold` (128), which splits a soft edge in the
  middle and is right where a file's background is a dark grey other than 0. A plane without a 1 is returned as
  any other (TVMI3K's Test0 has no objects).
- **Colours.** A used colour with R = G = B is that grey. One whose samples differ raises, unless they differ by
  no more than `tint`; then its grey is its luma, `(19595 R + 38470 G + 7471 B + 32768) >> 16` (ITU-R 601 in
  whole numbers, what the usual libraries give for "convert to grey"; equal to the sample where the three are
  equal). The choice of formula matters only for a colour with samples on both sides of the threshold, and the
  error counts those pixels.
- **Alpha.** A pixel that is not opaque (an alpha sample, a tRNS chunk) raises, unless `transparent` is
  `background`; then each grey is weighted by its alpha (`grey x alpha / 255`, rounded), the file as it shows on
  black, so a transparent pixel is 0.
- **Size check.** When a plane of a label is read, the PNG must have the height and width that its picture's
  JPEG frame header states; otherwise the read raises. A grey (one component) JPEG is given as R = G = B.

## What a read costs

`open_array` reads the zip's directory (through `io.expand`) and nothing else once `canvas` is given: no picture
and no PNG. `access` is `plane`: a read of a picture plane fetches and decodes that JPEG; a read of a label
plane fetches that PNG and the start of its picture (the frame header: by range for a stored member, which is
one of `io`'s 1 MiB blocks; a deflated picture is staged whole, and the raw's read of it then costs nothing).
The last plane built is kept, so the channels and patches of one picture cost one decoding.

## How the params are chosen (no `harness describe` needed)

- `array`, `pictures`: missing or wrong, the error lists the zip's folders with their file counts by extension
  and a first file name, and for a pairing that does not hold, the first pictures without a PNG and the first
  PNGs without a picture.
- `canvas`: leave it out of a `masks` array (or give a `pictures` array the label's urls as `masks`). Open then
  reads the header of every PNG and raises with the number of files of each size and the canvas to give, e.g.
  for TVMI3K's Train: 1774 of 2064x3088, 277 of 1536x1536, 136 of 1792x1792, 118 of 1536x2048, canvas
  [2064, 3088], 13% fill. The PNGs are small and lie together in the zip, so this is a few range reads of their
  part of it (13.6 MB for Train's 2305 masks), never a request per file and never the pictures (2 GB there, a
  block of the zip per picture). Give the same canvas to the raw and to each of its labels.
- `tint`, `transparent`: not chosen freely. Reading a PNG that needs one raises and says what the file holds:
  how many pixels and colours differ, by how much, the most frequent such colour and how many pixels straddle
  the threshold; or how many pixels are not opaque, in which rows and columns, with which greys. That tells a
  mask with tinted soft edges (differences of a few dozen on a small share of pixels, or on a near-black
  background) from a colour picture, which this snippet does not read as a mask.
- `threshold`: 128 unless the binding has a reason.

## Limits

- Zip members only (`<zip>::<member or glob>`), stored or deflated; one PNG per picture, in a sibling folder.
- 8 bit JPEG pictures; 16 bit PNGs and class or instance id masks are not read (the label is 1 and 0).
- No pixel size: JFIF density and pHYs are print resolutions (`voxel_size_nm` is None).
- A member name that contains `[`, `*` or `?` cannot be named singly in a url, since `io.expand` reads it as a
  glob; a glob that matches it works.
- Per-file checks (tint, alpha, sizes) happen when a plane is read, not at open: open reads no file.
