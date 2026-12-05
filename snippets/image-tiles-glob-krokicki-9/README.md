# image-tiles-glob-krokicki-9

Reads a set of one-image files, PNG, JPEG or single-page TIFF, and presents it as one array: one file per z
plane, or no z axis for a single file. Supersedes `image-tiles-glob`. It keeps that snippet's one param
(`samples`) with the same meaning, and without `dtype` it presents the same array as that snippet (axes, shape,
dtype, voxel size, access, values) and raises where it raises. It adds one thing a binding may ask for:

- **`dtype`**, for a set whose files do not all store the same integer dtype. The array has the dtype named
  (`int8`, `uint8`, `int16`, `uint16`, `int32`, `uint32`, `int64` or `uint64`) and every file is converted to
  it. No value is changed: a file holding a value the dtype cannot hold (a negative id for `uint32`, 70000 for
  `uint16`) raises and names the file and its value range, and so does a float or boolean file. A file already
  in that dtype is returned as decoded.

Why it exists: `image-tiles-glob` takes the first file's dtype and raises at `read` on a file with another.
The label tiles of `kaggle-authorhetsenselldb-hetsencelldb` are instance ids written partly as `int32` and
partly as `uint32` on one 3072x4080 grid (21 of the 52 nucleus masks and 9 of the 52 cell masks differ from
their folder's first file). The ids are small and non-negative, so either dtype holds them all, but a crop on
one of those planes failed. `smoke` did not see it, because it reads plane 0 only.

`dtype` is a declared conversion between integer types that keeps every value, not a rescaling: the snippet
still returns what the files store (SPEC §2, pure readers). It is opt-in. A set of raw images that mixes 8 and
16 bit files usually mixes two intensity scales as well, which is a reason to bind the two parts separately, not
to set `dtype`; the binding's `reasons` must say why the files are one array.

- **URLs.** Each URL is a plain file, a zip member `<zip url>::<member>`, a zip member glob
  `<zip url>::<pattern>` or a glob over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax: `*`,
  `?`, `[...]`; `*` also crosses `/`). A glob is expanded with `io.expand` and sorted by name; several URLs are
  concatenated in binding order, and a file named twice raises. Two arrays bound with globs over sibling
  directories (`Images/*.tif` and `Masks/*.png`) pair plane for plane when the two directories hold the same
  base names. The snippet cannot check that across arrays, so the binding's `reasons` must say why the names
  pair. To leave one file out of a folder, bind the folder as several globs that skip it (`[01]?_*.tif`,
  `2[1-9]_*.tif`, `[3-5]?_*.tif` leaves out `20_*.tif`), with the same globs for the array it pairs with.
- **Files.** PNG (8 or 16 bit, grey or colour), JPEG, or a single-series, single-page `YX` / `YXS` TIFF. Every
  file of one array must give the same shape as the first, and the same dtype unless `dtype` is set; one that
  differs raises at `read`. Multi-page TIFF stacks belong to `tiff-zip-member`.
- **Axes.** A file without samples is `zyx`. A file with samples is `zcyx`, `c` in the file's sample order
  (R, G, B). With one file the `z` axis is dropped (`yx`, `cyx`).
- **`samples: grey`.** For files whose samples are identical copies: a class map or grey image saved as RGB.
  Sample 0 is returned and the array has no `c` axis. Samples that differ raise, so a colour image is never
  silently reduced to its red channel. A file without a sample axis passes through, so a set that mixes grey
  and grey-as-RGB files reads as one `zyx` array. `dtype` and `samples` may be set together.
- **Values** are the decoder's (`imagecodecs` for PNG and JPEG, `tifffile` for TIFF), unchanged: a mask PNG
  returns its stored ids. JPEG is lossy, so a JPEG is fit for raw images, not for class ids.
- **Access.** `plane`: one file is one z plane, and any region of it costs the whole file. A stored member or a
  Range-capable plain URL is read through `io.open`; a deflated member (or a server ignoring Range) raises
  `NeedsFetch` and is staged whole with `io.fetch`. `open_array` reads only the first file (shape, dtype, and
  the params are tried on it); the other files are fetched when `read` asks for them. The last decoded file is
  kept, so reading the three `c` planes of one tile decodes it once.
- **dtype.** `params.dtype` when set, else the first file's. **Voxel size:** `None`; PNG/JPEG/TIFF resolution
  fields describe print size.

## Known limits

- `open_array` cannot tell that a later file differs: without `dtype` the mismatch shows at `read` of that
  plane (the error then names `params.dtype` when the two dtypes are integer and the shapes agree), and with
  `dtype` a file whose values do not fit shows there too. `harness describe --binding ... --planes N` reads N
  planes; only a read of every plane shows them all.
- `dtype` checks each converted file's minimum and maximum when its own dtype reaches beyond the one named
  (two passes over a decoded plane; 12.5 M pixels took a few milliseconds here).
- A palette PNG or a 1/2/4-bit grey PNG raises. The decoder turns palette indices into RGB colours and rescales
  low bit depths to 0..255 (a 2-bit 0,1,2,3 reads as 0,85,170,255), so the stored ids would be lost.
- Samples are exposed as stored: an RGBA file has 4 `c` planes, the alpha among them; a PNG with a tRNS chunk
  gains an alpha sample. There is no param to pick or drop a sample; `tiff-zip-glob-rgb` has `sample: <k>` for
  TIFF. A set that mixes grey files with a colour file whose samples differ cannot be read as one array.
- A crop holds one `c` plane (the harness samples a plane per crop), so a colour tile yields single-sample crops.
- Each file is read whole into memory, so this is for tiles, not for large images. No pyramid levels.
- Over HTTP each deflated zip member costs its own requests, made lazily per plane, and the harness does not
  retry. A Kaggle archive URL answers each of them with a redirect to a signed storage URL; after about a
  hundred member reads within a few minutes www.kaggle.com answered `404 Not Found` to the archive URL for
  some minutes while this snippet was tested, and the same reads succeeded later, a few seconds apart.

## Example

`examples/kaggle-authorhetsenselldb-hetsencelldb.yaml`: a 3.7 GB Kaggle zip of 52 fields of U87 glioblastoma
cells, each 3072x4080: a nucleus and a cytoplasm fluorescence channel (grey `uint8`), an RGB brightfield image,
and instance masks of nuclei and cells (`int32` and `uint32` mixed, read with `dtype: uint32`). Raws are `zyx`
(52, 3072, 4080), `zyx` (51, 3072, 4080) and `zcyx` (52, 3, 3072, 4080); labels `zyx` `uint32` (52, ...) and
(51, ...). Image 20 is left out of the cytoplasm pair: its `cyto/original/20_tmz50.tif` is an RGBA rendering
(4 samples, R, G and B differing on a few pixels), not a grey image like the other 51. Every plane of all five
arrays was read once while the snippet was written. The example binding's `snippets_commit` is the commit
before this snippet's own (a binding can't name the commit that adds it); a binding written by the worker names
a commit that contains the snippet.
