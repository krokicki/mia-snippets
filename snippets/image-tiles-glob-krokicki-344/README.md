# image-tiles-glob-krokicki-344

Reads a set of one-image files, PNG, JPEG or one-image TIFF, and presents it as one array: one file per z
plane, or no z axis for a single file. Supersedes `image-tiles-glob-krokicki-9`. It keeps that snippet's two
params (`samples`, `dtype`) with the same meaning, presents the same array as that snippet for every file it
reads (axes, shape, dtype, voxel size, access, values) and raises where it raises, with one exception: it also
reads this kind of file, which that snippet refuses.

- **An Olympus SIS (analySIS) RGB TIFF whose metadata counts its samples as bands.** The file has one page,
  `YXS` (Y, X, 3). Its `OlympusINI` tag (33471) holds `[Dimension] Time=1, Z=1, Band=3` and names the bands
  Rouge, Vert, Bleu: the three samples of that page. tifffile puts the tag's dimensions in front of the page's
  and reports one series `CYXS` (3, Y, X, 3) of three pages, three times the pixels the file holds. The snippet
  reads the page (`tif.pages[0].asarray()`), so the file is the same `(Y, X, 3)` image as its neighbours.

The rule is narrow on purpose. A file is read as its one page only when all of this holds: the file has exactly
one page and one series, the series kind is `sis`, the page is `YXS`, and the series is `CYXS` with shape
`(S,) + page shape`, S being the page's sample count. Any other TIFF whose series is not `YX` or `YXS` raises as
before. "One page, so read the page" would be wrong in general: a MetaMorph STK, an ImageJ stack over 4 GB and a
tifffile stack written with `truncate` all hold many planes behind a single page, and reading the page would
return plane 0 of them without a word. Those raise here (tested on the last two).

Why it exists: `zenodo-5090111-zebrafish-embryo-phenotypes` is a zip of 2,655 brightfield images of zebrafish
larvae, each a 1932x2576 RGB TIFF of one uncompressed page. Three kinds of file lie mixed in its folders, not
separable by name: analySIS files without the INI tag (14,932,194 B, series `YXS`), analySIS files with it
(14,933,682 B, series `CYXS` (3, 1932, 2576, 3)) and files saved again by ImageJ 1.43u (14,930,650 B, series
`YXS`). `image-tiles-glob-krokicki-9` opens an array whose first file is of the first kind and raises at `read`
on a file of the second. `smoke` did not see it, because it reads plane 0 only.

- **URLs.** Each URL is a plain file, a zip member `<zip url>::<member>`, a zip member glob
  `<zip url>::<pattern>` or a glob over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax: `*`,
  `?`, `[...]`; `*` also crosses `/`). A glob is expanded with `io.expand` and sorted by name; several URLs are
  concatenated in binding order, and a file named twice raises. Two arrays bound with globs over sibling
  directories (`Images/*.tif` and `Masks/*.png`) pair plane for plane when the two directories hold the same
  base names. The snippet cannot check that across arrays, so the binding's `reasons` must say why the names
  pair. To leave one file out of a folder, bind the folder as several globs that skip it (`[01]?_*.tif`,
  `2[1-9]_*.tif`, `[3-5]?_*.tif` leaves out `20_*.tif`), with the same globs for the array it pairs with.
- **Files.** PNG (8 or 16 bit, grey or colour), JPEG, a TIFF that tifffile reads as a single `YX` or `YXS`
  series, or the Olympus SIS file above. Every file of one array must give the same shape as the first, and the
  same dtype unless `dtype` is set; one that differs raises at `read`. A TIFF that is not one image raises with
  its page count, its series (kind, axes, shape) and its first page (axes, shape); multi-page TIFF stacks belong
  to `tiff-zip-member`.
- **Axes.** A file without samples is `zyx`. A file with samples is `zcyx`, `c` in the file's sample order
  (R, G, B). With one file the `z` axis is dropped (`yx`, `cyx`). `z` counts files; it is not a depth.
- **`samples: grey`.** For files whose samples are identical copies: a class map or grey image saved as RGB.
  Sample 0 is returned and the array has no `c` axis. Samples that differ raise, so a colour image is never
  silently reduced to its red channel. A file without a sample axis passes through, so a set that mixes grey
  and grey-as-RGB files reads as one `zyx` array. Chosen from what the record says of the image (a mask or grey
  image stored as RGB); when the record is silent, set it and read: the error says when the samples differ.
- **`dtype`**, for a set whose files do not all store the same integer dtype. The array has the dtype named
  (`int8`, `uint8`, `int16`, `uint16`, `int32`, `uint32`, `int64` or `uint64`) and every file is converted to
  it. No value is changed: a file holding a value the dtype cannot hold raises and names the file and its value
  range, and so does a float or boolean file. Chosen from the error of a read without it, which names the two
  dtypes and this param. It is a declared conversion between integer types, not a rescaling; the binding's
  `reasons` must say why the files are one array. `dtype` and `samples` may be set together.
- **Values** are the decoder's (`imagecodecs` for PNG and JPEG, `tifffile` for TIFF), unchanged: a mask PNG
  returns its stored ids. JPEG is lossy, so a JPEG is fit for raw images, not for class ids.
