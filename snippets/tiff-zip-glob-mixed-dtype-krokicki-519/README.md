# tiff-zip-glob-mixed-dtype-krokicki-519

Reads single-page grey TIFF members of a zip as one array, one file per z plane (`zyx`; `yx` for a single file),
where the files of one folder are **not all of one dtype**. The array's dtype is the smallest integer dtype that
holds every file's, and each plane comes back in it with its stored values unchanged: a folder of `uint8` and
`uint16` files is a `uint16` array, and a `uint8` file's 0, 1, 2 are 0, 1, 2 in it.

The other TIFF glob readers of the catalog (`tiff-jpeg-voc-zip-glob`, `tiff-series-glob`,
`tiff-png-zip-staged-glob-krokicki-39`, `nd2-tiff-zip-glob`, `tiff-tiles-canvas-glob`) take the dtype of the first
file and raise at `read` when a later file has another. That lets a binding pass `harness smoke`, which reads one
patch, and fail in production on the plane that differs. This snippet reads the header of every file at `open`,
so what it reports is true of every file, and a set it cannot read fails before any crop is drawn.

It was written for label masks exported by two tools into one folder: little-endian `uint8` files and big-endian
`uint16` files written by ImageJ, all of one height and width.

## URLs

Each URL is a zip member, `<zip url>::<member>`, or a glob over a zip's members, `<zip url>::<pattern>`
(`fnmatch` syntax; `*` also crosses `/`). A glob is expanded with `io.expand`. Several URLs are concatenated in
binding order, and they may name members of several zips. A plain URL (no `::`) raises.

**Order.** A glob's files are sorted by stem: the member name without its extension, then the extension. This is
the order `png-yolo-zip-glob` and `tiff-jpeg-voc-zip-glob` use, so a glob of masks (`train/masks/*.tiff`) pairs
plane for plane with a glob of images read by one of them (`train/images/*.png`) when both folders hold the same
stems. Sorting whole names would differ where one stem continues another with a character below `.`
(`a-1.tiff` sorts before `a.tiff`, but stem `a` before `a-1`). The snippet cannot compare two arrays, so the
binding's `reasons` say how the stems were compared.

## What a file must be

- A TIFF (its first four bytes say so) with exactly one page in one series, tifffile axes `YX`: one grey sample
  per pixel. Stacks, RGB or other multi-sample files and palette files raise and name the file, its pages, axes
  and shape.
- Any compression tifffile and imagecodecs decode, either byte order, strips or tiles, classic or BigTIFF.
- All files of one array have one height and width. Otherwise the error lists each size with its number of files
  and an example, and the files of each size are bound as their own array.

## dtype

- All files of one dtype: that dtype, whatever it is (floats too); nothing is converted.
- Integer files of differing dtype (`bool`, unsigned, signed): numpy's promotion of them, e.g. `uint8` + `uint16`
  → `uint16`, `int8` + `uint8` → `int16`. Every value of every file is representable, so a plane is the file's
  values, widened. Big-endian files are returned in native byte order.
- Anything else raises at `open` with each dtype, its number of files and an example: a float file among integer
  files (the snippet does not turn ids into floats), or `uint64` with a signed dtype (no integer dtype holds
  both). The files of each dtype are then bound as their own array.

There are **no params**: nothing about the files has to be known to bind them. What a wrong glob meets is said in
the error: a glob that matches nothing lists the zip's folders that hold `.tif`/`.tiff` members with the number in
each, and a glob that matches something else names the first file that is not a single grey TIFF page.

## What is read when

- **`open`** reads the zip's directory and the header (IFD) of every chosen member, by range reads of the zip
  through `io.open(<zip url>)`; no pixel is decoded. A deflated member is inflated only as far as tifffile reads
  to parse the header: the first bytes when the IFD leads the file (ImageJ, tifffile), all of it when the IFD
  follows the pixels (libtiff). Members that lie side by side in the zip share io's 1 MiB blocks, so a folder of
  small masks costs a few requests (see the example). A zip on a server without Range is staged whole with
  `io.fetch`.
- **`read`** takes the files of the planes it is asked for: each member's bytes whole (a deflated member cannot
  be entered anywhere but at its start), checked against the size and CRC-32 of the zip's directory, decoded and
  cut to the region. The last decoded file is kept. `access` is `plane`.
- **Voxel size** is `None`: TIFF resolution tags describe print size, and this snippet reads no ImageJ
  calibration.

## Known limits

- `open` costs one header per file. For members that are large, far apart in the zip or keep their IFD behind
  compressed pixels, that is at least one 1 MiB block per file, and all of a deflated member whose IFD is last.
  It suits folders of masks and small images; for a few thousand large files prefer a reader that opens lazily
  (and has one dtype).
- Zip members only: no plain URLs, HTTP directories, nested zips, tar or 7z. Stored and deflated members only
  (no Deflate64, no encryption).
- The range blocks live in the job's staging, not in the dataset cache: a job without the zip's host reads
  through this snippet only when the whole zip is in the cache.
- No multi-page TIFF, no colour, no canvas for files of differing size, no voxel size.
- Whether two arrays pair by stem is not checked here.

## Example

`examples/zenodo-14679303-spheroidpicker-2d-spheroids.yaml`: one 963.5 MB zip (every member deflated) of
brightfield spheroid images, 1,157 RGB PNGs of 1080x1920 in four folders (`train`, `val`, `test`,
`Unseen_annotation`), each with a `masks/` folder of one TIFF per image. The images are read by
`png-yolo-zip-glob` as before; the four mask folders by this snippet:

| folder | files | what the headers say | array |
|---|---|---|---|
| `train/masks` | 717 | 715 little-endian `uint8`, PackBits, 68 strips, IFD behind the pixels; **2 big-endian `uint16`**, uncompressed, ImageJ | `zyx` (717, 1080, 1920) `uint16` |
| `val/masks` | 153 | 153 `uint8` PackBits | (153, 1080, 1920) `uint8` |
| `test/masks` | 153 | 153 `uint8` PackBits | (153, 1080, 1920) `uint8` |
| `Unseen_annotation/masks` | 134 | 22 little-endian `uint8`, uncompressed; 112 big-endian `uint16`, uncompressed, ImageJ | (134, 1080, 1920) `uint16` |

Opening the four mask arrays reads the zip's directory (0.9 MB) and five 1 MiB blocks of the zip: the 1,157
masks are 2.2 MB deflated and lie together, folder by folder. Reading their planes then costs no further request.

The issue reported the mixed dtypes of `Unseen_annotation/masks`. Reading every header found the two `uint16`
files of `train/masks` as well (`s__201981-920_H12_W07.tiff`, `s__201981-920_H12_W08.tiff`), which no sampled
plane had met, so all four mask folders are bound to this snippet.

The masks are instance masks, not the binary masks the record took them for from its samples: decoding all
1,157 files, every file's nonzero values are exactly 1..N (N up to 22 in `train`, 15 in `val` and `test`, 8 in
`Unseen_annotation`), and 2,116 of the 2,118 ids are one 4-connected component. The 22 `uint8` files of
`Unseen_annotation/masks` are all zero. See the binding's `reasons`.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
