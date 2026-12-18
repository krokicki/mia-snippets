# png-tiff-zip-deflate64-glob-i927

Reads images that are members of a zip, chosen by a glob over the member names, as one array: **one image per z
plane**, sorted by member name. It is for zips whose members are compressed with **Deflate64** (zip method 9),
which 7-Zip and the Windows Explorer write for large archives. Python's `zipfile` reads the directory of such a
zip and refuses its members (`NotImplementedError: That compression method is not supported`), `io.open` and
`io.fetch` of a `<zip>::<member>` refuse them too, and no library on the allowlist inflates Deflate64, so the
PNG-in-zip snippets before this one stop at open. This one inflates the members itself.

A member is read as what its **first bytes** say it is, a PNG or a TIFF, not as what its name ends in.

Written for Zenodo record 11656716 (issue #927): `InfectionInspection.zip`, 49,061 single-cell images
`ID0.png` ... `ID49060.png` beside a 1.6 GB `1_Metadata.csv`, every member Deflate64. About three in four of
the `.png` members are not PNGs: they are uncompressed RGB TIFFs written by tifffile (196,880 bytes each,
`II*\0` first), of the same 256 x 256 8-bit RGB pixels as the PNGs among them. A PNG reader fails on the
second plane it tries; this snippet reads both.

- **URLs.** Each URL names one zip that holds images: a plain `<zip url>`, or `<outer zip url>::<inner zip
  member>` for a zip nested in another (the inner zip stored or Deflate in the outer one). Several URLs are
  concatenated in binding order; a zip named twice raises, and so does a URL whose member part is a pattern.
- **`glob`** (required) picks the images inside each zip: an `fnmatchcase` pattern over member names (`*` also
  crosses `/`). Matches are sorted by name within a zip, **as strings**: `ID0.png`, `ID1.png`, `ID10.png`,
  `ID100.png`, ..., so plane k is the k-th name in that order, not the file numbered k. The pattern is a param
  and not a `::<glob>` part of the URL because the harness's own member reading refuses method 9; the URL is the
  zip, which also makes one zip one download for `harness fetch`. Names are as `zipfile` decodes them (cp437
  unless flagged UTF-8).
- **Members.** Stored (method 0), Deflate (8, inflated by zlib) and Deflate64 (9, inflated by the snippet's own
  `_inflate`), mixed freely in one zip. Every member read is checked against the size and CRC-32 that the zip's
  directory states for it; a mismatch raises. Other methods and encrypted members raise, naming the method.
- **Files.** A member that starts with the PNG signature is decoded as a PNG (imagecodecs), one that starts
  with a TIFF header (`II*`, `MM`, classic or BigTIFF) as a TIFF of one page (tifffile: any compression and
  strip or tile layout it reads, samples interleaved or in planes); anything else raises with its first bytes.
  Read are 8- and 16-bit unsigned grey and RGB images. The first file (by name) decides the array's height,
  width, dtype and whether it has a c axis, and a PNG and a TIFF of that kind may follow each other. A file of
  another size, bit depth or colour raises when it is read, naming both; nothing is padded, cropped or
  converted (`png-zip-canvas-glob-i323` pads files of differing size, but not from Deflate64 members).
  Palette, 1/2/4-bit, grey+alpha and RGBA PNGs, and TIFFs that are palette, min-is-white, signed, float, of
  extra samples or of several pages raise, stating what the file is, and so does a PNG whose `tRNS` chunk
  makes the decoder add an alpha sample: this snippet does not choose what to do with transparency or a
  palette.
- **Axes.** `zyx` for grey files; `zcyx` for RGB files, the samples as c in file order (R, G, B). `z` is there
  for one image too. The z axis is a stack of independent images in name order, not depth.
- **dtype.** `uint8` or `uint16`, the file's bit depth. **Voxel size:** `None`; a PNG's `pHYs` chunk and a
  TIFF's resolution tags are not read (the example's TIFFs state 1 pixel per unit, no unit).
- **Access.** `plane`: an image is inflated and decoded whole whatever the region; the last plane decoded is
  kept, so its c planes cost one decode.

## What is read, and when

`open_array` reads each zip's directory through `zipfile` (which parses it whatever the methods, Zip64 too) and
the first image's member, inflated for its header (a PNG's IHDR chunk, a TIFF's first page's tags); its bytes are
kept for the first read, and no pixels are
decoded. `read` takes a member's local header and its compressed bytes from the zip by range (`io.open`, in
`io`'s 1 MiB blocks), inflates them and decodes the image. A server that ignores Range, or an inner zip that is
Deflate in its outer zip, gets the zip staged whole with `io.fetch`.

