# nd2-tiff-mask-pairs-glob-i513

Reads a folder of Nikon ND2 files (NIS-Elements), each holding one frame of one or more components, as one
array: one file per z plane and the components as c (`zcyx`). It reads the masks that label them too, a folder
of single-page YX TIFFs, stacked the same way (`zyx`). With `pair`, each side keeps only the files that have a
partner of the same stem on the other side and orders them by stem, so plane k of the masks is the mask of
plane k of the images also where the two folders differ in count.

The `nd2` package is not on the harness allowlist, so `snippet.py` parses the ND2 container itself with
`struct` and numpy; TIFFs are parsed by tifffile.

- **URLs.** Each url is a glob over an HTTP directory index, `<dir url>/::<pattern>`, a glob over a zip's
  members, `<zip url>::<pattern>` (`fnmatch` syntax: `*`, `?`, `[B-M]`; `*` also crosses `/`), or a single
  file (a plain url or a zip member). A glob is expanded with `io.expand` and sorted by name. Names are matched
  as the index writes them (percent-encoded). z is the position in the resulting list: a file index, not a
  depth. An array always has a z axis, of length 1 for one file.
- **Pairing (`pair`).** See **Params**. Without it every file the urls stand for is a plane, in url order.
- **Files.** A file is taken as TIFF when it starts with a TIFF or BigTIFF signature, otherwise as ND2. All
  files of one array must be of one kind and have the first file's shape, dtype and pixel size; a file that
  differs raises when its plane is read, with both descriptions, and belongs in an array of its own. Only the
  first file is opened by `open_array`, so a folder that mixes sizes opens and fails later, at the first
  differing plane.
- **ND2 container.** A run of chunks: a 16-byte little-endian header (magic `0x0ABECEDA`, name length, data
  length), a NUL-padded name ending in `!`, then the data. The file starts with the chunk
  `ND2 FILE SIGNATURE CHUNK NAME01!` (data `Ver3.0`) and its last 40 bytes are
  `ND2 CHUNK MAP SIGNATURE 0000001!` and the offset of the chunk map, which lists every chunk's name and
  offset. Each chunk the snippet uses is checked at its offset (magic, name, length within the file).
  `ImageAttributesLV!` and `ImageCalibrationLV|0!` are in Nikon's binary "lite variant" encoding (typed, named
  entries, nested levels), decoded here.
- **ND2 shape and dtype.** From `SLxImageAttributes`: `uiComp` components, `uiHeight`, `uiWidth`,
  `uiBpcInMemory` 8 or 16 as uint8 or uint16; the array is `(files, uiComp, uiHeight, uiWidth)`, also for one
  component. Components are in file order: for a multi-channel acquisition the channels as NIS-Elements lists
  them. Channel names are in `ImageMetadataSeqLV|0!` and are not read (an `Array` has nowhere to state them);
  a binding takes them from the record.
- **ND2 pixels.** `ImageDataSeq|0!` holds an 8-byte time stamp and then `uiHeight` rows of `uiWidthBytes`
  bytes, top row first, components interleaved per pixel (y, x, c), little-endian; row padding beyond
  `uiWidth * uiComp * bytes` is dropped. Values are the stored numbers, nothing is scaled.
- **TIFF masks.** One series of axes `YX` (one page, no sample axis) of a numeric type, returned as stored.
  An uncompressed page whose strips follow each other (what tifffile writes by default) is read by row range;
  any other page (compressed, tiled, predictor, strips apart) is decoded whole by tifffile when a plane of it
  is read.
- **Voxel size.** `y` and `x` in nm from `SLxCalibration.dCalibration` (µm per pixel) of the first file's
  `ImageCalibrationLV|0!`; `None` when the chunk is missing, `bValid` is false, the value is not a positive
  finite number, or `dAspect` is not 1. Every further ND2 file must state the same (to 1e-6), or its plane
  raises: a folder that mixes magnifications is not one array. There is never a `z` size. A TIFF array reports
  `None`: a mask is on the grid of the image it labels, and the harness takes the raw's.
- **Access.** `plane` for several files: a plane is one file, and each file costs requests of its own (a HEAD,
  its first and last 1 MiB block for the metadata, then the rows), so the harness draws its crops plane by
  plane. `read` still asks for no more than the rows of its region: one byte range of `rows * uiWidthBytes`
  bytes (all components and the full width of those rows, since they are interleaved), or `rows * width *
  itemsize` of a mask; `c` and `x` are cut locally. One file alone is `chunk`, or `file` when it cannot be read
  by range. A file `io.open` refuses with `NeedsFetch` (a deflated zip member, a server without Range or
  Content-Length) is staged whole with `io.fetch` when its plane is first read.
