# png-bmp-zip-canvas-glob-krokicki-74

Reads a set of RGB images that **mix two formats under one file extension** and **differ in height and width**,
members of a zip, as one array: one image per z plane, R, G, B as the c axis (`zcyx`, `uint8`). Each file is an
8-bit RGB PNG or an uncompressed 24-bit Windows BMP, and the snippet tells them apart by the file's first bytes,
never by its name. It was written for a zip whose 3,000 members are all called `.bmp` while 480 of them are PNGs,
numbered in one sequence per folder, so that no glob can bind either format alone.

The other readers each cover part of this: `jpeg-bmp-tiles-glob` reads BMP and JPEG but not PNG, the PNG readers
(`image-tiles-glob-krokicki-9`, `jpeg-png-zip-rgb-glob`, `png-zip-canvas-instance-masks-krokicki-56`) refuse a BMP,
and all but the last require every file to have the first file's height and width.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). An image's pixels sit unchanged in the centre of its plane; the rest of the plane
is 0. See *What the fill means*.

- **URLs.** Each URL names one zip (`https://`, or `s3://` for a public bucket) and nothing inside it. Several
  URLs are concatenated in binding order; a zip named twice raises. A URL with a `::` part raises and says how to
  write it: the zip as the URL, the member pattern as `params.glob`. The pattern is a param so that the URL is
  the zip: `harness fetch` and `stage` fetch every binding URL, and one zip is one download, where a member glob
  is one request per image.
- **`glob`** picks the images inside each zip: an `fnmatch` pattern over member names (`*` also crosses `/`;
  spaces and parentheses in names are literal), every match one z plane, sorted by name **as strings** within a
  zip (`Normal_Sperm (1).bmp`, `Normal_Sperm (10).bmp`, `Normal_Sperm (100).bmp`, ..., not by number). Without
  it, or when nothing matches, open fails and lists the zip's folders with the number of files in each.
- **`canvas: [height, width]`** is the shape of every plane. An image of `h x w` occupies rows
  `(height - h) // 2` to `+ h` and columns `(width - w) // 2` to `+ w`; every other pixel is 0. An image taller
  or wider than the canvas raises, naming the file and its size: nothing is ever cropped. The first image is
  checked at open, the others when `read` reaches them. **Without it** open reads the header of every image the
  glob chooses and fails with their formats, the range of their heights and widths, and the smallest canvas that
  holds them all, naming the tallest and the widest file.
- **`count`** (optional) is the number of images the array must have; open fails on another number.
- **Files.** By the first bytes:
  - `\x89PNG`: an 8-bit RGB PNG (colour type 2), decoded by `imagecodecs.png_decode`. Grey, palette, alpha and
    16-bit PNGs are refused, naming the colour type and bit depth.
  - `BM`: an uncompressed 24-bit BMP (BITMAPINFOHEADER or a later header, `BI_RGB`), read by the snippet itself:
    the file's B, G, R bytes are reordered to R, G, B, the 4-byte row padding is dropped, and a file with a
    positive height (bottom row first, the usual kind) is turned so that row 0 is the top of the picture.
    Palette, 16/32-bit and RLE BMPs are refused, naming header size, bits per pixel and compression.
  - anything else raises `... is neither a PNG nor a BMP (starts ...)`.

  Values are the stored ones in both formats; nothing is converted or scaled.
- **Axes.** `zcyx`, c = R, G, B; `z` is there for one image too. The z axis is a stack of independent images in
  name order, not depth.
- **Access.** `plane`: a file is read and decoded whole whatever the region (a zip member is inflated and its
  CRC checked as a whole; the images this was written for are under 200 KB). The last plane built is kept, so
  the three c planes and all the patches of one image cost one decoding. The zip is read by range: its directory
  at open, each image's bytes when `read` asks (in `io`'s 1 MiB blocks). A server without Range raises
  `NeedsFetch` and the whole zip is staged with `io.fetch` at open. `open_array` reads every bound zip's directory
  and decodes the first image.
- **dtype.** `uint8`. **Voxel size:** `None`. A BMP's pixels per metre and a PNG's `pHYs` are print sizes, and
  the files this was written for state neither (BMP fields 0, no `pHYs` chunk).

## What the fill means

