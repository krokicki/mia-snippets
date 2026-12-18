# tiff-grey-palette-rgb-zip-canvas-csv-points-i1046

Reads a folder of **grey pictures stored as single-page TIFFs of differing height, width and kind**, members of a
zip, as one array, one image per z plane; and, with `points`, the **X,Y point table beside each image** as point
ids on the same planes. One snippet reads both arrays so that the images and their points share one order, one
canvas and one placement.

It is for sets the other canvas readers stop at: `tiff-grey-lut-zip-canvas-glob-i493` refuses an RGB file,
`tiff-png-rgb-zip-canvas-glob-i418` refuses a grey or palette file, and `png-mask-csv-points-tiff-grid` reads
one table on one image as `yx`.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas (height,
width). An image's pixels sit unchanged in the centre of its plane; the rest of the plane is 0. See *What the
fill means*.

## What each kind of file is read as

One grey value per pixel, whatever the file's layout. The kinds may be mixed under no name pattern:

| kind | TIFF | value |
| --- | --- | --- |
| grey | PhotometricInterpretation MINISBLACK, one sample of 8 or 16 unsigned bits (a 12-bit packed sample is unpacked by `tifffile` into uint16) | the sample |
| palette | PALETTE, 8 bits, colormap the **plain grey ramp** | the stored index |
| RGB | RGB, 8 bits a sample, 3 samples, or 4 of which the last is alpha | the middle one of red, green and blue |

- **Palette.** The file is read only when entry `i` of its colormap is grey level `i`: red = green = blue and
  the high byte of the 16-bit entry equals the index (writers store level `i` as `i * 256` or `i * 257`). The
  index is then the grey level the file shows, the same thing a grey or RGB file beside it holds. Any other
  colormap raises with a description of it (its size, its first entries, the first entry that is a colour or
  shows another level than its index): under a dimming or inverting LUT the indices and the picture differ, and
  in a set that also holds RGB pictures this snippet does not choose between them. No colormap is ever applied.
- **RGB.** The record this was written for calls its images greyscale, and its RGB files are grey pictures saved
  as RGB. The file is read as grey only where its samples say so: by default (`rgb_spread` 0) red, green and blue
  must be equal at every pixel, and the value is that common value. A file where they differ raises at `read`,
  naming the file, how many pixels differ, the largest difference and the first pixel over the spread.
  `rgb_spread: n` accepts differences up to `n` grey levels; the value is the middle one of the three samples,
  so at a spread of 1 it is the value two of them share. It is for the rounding a colour-managed save leaves in
  a grey picture, not for colour pictures: those belong to a reader that keeps `c`.
- **Alpha.** A fourth sample is read only when the file declares it alpha and it is 255 at every pixel; any
  other alpha raises at `read`. Nothing is blended.
- Stacks, several pages, 16-bit RGB, inverted grey (MINISWHITE), signed, 32-bit and float samples raise, and so
  does anything that is no TIFF (a macOS `._` sidecar), with its first bytes. Every refusal names the file and
  says what it holds: at open when the canvas is measured, at `read` when it is given.

How many files are of each kind is on the opened array as `kinds` (`{'grey uint8': 1630, 'grey uint16': 520,
'palette uint8': 733, 'RGB uint8': 140}` for the example), over the files whose headers were read so far: all of
them when the canvas was measured. The harness does not print it; it is there for a test or a debugging round.

## The point form

With `points`, plane `k` is the table of image `k`:

- **Table.** Text, a header line `X,Y` (any case, a BOM and quotes allowed), then one row of two whole numbers
  per point; `\n` or `\r\n`. A row that is not two whole numbers raises with its line: the snippet does not round
  a point that lies between pixels. An empty line is no point and takes no id. Any other header raises.
- **Coordinates.** `X` is the 0-based column and `Y` the 0-based row of the table's image (see *Example* for the
  evidence). The pixel of the canvas that this image pixel lies on, row `(height - h) // 2 + Y`, column
  `(width - w) // 2 + X`, takes the point's **1-based row number** in its table; every other pixel is 0. One
  pixel per point: nothing is drawn around it. Of two points on one pixel the later row stays.
- **A table without rows** (header only) is a plane of zeros: an image with no cell.
- **Points outside the image.** By default (`margin` 0) a point outside its image raises at `read` with the
  table, the image and its size, the ranges of X and Y, how many points are outside and how far the farthest is.
  `margin: n` puts a point up to `n` pixels beyond an edge on the nearest pixel of that edge, with its id; one
  further out still raises. Give it for clicks a pixel or two past the border. Where the ranges show X up to the
  width and Y up to the height in many tables, the tables count from 1 and this snippet is not their reader.