- **What `open_array` reads.** The directory index (or zip directory) of the url and of `pair`, and the first
  file's metadata: for an ND2 file its first and last 1 MiB block, for a TIFF its first block. No pixels.

## Params

- `pair` (str, optional): the glob url of the files this array's files pair with. On the images it is the
  masks' url, on the masks the images' url, so each array's `pair` is the other array's url; give it on both.
  The array then has exactly one url, a glob url as well.

  A file's **stem** is its name (without folders) before its glob's **ending**, the pattern's text after its
  last wildcard: `.nd2` of `*.nd2`, `_mask.tiff` of `*_mask.tiff`, so `Seq0000.nd2` and `Seq0000_mask.tiff`
  share the stem `Seq0000`. A file is kept only when the other glob matches a file of the same stem, and the
  planes are ordered by stem (as strings), the same on both arrays. Sorting by name would not do: `a.nd2`
  sorts before `a_b.nd2`, but `a_b_mask.tiff` before `a_mask.tiff`. Either glob may be narrower than the other
  (`Well[B-M]*.nd2` against `*_mask.tiff`); the planes are the stems both match. Two files of one side with
  the same stem (the same name in two folders of a zip) raise.

  It is chosen from the record, not from a file: the record's `alignment_notes` say how a mask is named after
  its image, and `harness list <dir url>/` shows the two folders. When it does not fit, the errors say what is
  there: a glob that matches nothing lists what its folder holds (files by extension with a count and an
  example, and the subfolders), and when no stem is on both sides the error gives the two endings and the
  first three stems of each side, which shows the text the globs still have to cut off.

  Without `pair` nothing is left out. A label array bound without it pairs with its raw plane for plane only
  when both globs match the same stems in the same order, which the snippet then cannot check.

How many files a pair keeps is the array's z length (`harness smoke` reports the shapes); the snippet does not
say which files it left out.

## Known limits

- One frame per ND2 file (`uiSequenceCount` 1). A multi-frame file (z stack, time series, multipoint) is
  refused with its frame count; the snippet does not interpret a file's loops. `nd2-http` reads one frame of
  such a file.
- Only uncompressed ND2 frames (`eCompression` 2), unsigned 8- and 16-bit (`ePixelType` 1), in the `Ver3.0`
  chunk container. Lossless and lossy ND2, float ND2, the older JPEG2000-based ND2 and a file without its
  chunk map are refused, each with the value that does not fit.
- `uiBpcSignificant` (e.g. 12 significant bits in a 16-bit sample) is not applied.
- The files of one array are not all opened at `open_array` (a folder here holds thousands, three requests
  each), so a file that differs in size, dtype or pixel size is found only when its plane is read.
- The planes of an array are whatever the two listings hold when the job runs. A folder that gains or loses
  files between two jobs shifts z; both arrays of a job still agree, since they are built from the same two
  listings.
- A compressed or tiled TIFF mask is decoded whole for every read of its plane.
- RGB, multi-page and multi-series TIFFs are refused.
- Tested on real data with 3-component uint16 ND2 files without row padding and uncompressed single-strip
  uint16 masks from an HTTP directory index (the example binding). Row padding, uint8, one component, a missing
  or invalid calibration, the refusals, big-endian, multi-strip, compressed and tiled TIFFs, zip members
  (stored and deflated) and a server without Range were exercised on synthetic files only.

## Tested on

`s-biad4439-spombe-haploid-diploid-spinning-disk` (BioStudies S-BIAD4439): 16,200 ND2 files of three
components (Brightfield, FITC, DAPI) in six run folders of `ftp.ebi.ac.uk`'s HTTP index, and 9,964 Cellpose
masks `<stem>_mask.tiff` in `processed/per_image/` of three of them. Bound once per folder: the three 40x
folders with `pair` as `zcyx` 3088 x 3 x 1952 x 1952 (of 3,168 files), 3532 x 3 x 2304 x 2304 (of 3,744) and
3344 x 3 x 2304 x 2304 (of 3,456) with their masks as `zyx`, and the three 20x folders, which have no masks,
without `pair` as 1944 x 3 x 2048 x 2048 each. The folders state 162.5, 162.5, 58.04 and 324.82 nm per pixel.

For the record's sample field (run 7, well B02, Seq0000) the plane read here equals `nd2-http`'s reading of
the same file in every pixel, the per-channel ranges are the record's (164-1138, 140-23672, 45-65535), and the
mask equals tifffile's decoding of the whole file: 468 ids, 157 of them in the central 1024 x 1024. In all
three paired folders the k-th mask name is the k-th image stem + `_mask.tiff` for every k.