- **Access.** `plane`: one file is one z plane, and any region of it costs the whole file. A stored member or a
  Range-capable plain URL is read through `io.open`; a deflated member (or a server ignoring Range) raises
  `NeedsFetch` and is staged whole with `io.fetch`. `open_array` reads only the first file (shape, dtype, and
  the params are tried on it); the other files are fetched when `read` asks for them. The last decoded file is
  kept, so reading the three `c` planes of one tile decodes it once.
- **dtype.** `params.dtype` when set, else the first file's. **Voxel size:** `None`; see below.

## Voxel size

`None`, as in the snippet it supersedes: PNG, JPEG and TIFF resolution fields describe print size, and one
array is many files. An analySIS file does state a calibrated pixel size, in its `OlympusSIS` tag (33560,
`pixelsizex` and `pixelsizey` in metres as tifffile parses it), and the snippet does not report it, because the
files of this dataset do not state one size. Of 45 files drawn across all its folders (seeded, at least one per
phenotype folder and 22 of the Validation Set):

- 39 state 1.6775690115278398e-06 m (1677.57 nm per pixel) at magnification 1.6. That size fits the images: a
  larva spans about 2,020 of the 2,576 columns, 3.4 mm, the length of a 3 dpf zebrafish larva;
- 5, the files saved again by ImageJ, state nothing (no tag, no resolution, `ImageDescription` is
  `ImageJ=1.43u`);
- 1 (`Test Sets/Up_Curved_Fish/tv6-a.tif`) states 4.2971917164582273e-07 m at magnification 6.3, and shows a
  whole larva at the same scale as the others, so its tag is not the scale of its pixels.

An array's voxel size taken from its first file would depend on which kind that file is, and would be said of
files that state none or another. The size is written here so that a person can put it in the record:
1677.57 nm in y and x holds for the files that state it and, by the picture, for the others looked at.

## Known limits

- `open_array` cannot tell that a later file differs: without `dtype` the mismatch shows at `read` of that
  plane (the error then names `params.dtype` when the two dtypes are integer and the shapes agree), and with
  `dtype` a file whose values do not fit shows there too. `harness describe --binding ... --planes N` reads N
  planes; only a read of every plane shows them all.
- The Olympus SIS rule covers a band count equal to the page's sample count on a `YXS` page. A one-page SIS
  file whose INI tag claims a time or z dimension, or more bands than the page has samples, raises: the file
  does not hold what its metadata says, and which page of what it is cannot be told from it.
- The rule rests on what tifffile makes of the file (`series[0].kind == 'sis'`, axes `CYXS`); it was written
  against tifffile 2026.9.20. A tifffile that reports such a file as `YXS` reads it through the ordinary path,
  with the same result.
- `dtype` checks each converted file's minimum and maximum when its own dtype reaches beyond the one named
  (two passes over a decoded plane).
- A palette PNG or a 1/2/4-bit grey PNG raises. The decoder turns palette indices into RGB colours and rescales
  low bit depths to 0..255 (a 2-bit 0,1,2,3 reads as 0,85,170,255), so the stored ids would be lost.
- Samples are exposed as stored: an RGBA file has 4 `c` planes, the alpha among them; a PNG with a tRNS chunk
  gains an alpha sample. There is no param to pick or drop a sample; `tiff-zip-glob-rgb` has `sample: <k>` for
  TIFF. A set that mixes grey files with a colour file whose samples differ cannot be read as one array.
- A crop holds one `c` plane (the harness samples a plane per crop), so a colour tile yields single-sample crops.
- Each file is read whole into memory, so this is for tiles, not for large images. No pyramid levels.
- Over HTTP each deflated zip member costs its own requests, made lazily per plane. Zenodo served the members
  of this zip slowly while the snippet was tested, about a minute for each 7 MB member at times.

## Example

`examples/zenodo-5090111-zebrafish-embryo-phenotypes.yaml`: a 17.6 GB Zenodo zip of 2,655 brightfield images
of zebrafish larvae, bound as four raw arrays, one per top-level folder: `zcyx` `uint8` (928, 3, 1932, 2576),
(512, ...), (24, ...) and (1191, ...). No labels: the annotation is the phenotype folder a file lies in.

How it was tested:

- The page count of a file of the second kind was measured, not inferred: `Learning Sets/Up_Curved_Fish/
  tv22-a.tif` has one page (`YXS` (1932, 2576, 3), one strip of 14,930,496 B) and one series `CYXS`
  (3, 1932, 2576, 3). All 45 files of the survey above have one page of that shape, `uint8`, uncompressed RGB:
  35 analySIS without the INI tag, 5 with it, 5 from ImageJ.
- A two-file array, `Learning Sets/Chorion/tv35.tif` then `Learning Sets/Up_Curved_Fish/tv22-a.tif`: `zcyx`
  (2, 3, 1932, 2576), and both planes equal `tifffile`'s decoding of each file's page, read whole and by
  `c` and box. `harness crop` on that binding made crops from both planes with three seeds; with
  `image-tiles-glob-krokicki-9` the same binding passes `smoke` and `crop` reports the error of the issue on
  plane 1.
- Files made for the test: three RGB pages, an ImageJ z stack, an ImageJ and a tifffile stack written with
  `truncate` (one page, three planes) and a planar RGB file raise; a plain RGB, grey, LZW, tiled and ImageJ
  one-image TIFF, PNGs and a JPEG give the same array as `image-tiles-glob-krokicki-9`, and so does a file of
  the first kind.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
