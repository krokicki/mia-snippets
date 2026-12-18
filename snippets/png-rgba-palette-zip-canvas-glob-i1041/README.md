# png-rgba-palette-zip-canvas-glob-i1041

Reads a set of colour PNG pictures that **differ in height and width**, members of a zip, as one array: one
picture per z plane, R, G, B as the c axis (`zcyx`, `uint8`). One array may mix

- 8 bit RGB with alpha (PNG colour type 6), with alpha 0, 255 or anything between,
- 8 bit RGB (colour type 2),
- palette PNGs of 1, 2, 4 or 8 bits (colour type 3), with a `tRNS` chunk or without: each index is read as its
  palette colour, never as an index or a grey.

It was written for a zip (VolcAshDB, 11,808 particle cut-outs in one folder) in which half the files are RGBA and
half are palette PNGs with transparency. `tiff-png-rgb-zip-canvas-glob-i418` raises on a palette PNG, the palette
readers (`png-palette-glob`, `png-palette-index-glob`, `jpeg-palette-png-glob`) return indices or greys, and
`png-zip-canvas-glob-i323` reads grey and RGB only and chooses files by pixel size, which costs every file's
header at every open.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). A picture's pixels sit unchanged in the centre of its plane; the rest of the
plane is `fill` (0 unless given). See *What the fill means*.

- **URLs.** Each URL names one zip: a plain `<zip url>`, or `<outer zip url>::<inner zip member>` for a zip
  nested in another. Several URLs are concatenated in binding order; a zip named twice raises, and so does a URL
  whose member part is a pattern.
- **`glob`** picks the pictures inside each zip: an `fnmatch` pattern over member names (`*` also crosses `/`),
  matches sorted by name as strings within a zip. Without it, or with one that matches nothing, the error lists
  the zip's folders with the number of files of each extension and a first file. It is a param and not a
  `::<glob>` part of the URL so that the URL is the zip.
- **`canvas: [height, width]`**. The shape of every plane. A picture of `h x w` occupies rows
  `(height - h) // 2` to `+ h` and columns `(width - w) // 2` to `+ w`. A picture taller or wider than the canvas
  raises when it is read, naming its size; nothing is ever cropped.
- **`min_bytes`, `max_bytes`** divide the files of one glob into arrays by the length of the PNG file in bytes
  (`min_bytes <= length < max_bytes`), see *Dividing a set*.
- **`transparent: zero | keep`**, see *Transparency*.
- **`fill`**. The value around a picture, 0 to 255, in all three channels.
- **`count`**. The number of planes the array must have. Open fails on another number and says the one it found.
- **Axes.** `zcyx`; c is R, G, B. `z` is there for one picture too. The z axis is a stack of independent pictures
  in name order, not depth. **dtype** `uint8`. **Voxel size:** `None`; a `pHYs` chunk is not read.
- **Access.** `plane`: a PNG is decoded whole whatever the region; the last plane built is kept, so the three
  channels and the boxes of one plane cost one decoding.
- **Other PNGs raise** when read, naming the file's kind: grey and grey with alpha, and 16 bit samples. So does a
  member that is not a PNG.

## What open reads, and what a read costs

`open_array` reads each zip's directory and nothing else (1.9 MB for the example's 11,809 entries; 3 MB and 6 s
for all 15 arrays of the example binding, from a cold job). It decodes no pixel and reads no PNG header: the
array's shape is the number of files and the canvas, and its dtype and channels are the same for every file this
snippet reads.