- **Size.** The table states none: the image's height and width come from the image's header, so reading a
  point plane reads that image's member (never its pixels) unless the canvas was measured at open.
- **Dtype.** `uint32`. `counts` on the opened array gives, per plane read so far, `points`, `moved` (onto an
  edge by `margin`) and `overwritten` (points whose pixel a later row took).

## URLs and params

- **URLs.** Each URL names one zip: a plain `<zip url>`, or `<outer zip url>::<inner zip member>`; an outer
  member glob is expanded with `io.expand`. The member patterns are params so that the URL is the zip, which is
  what `harness fetch` and `stage` fetch. A URL with two `::`, or one that is no zip, raises.
- **`glob`** (needed by both forms) picks the images: an `fnmatch` pattern over member names (`*` also crosses
  `/`). A point array takes the `glob` of its image array. Without it, or with one that matches nothing, the
  error lists the zip's file counts by folder and extension.
- **`points`** (label form) picks the tables. Images and tables must pair one to one by key; open raises with
  the keys left over on either side.
- **`key`** (optional): a regular expression matched against the whole base name of every chosen file; the key
  is what its groups capture. Default: the base name without its extension, which pairs `img/7.tiff` with
  `ground_truth/7.csv`. Planes are ordered by key, digit runs comparing as numbers (9 before 10). Plane `k` is
  the `k`-th key, not the image numbered `k`, when numbers are missing.
- **`canvas: [height, width]`** (optional): without it `open_array` reads every image's header and takes the
  largest height and the largest width, and the dtype that holds every file. A TIFF's tags may follow its
  pixels, so each member is read whole for its header; a zip whose images are half of it or more is then taken
  whole with `io.fetch`. Given, only the first image's header is read at open and every other file is checked
  when `read` decodes it. An image larger than a given canvas raises at `read`; nothing is cropped.
- **`dtype`** (image form; `uint8` or `uint16`): required with `canvas`, measured otherwise. An 8-bit file in a
  `uint16` array keeps its values 0..255.
- **`rgb_spread`** (image form) and **`margin`** (point form): above. Each form refuses the other's params.
- **Axes** `zyx` (z is there for one image too; it is a stack of independent images, not depth). **Access**
  `plane`: a member is inflated and decoded whole whatever the region; the last plane built is kept.
  **Voxel size** `None`: the files of one array need not share a pixel size, and the example's resolution tags
  are print sizes (300 and 450 per inch, or none).

## Choosing params

No param needs `harness describe`'s format parsers: the snippet says what the zip offers and what it measured.

- `glob`, `points`: the record's path patterns, anchored at their folders. A wrong pattern raises with the zip's
  folders and extensions to choose from.
- `key`: start without it; give it when the pairing error lists keys that differ by a suffix.
- `canvas`, `dtype`: leave both out. `harness smoke` reports each array's shape as measured and warns when the
  dtype is not the record's. To spare later jobs the read of every header, put that height and width on both
  arrays and that dtype on the image array, with a reason. Wrong numbers cannot give a wrong plane, only an
  error naming the first file that does not fit.
- `rgb_spread`, `margin`: leave both out. They are needed only when a `read` raises, and the error states the
  number to give and what it would accept. With a given canvas such an error comes at the plane that holds the
  file, not at open, so a set should be read through once (as the test below did) before they are settled.

## What the fill means

- The 0 around an image is not data and cannot be told from data by its value: 25% of the example's image
  pixels are 0. A point plane is 0 wherever there is no point, in the fill and in the image alike.
- The harness draws crops anywhere on the canvas, so a crop may show part of an image with black beside it; a
  crop with no image pixel is constant and the content filter drops it.
- An image and its points are placed by the image's own size, so they agree by construction.

## Known limits

