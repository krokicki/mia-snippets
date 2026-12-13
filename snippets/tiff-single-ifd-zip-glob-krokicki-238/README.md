# tiff-single-ifd-zip-glob-krokicki-238

Reads a set of TIFF files that each hold one image in one IFD, and presents it as one array: one file per z
plane, or no z axis for a single file. The files are zip members or files of an HTTP directory chosen by glob, or
plain URLs.

## Why it exists

Every TIFF reader in this repository hands the file to `tifffile.TiffFile`, and that call fails on the images of
`bbbc019-collective-cell-migration-bf`'s Init and Scatter sets, and on one file of its SN15 set, with a bare
`IndexError: index out of range`.

Those files were saved by an early Zeiss confocal program. Their one IFD says so (`Make 'Carl Zeiss, Oberkochen,
Germany'`, `Model 'Laser Scan Microscope'`, `Software 'ZIF 1.81 MAR-93'`) and carries a 432-byte private tag,
34412. Later Zeiss software used the same tag number for `CZ_LSMINFO`, and tifffile takes it as proof of an LSM 5
file, in which every image is followed by a thumbnail IFD: while it opens the file it looks at the second IFD
(`pages[1]`), and these files have none. Apart from the tag they are baseline TIFF: uncompressed, 8 bit, one
strip per plane, either one sample per pixel or three stored as separate planes (`PlanarConfiguration 2`).

The snippet therefore reads the IFDs itself, before tifffile sees the file. It counts them, and it opens the
file with `is_lsm=False`, which tells tifffile to read it as the plain TIFF it is: a file of one IFD has no
thumbnails for the LSM code to skip. tifffile still decodes the pixels, from the one IFD, so an ordinary
one-image TIFF reads here as well. Every error names what the file holds, from the snippet's own reading of the
tags, including the case where tifffile raises:

```
<url>: tifffile could not read this file (ValueError: failed to read 3145728 bytes, got 999286). It holds 1 IFD;
IFD 0: ImageWidth 1024, ImageLength 1024, BitsPerSample 8,8,8, Compression 1, PhotometricInterpretation 2,
SamplesPerPixel 3, PlanarConfiguration 2, Make 'Carl Zeiss, Oberkochen, Germany', Model 'Laser Scan Microscope',
Software 'ZIF 1.81 MAR-93', other tags 254, 273, 279, 34412 (the Zeiss LSM block)
```

## What it reads

- **URLs.** Each URL is a plain file, a zip member `<zip url>::<member>`, a zip member glob
  `<zip url>::<pattern>` or a glob over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax: `*`,
  `?`, `[...]`; `*` also crosses `/`). A glob is expanded with `io.expand` and sorted by name; several URLs are
  concatenated in binding order, and a file named twice raises. A pattern that matches nothing raises (from
  `io.expand`). Start a pattern at the image folder (`Init/images/*.tif`, not `*.tif`): a zip made on a Mac
  also holds `__MACOSX/<folder>/._<name>.tif`, an AppleDouble file that is not a TIFF, and reading one raises an
  error that says so.
- **Files.** Classic TIFF or BigTIFF, either byte order, with exactly one IFD and one image in it, whose
  tifffile axes are `YX`, `YXS` or `SYX`. Any compression tifffile decodes, strips or tiles. A file with several
  IFDs (a stack, a pyramid, an LSM 5 file with thumbnails) raises and lists its first IFDs; so does a file whose
  ImageJ or tifffile metadata says that several images lie behind its one IFD.
- **Axes.** A file with one sample per pixel is `zyx`. A file with several is `zcyx`, `c` in the file's sample
  order, whether the samples are interleaved (`PlanarConfiguration 1`) or stored as separate planes (2). With
  one file the `z` axis is dropped (`yx`, `cyx`), as `image-tiles-glob-krokicki-9` does. `z` is a file index,
  not a depth.
- **Pairing.** Two arrays bound with globs over sibling folders (`images/*.tif`, `manual/*_manual.png`) pair
  plane for plane when both folders hold the same stems and sort alike. The snippet cannot check that across
  arrays, so the binding's `reasons` must say why the names pair. To leave a file out, write the glob so that
  it does not match it (`a[134]*.tif`), with the same pattern for the array it pairs with.
- **Values** are the stored samples as tifffile decodes them, unchanged; `MinIsWhite` is not inverted and a
  palette image gives its indices. A 1-bit image gives its stored 0/1 as `uint8`.
- **Every file of one array must have the first file's shape and dtype**; one that differs raises at `read`
  and names both files.
- **Access.** `plane`: one file is one z plane, and any region of it costs the whole file. A stored member or a
  Range-capable plain URL is read through `io.open`; a deflated member (or a server ignoring Range) raises
  `NeedsFetch` and is staged with `io.fetch`. `open_array` fetches the first file and reads its header, without
  decoding it; the other files are fetched when `read` asks for them. The last decoded file is kept, so the
  `c` planes of one file are decoded once.