`read` takes a member's local header and data in one read of the zip, inflates it and checks its length and CRC
against the directory. By range that is the 1 MiB blocks the member lies in (`io`'s unit), in one request for a
member under 8 MiB. A zip in the raw cache is read in place. A deflated inner zip, or a server without Range, is
staged whole with `io.fetch`.

Only a binding **without `canvas`** measures: it reads the PNG header of every file of the array, nothing decoded,
and fails with what a canvas is chosen from. By range the headers cost the 1 MiB blocks that hold them, read in
runs of up to 32 MiB: 43 MB and 32 s for the 41 files of one of the example's globs, and 5.04 GB for all 11,808
files of the example zip (5.78 GB, members in no order), which is more than a job of 5 GB may fetch - measure such
a set glob by glob, or length class by length class. From the raw cache each header is a read of about 2 kB.

## Dividing a set: by name and by length, not by height and width

One canvas for a set whose sizes spread widely is mostly fill (94% for the example as one array). The remedy is
several arrays, each with a canvas close to its files. `png-zip-canvas-glob-i323` chooses an array's files by
height and width (`larger_than`, `oversize`); those are in each file's own header, so every open of every job
reads every header, which for the example is the whole zip. This snippet chooses files only by what the zip's
directory says of them:

- the **name** (`glob`): a magnification, a sieve fraction, a folder;
- the **length** of the PNG file in bytes (`min_bytes`, `max_bytes`; the member's uncompressed size). Among files
  of one kind a longer file is a larger picture: in the example the correlation of log length with log pixel
  count is 0.98 for the RGBA files and 0.94 for the palette files. Kinds that differ in bytes per pixel (RGBA and
  palette there: about 1.0 against 0.08) want separate globs, where the names tell them apart.

A chain of arrays with the same urls and glob, the first with `max_bytes` only, the next with `min_bytes` equal
to the previous `max_bytes`, the last with `min_bytes` only, holds every file exactly once; the `count`s add up
to the files the glob matches. A length says nothing certain about one file's size, so each class's canvas is
measured (below), and a file that does not fit it raises when read.

## Choosing params

- `glob`: leave it out once; the error lists the folders. Anchor it at the folder.
- `canvas`: leave it out once. The error starts with the answer:

  ```
  params.canvas is missing ([height, width] of every plane). canvas: [4891, 4556] is the smallest that holds the
  41 files that params.glob 'particles/*_mf_*_morephi0_*.png' matches, and 55% of such an array would be fill;
  heights 1473 to 4891 (half up to 2897, 90% up to 4065, 99% up to 4891), widths 1391 to 4556 (half up to 3052,
  90% up to 4213, 99% up to 4556); 23 palette of 8 bits, 18 palette of 4 bits; the tallest is ... (4891x4213), the
  widest ... (4336x4556). ... By length: 100000 to under 200000 bytes: 1 file, canvas [1473, 1391], 0% fill;
  200000 to under 400000 bytes: 2 files, canvas [2323, 2802], 17% fill; 400000 to under 800000 bytes: 19 files,
  canvas [3651, 4340], 48% fill; ...
  ```

  If the fill is low, use that canvas. If not, bind one array per length class (joining classes with few files)
  with the canvas the error gives for it; a class made of several of the listed ones takes the largest height
  and the largest width among them.
- `min_bytes`, `max_bytes`, `count`: as above; `count` is what smoke's `shapes` or a wrong count's error reports.
- `transparent`: read a plane without it. A picture with transparency raises with what it holds:

  ```
  ...LAP-2-DB1_1_02_6_61_mf_5x_phi0phi1_LRJblmcb.png has transparent pixels (its tRNS chunk): of 2226x1779 pixels
  2564433 have alpha 0 and 1395621 an alpha of 1 to 254; under alpha 0 the file stores the colours (71, 112, 76)
  on 2564433. params.transparent says what the array holds: 'zero' ..., 'keep' ...
  ```

  `zero` where the colour under alpha 0 is not the sample's (an encoder's placeholder, as here) or differs between
  files; `keep` where the stored colour is the picture's background and is wanted.
- `fill`: 0, or the pictures' background value.

## Transparency

Alpha is the fourth sample of an RGB picture, or what a `tRNS` chunk gives each palette index (or one colour of
an RGB picture). It is never returned: the array has three channels. For each pixel:

- alpha 255: the stored colour;
- alpha 1 to 254 (a soft edge, or a nearly opaque body): the stored colour, as it is. Nothing is multiplied by
  alpha or blended with a background;
- alpha 0: 0 in R, G and B with `transparent: zero`, the stored colour with `transparent: keep`.

Without `transparent`, a picture that has any pixel of alpha under 255 raises at read, so that a binding states
the choice; pictures without transparency read the same whatever it says. The alpha values themselves (a mask of
the object in the example) are not available through this snippet.

## What the fill means

- The fill around a picture is not data, and it cannot be told from data by its value; a picture's extent can be
  recomputed from its height and width only.
- The harness draws crops anywhere on the canvas. A crop shows a picture, or a part of it, with fill where the
  picture is smaller than the canvas, and its intensity stretch includes the fill. A crop in which one value
  holds more than 95% of the pixels is dropped by the harness's content filter.
- The planes are independent pictures; position on the canvas says nothing about where a picture lay.

## Known limits

- The fill, above. Files cannot be chosen by height and width, only by name and length, so an array's canvas is
  set by its largest file and an odd file (few colours, hence short, but large) widens its class's canvas.
- With `canvas`, no file's kind or size is checked at open: a file that is no colour PNG, or one larger than the
  canvas, raises when it is read. The example's canvases were checked against all 11,808 headers.
- A palette picture is returned as the colours its file stores; one reduced to a few colours stays so.
- Each picture is decoded whole and each plane is a full canvas in memory (102 MB for 3 x 6877 x 4949); reading
  a z range stacks that many canvases.
- RGB without alpha, RGB with a `tRNS` colour, 1 bit palettes, palettes without `tRNS`, stored members, several
  urls, nested zips and a zip in the raw cache were exercised on synthetic data only; the example is deflated
  RGBA and palette (2, 4 and 8 bit) PNGs in one plain zip URL. Interlaced PNGs were not exercised at all: the
  decoder (libpng, through `imagecodecs`) reads them, and this snippet does nothing of its own for them.
- Every open reads the zip's directory through `zipfile`, once per array (from `io`'s blocks after the first).

## Example

`examples/figshare-28284980-volcashdb-ash-particle-images.yaml`: Figshare 28284980, `particles.zip` (5.78 GB),
11,808 PNG cut-outs of volcanic ash particles in one folder, in no order: 5,497 RGBA (Keyence VHX) and 6,311
palette PNGs with `tRNS` (Leica multi-focus; 4,968 of 4 bits, 1,342 of 8 bits, 1 of 2 bits), 186x186 to
6877x4949. Bound as 15 raws: the VHX files in seven length classes and the palette files by sieve fraction and
length, with canvases from 488x524 to 6877x4949 and 47% to 72% fill each, `transparent: zero` (the RGBA files
store (0, 0, 0) under alpha 0, the palette files (71, 112, 76)). Tested: `harness smoke` (15 arrays, 2,953,876
bytes); four real files - the RGBA sample `MAR-47-DB3_1_1_1_151_VHX_200_mesh60_LLbllcn.png` first, then the
palette files `LAP-2-DB1_1_02_6_61_..._LRJblmcb.png` (4 bits), `LAP-2-DB1_1_02_6_10_..._JJbllcf.png` (8 bits) and
`PIN-3-DB1_1_1_02_55_..._PG.png` (2 bits), all from one array - compared pixel for pixel, with `zero` and with
`keep`, against a PNG decoder that shares nothing with libpng (zlib and numpy); every member's header compared
with its array's canvas; `harness crop --n 4` (4 crops, 31 draws dropped by the content filter, 12 MB). The
example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit that
adds it); a binding written by the worker names a commit that contains the snippet.
