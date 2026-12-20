# nd2-zstack-projection-tiff-mask-zip-glob-affix-pairs-i1567

Reads a set of Nikon ND2 z stacks (NIS-Elements), each as **one plane: the maximum over the file's z frames,
per component**, with one file per z plane and the components as c (`zcyx`). It reads the masks that were drawn
on those projections too: single-page TIFFs, one file per plane, stacked the same way (`zyx`). The files are
**members of a zip** (or the files of an HTTP directory index), chosen by glob urls. With `pair`, every array
keeps only the files whose stem all arrays hold and orders them by stem, so plane k of a mask array is the mask
of plane k of the images, where the masks carry a prefix, lie in another folder and exist for part of the
stacks only.

The `nd2` package is not on the harness allowlist, so `snippet.py` parses the ND2 container itself with `struct`
and numpy; TIFFs are parsed and decoded by tifffile.

- **Which files.** Each url is a glob url, `<zip url>::<glob>` over the member paths of a zip or
  `<dir url>/::<glob>` over the names of an HTTP directory index, in `fnmatch` syntax (`*`, `?`, `[0-4]`; `*`
  crosses `/`), matched by the snippet against `io.list` of the container. Without `pair`, `only` and `exclude`
  a url may also be a single file. A glob that matches nothing raises with the folders the container holds,
  the number of files in each and their first names.
- **Stems, order and pairing.** A file's **stem** is what its glob's wildcards stand for: its path without the
  glob's text before its first wildcard and the text after its last one. `.../raw_images/*.nd2` gives
  `.../raw_images/Pig 1 PL TRITC-BTX SV22H3 001.nd2` the stem `Pig 1 PL TRITC-BTX SV22H3 001`, and
  `.../cleaned_images/C1-MAX_*.tif` gives `.../cleaned_images/C1-MAX_Pig 1 PL TRITC-BTX SV22H3 001.tif` the
  same one: what one side's names have and the other's lack (a folder, a prefix, an ending) goes into the
  glob's fixed text. With `pair` the planes are the stems that this array and every array of `pair` hold,
  ordered by stem as text, the same on all arrays; a file without a partner is no plane (a stack without a
  mask, a mask class that lacks a stack, `MAX_... 008.tif_template.tif`). Without `pair` the planes are the
  files of the urls in url order, a glob's matches by stem. z is the position in that list: a file index, not
  a depth, and the array always has a z axis. Two files of one array with the same stem raise. The empty stem
  is a stem (`Pig 1 PL TRITC-BTX SV22H3 .nd2` under a glob that ends `SV22H3 *.nd2`).

  **Keep the stack's whole name in the stem** (`*.nd2`, `C1-MAX_*.tif`), not its number alone. In the record
  this was written for, `Pig 3/Pig 3 EDL/cleaned_images/` holds masks named `C1-MAX_Pig 3 PL ... 001.tif`:
  they lie on the *PL* stacks of that number, not on the EDL stacks beside them. Whole names find no common
  stem there and the snippet refuses; numbers alone would have paired 40 masks with the wrong images.
- **ND2 container.** A run of chunks: a 16-byte little-endian header (magic `0x0ABECEDA`, name length, data
  length), a NUL-padded name ending in `!`, then the data. The file starts with the chunk
  `ND2 FILE SIGNATURE CHUNK NAME01!` (data `Ver3.0`) and its last 40 bytes are
  `ND2 CHUNK MAP SIGNATURE 0000001!` and the offset of the chunk map, which lists every chunk's name and
  offset. Each chunk the snippet uses is checked at its offset (magic, name, length within the file).
  `ImageAttributesLV!`, `ImageMetadataLV!` and `ImageCalibrationLV|0!` are in Nikon's binary "lite variant"
  encoding (typed, named entries, nested levels), decoded here. Lossless- or lossy-compressed frames
  (`eCompression` other than 2), pixel types other than unsigned 8- and 16-bit and the older JPEG2000-based
  ND2 are refused.
- **The frames are one z stack.** `ImageMetadataLV!` holds the experiment (`SLxExperiment`), a chain of loops.
  A file is projected only when its `uiSequenceCount` frames are the positions of one z stack loop (`eType` 4
  with `uiCount` equal to the frame count) and no other loop has more than one position; the spectral loop is
  the components of a frame. A file of one frame is its own projection. Anything else (a time series, a
  multipoint file) is refused with the loops the file states. The files of one array may differ in their number
  of frames.
