# png-rgb-7z-canvas-glob-i960

Reads a set of 8 bit RGB PNG images (colour type 2) that **differ in height and width**, members of a **7z
archive**, as one array: one image per z plane, its R, G and B samples as c (`zcyx`, `uint8`). It was written for
single-object crops cut to about the size of each object (26 to 81 pixels a side in the example), published as
one solid `.7z` with a folder per class.

It joins what three snippets do, none of which reads such a set: `image-tiles-7z-glob-i117` reads colour PNGs of
a 7z but needs every member to have the first member's shape, `jpeg-7z-grey-canvas-glob-krokicki-112` puts images
of differing size from a 7z on a canvas but reads grey JPEGs, and `tiff-7z-canvas-glob-krokicki-122` does so for
TIFFs. The 7z container is parsed as the second does, and the canvas, its params and its errors are that
snippet's too. Unlike it, what is unpacked is kept per archive and not per glob, so one array per folder of a
solid archive costs one pass over the archive, not one per folder.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). An image's pixels sit unchanged in the centre of its plane; the rest of the
plane is `params.fill` (0 unless given) in all three channels. Nothing is cropped or resampled. Images that all
have one size need no canvas and get no fill.

## What it reads

- **URLs.** Each URL is the plain URL of one 7z archive. Several are concatenated in binding order; an archive
  named twice raises. A `<url>::<member>` URL is refused: that form is a zip member's address, which the harness
  looks up in a zip directory. The image pattern is `params.members`.
- **The 7z container** is parsed here, over the standard library's `lzma` (no `py7zr`): the signature header, the
  header (plain or packed, as 7-Zip writes it), folders, the streams packed in each folder with their sizes and
  CRC32s, and the file names. Directories and empty files have no bytes and are not members. A folder is unpacked
  when it has one coder, **Copy, LZMA or LZMA2**; a chosen member in any other folder (a BCJ or Delta filter
  chain, PPMd, BZip2, Deflate, AES encryption) raises at open with the codec ids. Folders the glob does not touch
  may be anything. Every PNG member unpacked is checked against the archive's CRC32.
- **Images** (`members`). Members whose full name matches, sorted by name as strings. Each must be a PNG of
  colour type 2 (RGB) with 8 bits a sample, which its IHDR chunk says. A member that is not a PNG makes open fail,
  naming it and its first bytes. PNGs of another kind (grey, palette, grey or RGB with alpha, 16 bit) make open
  fail with the number of each kind among the glob's files and the first file of each, so that a glob without
  them can be written; this snippet reads none of them.
- **Samples as stored.** R, G and B are the file's samples: no gamma, colour profile or background is applied.
  A `tRNS` chunk (one colour named as transparent) is ignored. Interlaced (Adam7) files are read; libpng prints
  a warning for each on stderr.
- **Array.** Axes `zcyx`; c is R, G, B, and `z` is there for one image too. It is a stack of independent images
  in name order, not depth. dtype `uint8`. `access` is `plane`. Voxel size `None`: a PNG's `pHYs` chunk, where
  there is one, is a print density.

## What it costs

A 7z folder is one compressed stream that can only be unpacked from its first byte, and a *solid* archive is one
folder for every member, so nothing can be read by range, and a PNG's size is in the file only.

- `open_array` stages the archive whole with `io.fetch` (once per job), then unpacks the folders that hold
  chosen images forward, as far as the last image its glob chooses. On the way it reads the IHDR chunk of every
  image the glob chooses (width, height, bit depth and colour type; nothing is decoded)
  and **keeps the stored bytes, the encoded PNGs, of every PNG member it passes in memory**, 1 GiB at most for
  an archive. A member that is not a PNG is passed without being held.
- That pass is shared by **every array of the process over the archive**, whatever its glob: the next array finds
  its images in memory, or the pass goes on from where it stopped. The example's eight arrays, one per folder of
  a solid archive (203 MB, 203 MB unpacked, 62,577 PNGs), open in 7 s together, one pass, and the process then
  holds 0.4 GB.
- `read` decodes the files of the planes it is asked for, from the kept bytes, whatever order they are asked in.
  The images last decoded are kept (256 MiB), so the three channels of a plane, or of a box of planes, asked for
  one after another cost one decoding each. A region that lies on the fill reads nothing. Only where an
  archive's PNGs pass 1 GiB are some dropped (those no array has chosen first, then the oldest), and a plane
  that was dropped unpacks its folder again from the start.

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them); no other tool has to read
the archive.