- The fill, above (21.7% of the example's array).
- 8-bit and 16-bit files in one array are on different scales (the example's 12-bit files reach 2252, its 8-bit
  files 255); nothing is rescaled.
- A point is one pixel. Two points on one pixel leave one id (161 of the example's 431,321 points are lost this
  way, in 93 tables), and a moved point sits up to `margin` pixels from where the table puts it.
- Whether X,Y count from 0 or from 1 is fixed (0), not a param; a table that counts from 1 is placed one pixel
  down and right of its writer's intent unless a point reaches the far edge and raises.
- With a given `canvas`, files other than the first are checked at `read`, and `kinds` grows as files are read.
- Each image is decoded whole and each plane is a full canvas in memory.
- Measuring reads every image member whole: the whole zip when the images are half of it or more.
- The example is deflated members of one zip at a plain URL holding uncompressed TIFFs in strips, of
  both byte orders. Stored members, compressed TIFFs, RGB with samples in separate planes, the `i * 256`
  ramp, `key`, and every refusal were exercised on synthetic zips only.

## Example

`examples/zenodo-17088532-cellfmcount-neural-progenitor-nuclei.yaml`: Zenodo record 17088532, *CellFMCount*,
widefield fluorescence images of neural progenitor cells with a dot annotation at each cell, in
`cellfmcount.zip` (1,715,550,370 bytes): `dataset/img/<id>.tiff` and `dataset/ground_truth/<id>.csv`, 3,023 of
each, ids 0 to 3024 without 195 and 1280, and `dataset/metadata.csv`.

Read from every member of the zip:

| kind | files | sizes (height x width) |
| --- | --- | --- |
| grey, 8 bits | 1,630 | 1200x1600 (1,392), 600x800 (238) |
| grey, 12 bits packed (QCapture Pro), read as uint16, 11..2252 | 520 | 1001x1001 |
| palette, 8 bits, one colormap: the plain ramp, entry i = i * 256 | 733 | 1036x1391 (533), 1040x1392 (200) |
| RGB, 8 bits (Photoshop) | 140 | 1036x1391 (119), 447x600 (19), 1200x1600 (2) |

- Of the 140 RGB files, 137 have red = green = blue at every pixel. `1200.tiff` has green one level below red =
  blue at 352 of 1,920,000 pixels and `1210.tiff` at 1 pixel: hence `rgb_spread: 1`, under which those pixels
  read as red = blue. `2248.tiff` has a fourth sample, associated alpha, 255 throughout.
- The kinds follow no name pattern (the RGB files lie in 69 runs of ids, the palette files in 74), so the glob
  cannot split them, and the array is `uint16` for the 520 12-bit files.
- Tables: 2,505 with rows and 518 header-only; 431,321 points, at most 2,546 in one table; every row two whole
  numbers; the row count of every table equals `cell_count` in `metadata.csv`.
- **0-based.** the smallest X is 0 in 5 tables and the smallest Y is 0 in 5; X never equals its image's width. Read as 0-based, 4 points
  lie outside their image: `1186` (971,-1), `1285` (1151,-2), `1416` (333,-2) and `1401` (1206,1200 on a height
  of 1200). Read as 1-based, 14 points in 13 tables would. Hence 0-based with `margin: 2`, which puts those four
  on the nearest edge pixel. With X and Y exchanged, 1,705 tables would have points outside, and where both
  readings fit the image the mean image value under the points falls from 71.6 to 38.5. The mean image around the points does not settle the last
  pixel: it peaks between offsets -1 and 0 on both axes, on nuclei some 20 pixels wide.

Bound as one raw `(3023, 1200, 1600)` `uint16` and one label `(3023, 1200, 1600)` `uint32`.

Tested:

- **Every plane.** All 3,023 planes of both arrays were read through the snippet (the example's params, the zip
  from the harness's cache) and compared with a reading that uses neither `tifffile` nor the snippet: IFD,
  strips, 12-bit unpacking and samples by hand, the table by hand. Each image plane holds its file's grey values
  at the stated place and 0 elsewhere; each point plane holds the same ids on the same pixels: 431,160 marked
  pixels, 4 points moved, 161 overwritten.
- **Palette then RGB.** Regions of `2330.tiff` (palette), then `2459.tiff` (RGB), then `2330.tiff` again, then
  `2248.tiff` (alpha), `1200.tiff` (spread 1), `317.tiff` (12-bit) and `2800.tiff` (600x800) equal the same
  reference. Plane of `305.csv` is all 0; row 1 of `2330.csv` (1207,404) is id 1 at canvas (486, 1311), the
  image's offset (82, 104) added.
- **Defaults raise.** Without `rgb_spread`, reading `1200.tiff` raises with its 352 pixels; without `margin`,
  `1186.csv` raises with its ranges; `margin: 1` raises on `1285.csv`; `dtype: uint8` raises on `317.tiff`.
- **Measured.** `harness smoke` on the binding without `canvas` and `dtype` is `ok` and reports
  `[3023, 1200, 1600]` for both arrays (about 19 s an array from the cached zip; from the network it is the
  whole zip, which the harness's `io.fetch` took in 759 s).
- **From zenodo.org.** `harness smoke` on the example binding: `ok`, 3,225,762 bytes, warnings only that raw
  `uint16` is not the record's `uint8` (the record probed one palette file) and that the record gives the label
  no dtype. `harness crop --n 4`: 4 crops of 4 (2 boxes rejected for overlap), 5,322,914 bytes; in `harness
  preview`'s overlay the marked pixels lie on nuclei. `harness verify` passed every check but `crop.json has no
  licence`: the issue's record block carries none.
- Synthetic zips (deflated and stored members): every kind above plus compressed and separate-plane files, the
  measured and the given canvas, `key`, and each refusal listed in this README.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