For the example: 3,849,580 bytes at open (the 2.8 MB directory of 49,062 members and the block that holds
`ID0.png`), then at most two 1 MiB blocks per plane, since a member is 1.6 to 34.6 KB in the zip. The Deflate64
inflater is pure Python: about 4 ms for a 196,880-byte TIFF member here and 3 ms for a PNG member (which
Deflate64 hardly shrinks), CRC-32 included.

A member is held whole in memory, compressed and inflated, and none over 64 MiB is read: a glob that matches
such a member (the example's 1.6 GB CSV) raises with its size instead of inflating it.

## Errors, and choosing `glob`

`glob` is the only param, and the zip's member names are all that it is chosen from: `harness list <zip url>`
prints them, and a glob that matches nothing says what the zip holds:

```
no member of <zip url> matches params.glob 'images/*.png'; it holds 49062 files (49061 .png, 1 .csv), the first
of them ['1_Metadata.csv', 'ID0.png', 'ID1.png', 'ID10.png', 'ID100.png']
```

Choose a pattern that takes the images and leaves out everything else (tables, sidecars such as
`__MACOSX/._x.png`): a match that is neither format raises, `<zip url>::<member> is neither a PNG nor a TIFF (starts
b'...')`.
The other errors state what the file is:

```
<zip url>::a/x.png is a 64x64 (height x width) 8-bit RGBA PNG; this snippet reads 8- and 16-bit grey and RGB only, ...
<zip url>::ID7.png is a 32x64 (height x width) 8-bit RGB TIFF, but the first file, <zip url>::ID0.png, is a
64x64 (height x width) 8-bit RGB PNG; all files of one array must agree in size, bit depth and colour ...
<zip url>::f/x.tif is a 64x64 (height x width) float32 grey TIFF; this snippet reads 8- and 16-bit grey ...
<zip url>::ID7.png: 196880 bytes with CRC-32 0badf00d after Deflate64, but the zip's directory states ...
```

## Known limits

- Every file of an array must have the first file's height, width, bit depth and colour. Only the first is
  checked at open; the others when they are read. Which members are PNGs and which TIFFs is likewise known only
  as they are read.
- A TIFF member is one page: no stacks, no pyramids, no OME or ImageJ metadata.
- Planes are in string order of the member names (`ID10.png` before `ID2.png`); the snippet does not sort by
  the numbers in them.
- One member is inflated per plane, in pure Python for Deflate64: fine for members of kilobytes, slow for
  megabytes (about 0.2 s per MB of data that hardly compresses, as measured on the example's PNGs), and
  nothing over 64 MiB.
- Read by range, an image costs the 1 MiB blocks it lies in; open reads the zip's directory once per array.
- Image-level annotations (the example's classification tables, keyed by the number in the file name) have no
  representation here: the snippet gives pixels only.
- 16-bit and grey files, compressed, tiled, planar, big-endian and BigTIFF members, Deflate and stored
  members, several urls, nested zips and a server without Range were exercised on synthetic zips only (their
  Deflate64 members written by a test encoder: stored, fixed and
  dynamic blocks, matches longer than 258 and further back than 32,768). The example is 8-bit RGB PNGs and
  uncompressed 8-bit RGB TIFFs, all Deflate64, in one plain zip URL.

## Example

`examples/zenodo-11656716-infection-inspection-ecoli-cipro.yaml`: Zenodo record 11656716,
`InfectionInspection.zip` (733,658,476 B): `1_Metadata.csv` and 49,061 members `ID0.png` ... `ID49060.png`, all
Deflate64 (629,296,804 B in the zip, 7,638,459,802 B inflated). 37,987 of them are 196,880 bytes, the size of
tifffile's uncompressed 256 x 256 x 3 TIFF (272 bytes of header and tags, then 196,608 of pixels); the other
11,074 are 2,244 bytes and up. The array is `zcyx` 49061 x 3 x 256 x 256 `uint8`: the files say 256 x 256 8-bit
RGB, where the record (from the dataset's README) says 64 x 64. `harness smoke` reads
it (`ok`, 3,849,580 bytes) and `harness crop --n 4` wrote four crops (12,238,188 bytes). Besides, 63 planes
spread evenly through the name order (about every 831st, from `ID0.png` to `ID9999.png`, and the smallest
and the largest members in the zip) were read through the snippet from zenodo.org, each member's size
and CRC-32 as the directory states: 14 PNGs and 49 TIFFs, every 196,880-byte member a TIFF and every other
a PNG, all 256 x 256 8-bit RGB. R and G hold signal in each of them and B is 0 everywhere (the record names two
stains and not their channels). The members were not all read, so a file of another kind among the 49,061
would show as an error of the read that meets it. The example binding's `snippets_commit` is the commit before
this snippet's own (a binding can't name the commit that adds it); a binding written by the worker names a
commit that contains the snippet.