- `members`: the images of one array, anchored at their folder (`dataset/Cliviaminiata/*.png`; `fnmatch` syntax,
  case-sensitive, `*` also crosses `/`). Without it, or when it matches nothing, the error lists the archive's
  folders, each with its number of files and its first file; where an archive has more than 30 folders, the
  deepest are counted into their parents. For the example: `dataset/Actinidiadeliciosa/ (10312 files, e.g.
  dataset/Actinidiadeliciosa/Actnidiadeliciosa00001.png), dataset/Cliviaminiata/ (2107 files, e.g. ...), ...`.
  A glob per folder keeps classes that folders give apart, at no further pass.
- `canvas`: bind without it once. Where the images have one size, open succeeds and the planes are theirs.
  Where they differ, the error states the sizes, for the example's first folder: `the 10312 images are 29 to 41
  pixels high and 28 to 41 wide (height x width; 9619 are 41x41, the most common size; 1 fit 32x32, 10312 fit
  64x64); the tallest is dataset/Actinidiadeliciosa/Actnidiadeliciosa00002.png (41x41), the widest
  dataset/Actinidiadeliciosa/Actnidiadeliciosa00001.png (39x41); the smallest canvas that holds them all is
  canvas: [41, 41]`. A canvas smaller than the largest image gives the same statement and names one image that
  does not fit.
  - Where that canvas holds every image without most of every plane being fill, give it.
  - Where a few images are far larger than the rest, it makes every other plane almost entirely fill, and most
    crops drawn on it are empty and fail the harness's content filter. Bind size classes instead: one array with
    `canvas: [64, 64], skip_larger: true`, the next with `canvas: [128, 128], skip_fitting: [64, 64],
    skip_larger: true`, and so on, each class leaving out what the class before it holds. A class need not be
    square. For the last class leave out `canvas` once more: with `skip_fitting` the error states the sizes of
    the images that are left, and the smallest canvas that holds them. An array whose canvas is no larger than
    the crop size is cropped whole, one image per crop.
- `skip_larger`, `skip_fitting`: as above. Say in the binding which array holds the images one leaves out.
- `fill`: 0 unless the images have one uniform background value, which the plane then continues (0 for
  fluorescence on black, 255 for objects on white). One value for the three channels.
- `count`: the number of planes, from a first open (smoke's `shapes`), so a changed archive fails at open instead
  of shifting z.

## What the fill means

- The fill is not data. An image may hold the fill value too, so it cannot be told from data by its value; an
  image's extent on its plane follows from its height and width only (rows `(H - h) // 2` to `+ h`, columns
  `(W - w) // 2` to `+ w`).
- The harness draws crops anywhere on the canvas. A crop shows an image, or a part of it, with the fill around
  it, and its intensity stretch includes the fill. A crop that lies entirely on fill is constant and the
  harness's content filter drops it.
- The planes are independent images. z is the order of the member names, and position on the canvas says nothing
  about where an object lay in the picture it was cut from.

## Known limits

- The whole archive is fetched before anything is read, so a job's byte cap must cover it, and open unpacks all
  of it up to the last chosen image: seconds per 100 MB, and the PNGs' encoded bytes in memory. An archive whose
  PNGs pass 1 GiB still reads, but planes dropped from memory cost a new pass over their folder each.
- What open keeps is held for the life of the process (per staged file), also after an open that failed on its
  params, so that the next array does not unpack again.
- RGB of 8 bits only, no labels. Grey, palette, alpha and 16 bit PNGs are refused, not converted. A class given
  by a folder name has no representation in the binding format other than one array per folder.
- `fill` is one value, so a coloured background cannot be continued.
- The size classes are rectangles given by the binding, each leaving out one smaller rectangle; images no class
  holds are in no array.
- One archive per file: no multi-volume archives (`.7z.001`), no archive whose header keeps its folders or names
  in an external stream, no encrypted header. liblzma takes LZMA streams with `lc + lp <= 4` only (7-Zip's own
  settings are within that).
- A solid LZMA2 archive with a packed header and non-interlaced RGB PNGs with no chunks but IHDR, IDAT and IEND
  are the example's. Archives of several folders, Copy and LZMA folders, members out of name order, several
  archives in one array, `fill`, `skip_larger`, `skip_fitting`, the 1 GiB limit, interlaced files, `tRNS`,
  damaged archives and the error paths for other files were exercised on synthetic archives only (written by a
  test script, since the environment has no 7z tool; PNGs written by pypng).