- **ND2 shape, dtype, pixels.** From `SLxImageAttributes`: `uiComp` components, `uiHeight`, `uiWidth`,
  `uiBpcInMemory` 8 or 16 as uint8 or uint16; the array is `(files, uiComp, uiHeight, uiWidth)`. Components are
  in file order, the channels as NIS-Elements lists them; their names are not read (an `Array` has nowhere to
  state them), a binding takes them from the record. `ImageDataSeq|<frame>!` holds an 8-byte time stamp and then
  `uiHeight` rows of `uiWidthBytes` bytes, top row first, components interleaved per pixel (y, x, c),
  little-endian; row padding is dropped. A plane's value at (c, y, x) is the largest of the frames' values
  there; nothing is scaled.
- **TIFF masks.** A mask file has one page with one sample per pixel (`YX`) of an integer or boolean type and
  is returned as stored: the photometric tag is not applied, so an ImageJ mask saved with an inverting LUT
  (`MinIsWhite`) keeps its stored values (255 where the object is, in the record below). A TIFF of several
  pages (a projection with a page per channel) is refused with what it holds.
- **Voxel size.** `y` and `x` in nm from `SLxCalibration.dCalibration` (µm per pixel) of the first file's
  `ImageCalibrationLV|0!`; `None` when the chunk is missing, `bValid` is false, the value is not a positive
  finite number, or `dAspect` is not 1. Every further ND2 file must state the same (to 1e-6), or its plane
  raises when it is read: an array states one pixel size. There is no `z`: a projection has no depth and z
  counts files. A mask array reports `None`; it is on the grid of its images.
- **Files must agree.** Kind (ND2 or TIFF), size, dtype and pixel size of every file are checked against the
  first file's when a plane of it is first read; the error names both and says what to do (`only`/`exclude`).
- **Access and cost.** A deflated zip member cannot be read by range (`NeedsFetch`), so it is taken whole with
  `io.fetch` and the array reports `file`: opening costs the first file, a plane its file (the 428 stacks of the record below are members of 0.3 to 22 MB that inflate to 2 to
  42 MB). A stored member or a plain
  file is read by range: an ND2 array then reports `chunk` (the rows of the box in each frame of the file, the
  ranges of plain files asked for together with `io.read_many` where the harness has it) and a mask array
  `plane` (the page is decoded whole). `access` is decided by the first file.

## Params

- `pair`: one entry per other array of the group, its glob url or the list of its glob urls: on the images the
  masks' globs, on each mask array the images' glob and the other masks'. Give it on every array, so that all
  have the same planes. When no stem is on every side the error shows the first stems of each side, which is
  how a prefix that a glob should have carried is seen. It needs no look into a file: the names decide.
- `only`, `exclude`: `fnmatch` patterns over the stems, matched against the whole stem (`'* 017'`,
  `'* 02[0-4]'`). `only` keeps the stems that one of its patterns matches, `exclude` then leaves out those
  that one of its matches. They split a folder whose stacks differ in pixel size into groups that agree: the
  same lists on the images and on their masks. A pattern that matches no stem raises with the stems.
  Which stacks differ is said by the stacks themselves, and at a read by this snippet's error, which names the
  file, its pixel size and the first file's. Where the masks are ImageJ TIFFs they carry the calibration of
  their stack (`XResolution` in pixels per `unit`), in files of a few kB: in the record below every mask's
  calibration equals its stack's.
- `count`: the number of planes the array must have; open raises with the number found and the stems without
  a partner. It turns a listing that changed into an error instead of a shift of z.

## Tested on

`zenodo-5045374-pig-nmj-confocal` (`examples/`): the confocal z stacks of pig neuromuscular junctions in
`Pig 1.zip`, `Pig 2.zip` and `Pig 3.zip` on Zenodo, 428 ND2 files of 2 components × 512 × 512 uint16 (4 to
40 frames in the 325 stacks that are bound), with the thresholded masks of the axon terminal and the endplate drawn on their projections. Every
member is deflated. All 428 files were opened by this snippet's parser: each is one z stack loop. For the 279
stacks that have an ImageJ projection in the zips (`maximum_intensity_projections/MAX_<stack>.tif`, PL and S
folders), the plane this snippet computes equals that TIFF in every pixel of both channels.

The binding has 23 image arrays and 54 mask arrays, one group per folder and pixel size (325 stacks; the
calibration differs between the stacks of five of the eight bound folders). Every plane of every array was
read through `open_array`: each mask file is named after its plane's stack, each mask equals the TIFF decoded
directly, and no file differs from its array's first file. `harness smoke` on the binding, from an empty
cache: ok, no warnings, 194 MB fetched.

## Limits

- One page per mask file, one z stack per ND2 file; no time series, no multipoint files.
- The planes of an array are separate fields of view. Nothing relates neighbouring planes, and a crop deeper
  than one plane is not a volume.
- Component names and the z step of the projected stack are not reported.
- A zip whose members are deflated costs a whole member per plane.
