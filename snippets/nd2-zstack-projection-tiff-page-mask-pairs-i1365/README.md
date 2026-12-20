# nd2-zstack-projection-tiff-page-mask-pairs-i1365

Reads a set of Nikon ND2 z stacks (NIS-Elements), each as **one plane: the maximum over the file's z frames,
per component**, with one file per z plane and the components as c (`zcyx`). It reads the masks that were drawn
on those projections too: TIFFs of one or more pages, **one page of each file** as the file's plane, stacked the
same way (`zyx`). With `pair`, every array keeps only the files whose stem all arrays hold and orders them by
stem, so plane k of a mask array is the mask of plane k of the images.

The `nd2` package is not on the harness allowlist, so `snippet.py` parses the ND2 container itself with `struct`
and numpy; TIFFs are parsed and decoded by tifffile.

- **Which files.** A pattern chooses them from a source, written `<source>::<pattern>` (or the source as the
  url and the pattern as `glob`). The source is
  - a folder's url ending in `/`: its HTTP directory index, walked by the snippet with `io.list`, one folder
    level per `/` of the pattern (`well_*/*_cells.tif`: the folder's index, then the index of each subfolder
    the first segment matches). A pattern of one segment is a glob url as `harness list` and `harness fetch`
    expand it; one of several segments they do not expand (they match within one folder);
  - any other url: a text file list, one path per line below the folder the list lies in, in the first
    tab-separated cell (a BioStudies file list, `Files<TAB>...` as its first line, e.g. `Files/cells.tsv`). One
    request names every file. Paths are percent-encoded into urls.

  The pattern is `fnmatch` syntax (`*`, `?`, `[0-4]`) with one segment per folder level; `*` stays inside a
  name. A url without a pattern (and no `glob`) is one file. A zip is not a source.

  **Prefer a file list where the host has one.** On `ftp.ebi.ac.uk` an index page did not list every file of
  its folder: `nuclei/well_1/` listed its 5 files at one time and 3 of them twenty minutes later and in every
  request after that, while a file it left out still answered a HEAD. A pair then silently loses planes;
  `count` turns that into an error.
- **Order and pairing.** A file's **stem** is its name (without folders) before its pattern's **ending**, the
  text after the pattern's last wildcard: `.nd2` of `*.nd2`, `_max_projection_cells.tif` of
  `*_max_projection_cells.tif`. With `pair` the planes are the stems that this array and every array of `pair`
  hold, ordered by stem as text, the same on all arrays; a file without a partner is no plane. Without `pair`
  the planes are the files of the urls in url order, a pattern's matches by stem. z is the position in that
  list: a file index, not a depth, and the array always has a z axis. Two files of one array with the same
  stem raise.
- **ND2 container.** A run of chunks: a 16-byte little-endian header (magic `0x0ABECEDA`, name length, data
  length), a NUL-padded name ending in `!`, then the data. The file starts with the chunk
  `ND2 FILE SIGNATURE CHUNK NAME01!` (data `Ver3.0`) and its last 40 bytes are
  `ND2 CHUNK MAP SIGNATURE 0000001!` and the offset of the chunk map, which lists every chunk's name and
  offset. Each chunk the snippet uses is checked at its offset (magic, name, length within the file).
  `ImageAttributesLV!`, `ImageMetadataLV!` and `ImageCalibrationLV|0!` are in Nikon's binary "lite variant"
  encoding (typed, named entries, nested levels), decoded here.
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
- **TIFF masks.** The plane of a file is its page `page`, which must have one sample per pixel (`YX`) of an
  integer or boolean type; it is returned as stored. See `page` below for what the pages are.
- **Voxel size.** `y` and `x` in nm from `SLxCalibration.dCalibration` (µm per pixel) of the first file's
  `ImageCalibrationLV|0!`; `None` when the chunk is missing, `bValid` is false, the value is not a positive
  finite number, or `dAspect` is not 1. Every further ND2 file must state the same (to 1e-6), or its plane
  raises. There is never a `z` size: a projection has none, and z counts files. A mask array reports `None`:
  it is on the grid of the image it labels, and the harness takes the raw's.
- **Access.** An ND2 array is `chunk`: a read costs the rows of its box, at full width and for every component
  (they are interleaved), in each frame of the plane's file: `frames * rows * uiWidthBytes` bytes (6 x 256 x
  27,648 = 42 MB for a 256-row box of the files tested, of a file of 383 MB), asked for together with
  `io.read_many` where the job's `io` has it. Each file also costs its first and last 1 MiB block (metadata)
  and the block of each frame's chunk header. A mask array is `plane`: the page is decoded whole (the files
  tested are 24 to 117 kB), and the page decoded last is kept. An array whose first file cannot be read by
  range (`NeedsFetch`: a server without Range or Content-Length) is `file`; such a file is staged whole.
- **What `open_array` reads.** The listings (file lists, directory indexes) of the urls and of `pair`, and the
  first file's metadata: of an ND2 file its first and last 1 MiB block, of a TIFF its page directories. No
  pixels. The one exception is the error for a missing `page`, which decodes mask files to say what the pages
  hold; it returns no array.

## Params

- `glob` (str): the pattern, when the urls are sources by themselves (`.../Files/cells.tsv` with
  `glob: cells/well_*/*_max_projection_cells.tif`). Not given when the urls carry their pattern or are single
  files. It is chosen from the record's `path_pattern` and layout; a pattern that matches nothing raises with
  what the list or the folders hold (folders, file counts, first names).