## Example

`examples/figshare-12758750-fdapi-pollen-fluorescence.yaml`: figshare 12758750, the FDAPI pollen image dataset,
`dataset.7z` (202,648,797 bytes): one cropped pollen grain per PNG, labelled with FDA (green) and PI (red) and
imaged by epifluorescence with a colour camera, sorted into one folder per species.

Measured on all files:

- **The archive** is solid: one LZMA2 folder (dictionary property 0x1e) of 203,347,631 bytes, its header packed.
  It holds 62,577 members with bytes, all PNGs, as `dataset/<species>/<species><number>.png` in 8 folders, in
  name order in the stream. All CRC32s pass. The members of `dataset/Actinidiadeliciosa/` are spelt
  `Actnidiadeliciosa…`, and the folder of *Olea europaea* is spelt `Oleaeuropea`.
- **The PNGs** are all colour type 2, 8 bit, non-interlaced, 1,234 to 9,584 bytes, with IHDR, IDAT and IEND
  chunks only (no `pHYs`).
- **Sizes** differ within every folder (30 to 69 distinct sizes each). In each folder most images have one
  square size, which is also the largest height and the largest width there; the others are smaller on one or
  both sides:

| raw | folder | images | canvas | of that size | smaller | of the array that is fill |
|---|---|---|---|---|---|---|
| 0 | `Actinidiadeliciosa` | 10,312 | 41x41 | 9,619 | 693 (from 29 high, 28 wide) | 0.82% |
| 1 | `Cliviaminiata` | 2,107 | 81x81 | 1,837 | 270 (from 50, 54) | 1.59% |
| 2 | `Corylusavellana` | 19,563 | 51x51 | 17,879 | 1,684 (from 34, 34) | 1.14% |
| 3 | `Magnoliastellata` | 3,055 | 51x51 | 2,800 | 255 (from 36, 37) | 1.02% |
| 4 | `Malusdomestica` | 5,504 | 61x61 | 4,843 | 661 (from 37, 39) | 1.85% |
| 5 | `Oleaeuropea` | 6,567 | 41x41 | 6,185 | 382 (from 27, 28) | 0.71% |
| 6 | `Quercussuber` | 8,372 | 59x59 | 7,486 | 886 (from 38, 35) | 1.49% |
| 7 | `Solanumlycopersicum` | 7,097 | 41x41 | 6,678 | 419 (from 28, 26) | 0.71% |

Bound as eight raws, one per folder, each on the smallest canvas that holds its folder, every image in exactly
one array; 5,250 of the 62,577 planes have fill, 1.23% of all pixels.

All 62,577 planes were read through the snippet (loaded by the harness loader, the archive's 203 MB fetched by
the harness from `ndownloader.figshare.com`, which redirects to the R2 host), each array as one box of all its
planes and every 97th plane again channel by channel, and compared with a separate decoding: the archive
unpacked by `jpeg-7z-grey-canvas-glob-krokicki-112`'s reader and each PNG decoded by pypng. Every plane holds its
file's pixels at the stated place and 0 elsewhere. Plane 0 of raw 0 is
`dataset/Actinidiadeliciosa/Actnidiadeliciosa00001.png` (39x41, rows 1 to 39 of its plane) and plane 5156, read
after it, is `Actnidiadeliciosa05157.png` (41x41), the member the issue's reader failed on.

`harness smoke` passes with no warnings:

```
{"ok": true, "shapes": {"raw": [[10312, 3, 41, 41], [2107, 3, 81, 81], [19563, 3, 51, 51], [3055, 3, 51, 51],
 [5504, 3, 61, 61], [6567, 3, 41, 41], [8372, 3, 59, 59], [7097, 3, 41, 41]], "labels": []}, "warnings": [],
 "errors": [], "bytes_fetched": 202648797}
```

`harness describe --binding ... --planes 9`, which failed on three folders with the issue's reader, is `ok` on
all eight. `harness crop --n 4` made 4 of 4 crops with each of three seeds (0 to 4 draws rejected for content, 9
for overlap), each a whole plane of 41 to 59 pixels, one grain. `harness verify` passes on them once the record
has a licence: the issue's Record block carries none, and with it verify's only error is `crop.json has no
licence` on every crop.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