- The 0 around an image is not data. An image may hold real 0 pixels too, so the fill cannot be told from data
  by its value; an image's extent follows from its height and width only (its file's header).
- The harness draws crops anywhere on the canvas, one c plane at a time. A crop shows an image, or most of it,
  with black around it, and its intensity stretch includes the fill. In a set with a bright background (the
  example) the fill is a black frame that the photographs do not have.
- Keep the canvas tight: the largest height and the largest width among the array's images, no more, which is
  what the error of a binding without `canvas` names. One large image makes every other plane of the array
  mostly fill. The glob is the only way to split a set.
- The planes are independent images. z is the order of the member names, and position on the canvas says nothing
  about where a crop lay in the photograph it was cut from.

## Choosing params

No param needs another tool; each is chosen from this snippet's own errors.

- `glob`: bind with the zip URL and no params. The error lists the zip's folders and their file counts. Use one
  folder per array where the folder means something (a class, a split), anchored at the folder
  (`SMIDS/Normal_Sperm/*.bmp`).
- `canvas`: bind with `glob` and no `canvas`. The error gives the smallest canvas that holds every image, e.g.
  `the images chosen, 1021 (842 BMP, 179 PNG), are 107 to 250 pixels high and 144 to 259 wide, so the smallest
  canvas that holds them all is [250, 259] (the tallest is ..., the widest is ...)`. Measuring reads the start of
  every chosen member, which for small images comes to the zip's size in network bytes once (`io` caches by
  1 MiB block).
- `count`: the number of files the record's listing gives for the folder, where the listing is complete.

## Known limits

- The fill, above. A set whose images share one shape and one format belongs to a reader that adds nothing.
- Only the two kinds of file named above. A set with grey or palette images, alpha, 16 bits, or JPEGs under the
  same names needs another snippet; the error names the first file that does not fit and what it is.
- The canvas and the format of each file are checked at `read`, image by image, not at `open` (except for the
  first image; a binding without `canvas` checks every file's header once).
- Each image is decoded whole and each plane is a full canvas in memory; reading a z range stacks that many
  canvases (`3 x height x width` bytes each).
- Read by range, an image costs the 1 MiB blocks it lies in, so a small crop costs up to 2 MiB of the job's byte
  cap; reading every plane costs the zip's size.
- Name order is string order, so plane k is not image number k.
- No labels: this snippet reads images only. A class given by the folder name (the example) has no
  representation in the binding format; one array per folder keeps the classes apart.
- Top-down BMPs, BMPs with a longer header, several zips in one array and a server without Range were exercised
  on synthetic data only; the example's BMPs are all bottom-up with a 40-byte header, in one zip on S3.

## Example

`examples/mendeley-6xvdhc9fyb-smids-sperm-morphology.yaml`: the Sperm Morphology Image Data Set (SMIDS),
`SMIDS.zip` (94.2 MB) on the S3 bucket behind the Mendeley Data download: 3,000 RGB crops of stained human semen
smears in three class folders, every member named `.bmp`. By their first bytes 2,520 are 24-bit bottom-up BMPs
and 480 are 8-bit RGB PNGs; the crops are 80 to 264 pixels high and 122 to 259 wide, and most have a size of
their own (672 to 839 distinct sizes per folder). Bound as three raws, one per folder: Normal_Sperm `(1021, 3, 250, 259)`,
Abnormal_Sperm `(1005, 3, 264, 258)` and Non-Sperm `(974, 3, 262, 253)`, each canvas the one the snippet's own
error named.

Tested: `harness smoke` ok (below); all 3,000 planes read through the snippet from S3 and compared with a
separate decoding of the downloaded zip by other decoders (`pypng` for the PNGs, `imagecodecs.bmp_decode` for the
BMPs): every plane holds its file's pixels at the stated place and 0 elsewhere, and every member is in exactly
one array. Plane 0 of Normal_Sperm is the PNG `Normal_Sperm (1).bmp` (165x155, values 12 to 240) and plane 1 the
BMP `Normal_Sperm (10).bmp` (166x170, 28 to 233), as the record's samples say. 55% to 58% of an array is fill.
`harness crop --n 8` made 8 of 8 crops, none rejected for content. `harness verify` found one fault in them,
`crop.json has no licence`, because the issue's record excerpt has no licence field; it passed 4 of 4 crops of a
second run whose copy of the record carried a placeholder licence.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