- **Voxel size:** `None`. TIFF resolution tags describe print size, and the Zeiss block is not read (below).

## Params

- **`sample`** (optional, an integer from 0): the one sample that is returned from files with several samples
  per pixel; the array then has no `c` axis. It is for files whose samples are unlike channels of which one is
  the image wanted, which is what an early Zeiss file's three samples are: in the Init set, sample 0 is a
  fluorescence channel, sample 1 the transmitted-light image and sample 2 empty.

  How it is chosen, without any other tool: bind the files without `sample` and the array reads as `zcyx`,
  whose `c` size is the number of samples. A number the file does not have raises an error that lists every
  sample with its value range and mean (the file is decoded once for it):

  ```
  ...Init/images/a020.tif: params.sample 3 does not fit: the file has 3 samples, 0 to 2 (sample 0: values
  5..255, mean 21.2; sample 1: values 0..255, mean 44.6; sample 2: values 0..0, mean 0.0). It holds 1 IFD; ...
  ```

  `harness describe --binding` on the array bound without `sample` measures the same thing on the middle
  file: minimum, percentiles and maximum per `c` plane. Which sample is the image the record describes is
  then a judgement on the pixels; the binding's `reasons` say why. On a
  file with one sample per pixel `sample` raises ("nothing to choose from"), so it is not set on such an array.
  The first file is checked at `open_array`, the others at `read`.

  `sample` does not check that the samples left out equal the one returned. For a grey image saved as RGB,
  where that matters, `image-tiles-glob-krokicki-9` has `samples: grey`, which does check; it reads ordinary
  TIFFs only.

## Known limits

- The Zeiss block (tag 34412) is not read. Its layout in this early version is not the documented `CZ_LSMINFO`
  (it begins `4C 49 03 00`, where the block tifffile parses begins `4C 49 00 03` or `4C 49 00 04`), so pixel
  sizes and channel names are not taken from it, and nothing read here says which sample is which channel.
- `open_array` cannot tell that a later file differs from the first, or is not a TIFF: that shows at `read` of
  its plane. `harness smoke` reads plane 0 only; `harness describe --binding ... --planes N` reads N planes, and
  only a read of every plane shows them all. This is how the one Zeiss file among the 52 of the SN15 set passed
  smoke with a reader that cannot open it.
- Each file is read whole into memory and decoded whole, so this is for tiles, not for large images. No pyramid
  levels, no stacks.
- A crop holds one `c` plane, so a file read without `sample` yields single-sample crops, an empty sample's
  among them.
- JPEG and PNG files are not read: a set that mixes them with TIFFs is for `image-tiles-glob-krokicki-9`, as
  long as none of its TIFFs is a Zeiss file of this kind.
- Over HTTP each deflated zip member costs its own requests, made lazily per plane.

## Example

`examples/bbbc019-collective-cell-migration-bf.yaml`: BBBC019, eight zips of wound-healing and scatter-assay
images with manual foreground masks. This snippet reads the seven raws that hold only TIFFs: MDCK (14 files,
PackBits, `zyx` 14x1024x1024), SN15 DIC (52 files, one of them a Zeiss file, 52x1024x1024), SN15 `2?_00` (2 RGB
files, `zcyx` 2x3x1024x1031), Microfluidic (13x1024x1024), HEK293 (12x512x512), Init (22 Zeiss files of three
separate samples, read with `sample: 1` as 22x1024x1024) and Scatter (5 Zeiss files, 5x512x512). The three raws
that hold JPEGs are read by `image-tiles-glob-krokicki-9` and the 1-bit PNG masks by
`png-zip-staged-glob-krokicki-20`.

What was checked while the snippet was written, through the harness `io` against the Broad server:

- Every plane of the seven raws was read. On the 92 ordinary TIFFs among them (and the 6 of the Melanoma set)
  the array is the one `image-tiles-glob-krokicki-9` gives: same axes, shape, dtype and values on every plane.
  That snippet raises `IndexError` on plane 32 of the SN15 DIC set (`DIC_SN_15_L2_Sum15.tif`) and on every file
  of Init and Scatter.
- Init and Scatter against their masks, every plane: the image is 2.5 to 6.8 times as textured (mean absolute
  gradient) inside its mask as outside it, and 0.9 to 1.3 times with the mask transposed, so rows are y and
  columns x. In crop previews the mask outlines lie on the edge of the cell sheet.
- One pair of the source is wrong and is left out of the binding: `Scatter/manual/a9b_manual.png` decodes to
  the same pixels as `a4b_manual.png` and does not fit `a9b.tif`, which is another field.
- `harness smoke` passes on the binding, and `harness crop --n 40` followed by `harness verify` passed on all 40
  crops, 7 of them from Init. For `verify` the record was given a stand-in licence: the Record block of the issue
  carries none, and `verify` requires one.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
