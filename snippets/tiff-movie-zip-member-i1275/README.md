# tiff-movie-zip-member-i1275

Reads one single-channel TIFF movie or stack, at a plain URL or as a member of a zip (`<zip url>::<member>`,
stored or deflated), and presents it **whole, with its time axis**: a movie is one array `tyx`, a movie of
volumes `tzyx`, in the file's own dtype. Exactly one URL per array, no glob: the movie is one file that holds
every frame.

Why it exists: a time series is one array with a `t` axis (SPEC §2), and every TIFF reader before this one
either presents one time point (`tiff-zip-member-timepoint-dtype-i1147`, which this supersedes) or lays the
frames out as z planes. It was written for Zenodo 15872025: ImageJ stacks of 4 to 8 GB at plain URLs, and
MATLAB-written movies that are deflated members of a 17.7 GB zip.

## The order of the frames

Frame `i` is the file's `i`-th page, or its `i`-th run of pages where a frame has several planes: the index in
the file, nothing else. A label movie read through this snippet pairs with its raw frame by frame by that same
index. Where a file has several page axes the order is the file's own: ImageJ stores channels fastest, then
slices, then frames; an OME-TIFF or a tifffile-shaped file is ordered as tifffile's `series[0]` says.

## Axes, and how `axes` is chosen

The array's axes are `t`, `c`, `z` (those the file has, always in that order), then `y`, `x`. Page axes of
length 1 are left out.

- **ImageJ** (`ImageDescription` starts `ImageJ=`): `frames` is t, `slices` is z, `channels` is c. A stack with
  none of the three has `images` slices.
- **OME-TIFF and tifffile-shaped files**: tifffile's `T`, `Z`, `C`.
- **A plain multi-page TIFF names nothing.** Open then raises and says what the file has, for example
  `a plain TIFF of 4982 pages: 4982 pages of 144 x 184 uint16, and the file does not say what its pages are; set
  params.axes: 'tyx' when the pages are the frames of a movie in the order they were taken, 'zyx' when they are
  the planes of a stack`.

`params.axes` is one letter of `t`, `z`, `c` per page axis longer than 1, in the file's order (the last
fastest), then `yx`. It is needed for a plain multi-page file and it overrides a header that is wrong: ImageJ
saves a time series whose stack was never declared one with `slices=N` and no `frames`, which reads as `zyx`
until the binding says `axes: tyx`. Whether pages are frames or planes is not in such a file; it comes from the
record's documents (its README, the paper), and the binding's `reasons` says from which. A value that does not
fit raises with the page axes and their lengths. No param is chosen from `harness describe`: every choice is in
this snippet's own errors.