- `pair` (list): one entry per other array, that array's files as `<source>::<pattern>` or a list of them. On
  the images the masks' files, on a mask array the images' and the other mask arrays', so that all arrays have
  the same planes. Chosen from the record: its `alignment_notes` say how a mask is named after its image. When
  no stem is on every side, the error gives each side's ending and first stems, which shows the text the
  patterns still have to cut off.
- `page` (int): which page of a mask TIFF is its plane, counted from 0, the same for every file. Needed when
  the files hold more than one page. Bound without it, open raises with the page count, tifffile's reading of
  the file and, decoded from the first file of the array that has a nonzero pixel (of at most 12), what each
  page holds: its values, its nonzero pixels, and how many of its objects are objects of page 0 pixel for
  pixel. A page out of range raises with the pages there are. An ND2 array takes none.
- `count` (int): the number of planes the array must have. With another number open raises with the number
  found and the files without a partner on each side. Without it the planes are whatever the listings hold
  when the job runs.

## The two pages of the masks tested on (S-BIAD3298)

Every mask file is a tifffile "shaped" TIFF, description `{"shape": [2, 2304, 2304]}`, which tifffile reads as
one series `QYX`: 2 pages of 2304 x 2304 uint16, deflate in 56-row strips. The pages are neither z planes nor
channels. Decoded for all 75 fields, cells and nuclei:

- **page 0** holds every object its segmentation found, numbered 1..n;
- **page 1** holds only the objects that were matched one cell to one nucleus, numbered again so that **cell k
  holds nucleus k**: in every field the cell file and the nuclei file have the same number of ids on page 1,
  and the pixels of nucleus k lie in cell k for every id (on page 0 that holds for a minority of ids). Its
  objects are objects of page 0 under other values: all 4,702 objects of page 1 in the 150 files cover the
  pixels of exactly one object of page 0 each.

Page 0 has more objects than page 1 in 72 of the 75 fields (e.g. `Well01_Point01_0001`: 44 cells and 55
nuclei on page 0, 43 and 43 on page 1); in `Well14_Point14_0000` and `Well17_Point17_0004` the two pages hold
the same objects under two numberings; `Well05_Point05_0004` has 8 cells and 5 nuclei on page 0 and none on
page 1; `Well01_Point01_0000` is 0 on both pages of both files (the other four fields of well 1 have masks).
So `page: 0` is the complete segmentation and `page: 1` the subset in which a cell and its nucleus share an id.

## Known limits

- The projection is the maximum, over all frames of the file; no other projection and no range of frames.
- Only uncompressed ND2 frames (`eCompression` 2), unsigned 8- and 16-bit (`ePixelType` 1), in the `Ver3.0`
  chunk container. Lossless and lossy ND2, float ND2, the older JPEG2000-based ND2 and a file without its
  chunk map are refused, each with the value that does not fit. `uiBpcSignificant` is not applied.
- Only the first file of an array is opened by `open_array`, so a file that differs in size, dtype or pixel
  size, or whose frames are not one z stack, is found when its plane is read.
- Stems are compared as the source writes the names: an index's percent-encoded hrefs, a list's paths
  percent-encoded by the snippet. Names with characters the two encode differently would not pair across an
  index and a list.
- A mask page is decoded whole for a read of any part of it; a page with several samples per pixel (RGB) and
  float masks are refused. A file list longer than 64 MiB is refused.
- Sources are HTTP directory indexes and text file lists; zips are not read.
- Tested on real data with 6-frame, 6-component uint16 ND2 files without row padding and 2-page deflate uint16
  masks, by file lists and by directory indexes (the example binding and the checks below). Row padding, uint8,
  a missing calibration, the refusals of other ND2 kinds and a server without Range were not met on real data.

## Tested on

`s-biad3298-ipsc-neuron-cell-nuclei-masks` (BioStudies S-BIAD3298): 75 ND2 files of 382,767,104 bytes, each a
z stack of 6 frames of 6 components, 2304 x 2304 uint16, and their cell and nuclei masks in 15 well folders
each. Bound from the three BioStudies file lists with `pair` and `count: 75` as `zcyx` (75, 6, 2304, 2304) with
166.397 nm per pixel and two `zyx` (75, 2304, 2304) label arrays; for every plane the two mask files are named
after the plane's ND2 file.

For the record's sample field (`Well14_Point14_0000`, plane 55) a 256 x 512 box read here equals, in every
pixel of every component, the maximum over z of `nd2-zstack-qpdata-instances-i686`'s reading of the same file
as `zcyx` (6, 6, 2304, 2304), and is not its first plane. The masks lie on the projection: on rows 800..1500
the nuclear stain (component 4, `Cy7_CF`) has the median 6589 inside the nuclei mask and 256 outside, and 267,
254 and 304 inside the mask flipped up-down, flipped left-right and shifted by 40 pixels; component 3
(`AF647_CF`) has 1923 inside the cell mask and 551 outside (545 and 543 flipped).

`harness smoke` of the example binding read 49 MB. A crop job on it (`harness crop --n 4`, seed 1365) made 4
crops from planes 17, 18, 41 and 58 and read 229 MB; on the overlay of the crop of plane 18 (component 4) the
nucleus outlines follow the two nuclei and lie inside the cell outlines.