`dtype` (`uint8`, `uint16`, `uint32`) is for a label movie stored as floats that hold whole numbers: each read
checks the rows it took and raises on a value that is not whole, is negative, NaN or infinite, or does not fit,
naming the smallest type that holds them. Nothing is rounded or clipped. `ignore_voxel_size: true` reports no
voxel size where the header's calibration is known to be nobody's (ImageJ's 1 pixel per unit).

`voxel_size_nm` is what the file states: OME `PhysicalSize*`, or ImageJ's `unit` with `X/YResolution` and
`spacing` (z only for an array with z). A plain TIFF states none. Time has no entry.

## How pages are found

Following a TIFF's IFDs reads the file through when they are spread among the pages, and through a deflated
member that means inflating all of it. So the pages are found in the first of three ways that fits:

1. **ImageJ stack**: as ImageJ reads it, from the first IFD and its description. `images` uncompressed pages
   follow each other from the first strip. Open checks that they fit in the file and that the next IFD, if
   there is one, comes after them. A stack over 4 GB has one IFD and is read the same way.
2. **Plain multi-page TIFF whose IFDs keep a fixed step** (page, IFD, page, IFD, ..., as MATLAB's `Tiff` and
   many camera programs write): the second IFD is of a page like the first, and the file ends a whole number
   of steps (second IFD - first IFD) after the first page's own end. The IFD of page `k` is then at the first
   IFD + `k` steps. **Every read reads the IFD of the page it takes**: it must be there, be of a page like the
   first (size, dtype, uncompressed rows in a run) and name the next IFD one step on (none after the last
   page); the rows are taken from where that IFD says they are, so nothing is assumed about where pixels lie
   (in MATLAB's files page 0 sits a pad byte off the others). A file that leaves the rhythm raises at that
   page; it never returns other bytes. The page count comes from the file's length and is confirmed by the
   last IFD: at open for a file read by range, at the read of the last frame for a deflated member.
3. **Any other file** (OME-TIFF, compressed pages, an irregular layout): tifffile's `series[0]`, which reads
   every IFD.

## What a read costs (`access`)

- **`chunk`**: range reads of a plain file or a stored member whose pages are uncompressed. Only the rows a box
  covers are taken, whole in x: a 256 x 256 box of a 512 x 512 uint16 frame is 256 KiB of that one frame. On a
  plain URL the rows of several planes of a frame go to `io.read_many` in one call.
- **`plane`**: range reads of a file whose pages are compressed, tiled or in pieces: the page is decoded whole.
- **`file`**: a deflated member. It is not staged. The zip is read by range and the member is inflated in place
  by a seekable inflater that keeps neither the packed nor the inflated bytes: the stream is inflated forwards,
  a copy of the inflater's state is kept every 4 MiB, and a later read starts from the copy before its bytes. A
  read of frame `k` therefore fetches the member's packed bytes from its start up to frame `k`, once per job
  (`io` keeps them), which is up to the whole member and never more: the cost of deflate, which has no way in
  but from the front. The first pass to reach the member's end checks its length and CRC against the zip's
  directory. The packed bytes are asked for 8 MiB at a time on 8 MiB boundaries of the zip, after a head of 1 to
  2 MiB that holds the TIFF's first IFD, so a pass is few requests on a host that limits them (Zenodo); a read
  may so fetch up to 8 MiB past its frame.
  Also `file`: a file `io` has whole in its cache, or one on a server without Range, which is staged.

Opening reads headers only: about 1 MiB of a plain file, and of a deflated member the zip's directory and the
member's head.

## Against `tiff-zip-member-timepoint-dtype-i1147`

Superseded because it presents one time point (`params.t`), which a record with time may no longer be bound
to. Kept from it: ImageJ and OME axes, an `axes` override, the checked `dtype` conversion, rows by range, the
ImageJ stack over 4 GB. Not carried over: `t` and `channel` (the array has the axes; a region names the frame
and the channel), RGB and other multi-sample pages (refused at open, naming the page's shape), and decoding
single strips of a compressed page (a compressed page is decoded whole).

## Known limits

- One file per array. A movie of one file per frame is not read.
- Single-channel pages only. Channels that are separate pages (ImageJ `channels`, OME `C`) are a `c` axis.
- A plain multi-page file that is not in a fixed rhythm is listed by tifffile, which follows every IFD: as a
  deflated member that inflates the whole member at open.
- Each open deflated member keeps up to 512 inflater states (about 100 KiB each) and one 8 MiB piece in memory.
- Tested on Zenodo 15872025 (see `examples/`): every array opened, frames read from the three ImageJ files
  (the last frame of each included), from `dat.tif` (frame 300, its IFD checked) and from the 2 ms simulated
  movie, whose frames 0 to 2 equal tifffile's reading of the inflated head of the member. Also on synthetic
  files over the harness's range server: MATLAB style plain TIFFs (single and multiple strips, padded last
  strip, page 0 off the others' rhythm) at a plain URL and deflated; a file that breaks its rhythm (raises at
  that page) and one with trailing bytes (listed by tifffile); ImageJ series and hyperstacks, big-endian,
  one-IFD, stored and deflated; zlib-compressed pages; an OME-TIFF with channels; the `dtype` check.
