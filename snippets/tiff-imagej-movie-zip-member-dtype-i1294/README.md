# tiff-imagej-movie-zip-member-dtype-i1294

Reads one **ImageJ TIFF movie**, a file that holds every frame, as **one array with a time axis**, from a zip
member (`<zip url>::<member>`) or a plain URL. Exactly one URL per array, no glob.

| the ImageJ header says | the array is |
|---|---|
| `images=30 frames=30` | `tyx` (30, Y, X) |
| `images=60 channels=2 frames=30` | `tcyx` (30, 2, Y, X); with `channel` `tyx` |
| `frames`, `slices` (and `channels`) | `tzyx` (`tzcyx`) |
| no `frames` (`channels=3`, `slices=40`, one image) | as it is: `cyx`, `zyx`, `yx` |

Why it exists: a record with time is presented whole, with a `t` axis, and the readers before this one present an
ImageJ movie at one time point (`tiff-zip-member-timepoint-dtype-i1147`, `tiff-zip-member-timepoint`) or call its
frames z planes (`tiff-multipage-zip-glob-lazy-i1142`). It also takes over what those two do well: i1147's checked
`dtype` for label movies stored as float32, and i1142's reading of a deflated zip member without staging it.

- **Which files.** TIFFs with an ImageJ header in the first page's description (`ImageJ=1.54p images=30
  frames=30 ...`): what ImageJ/Fiji saves, and what tifffile writes with `imagej=True` (napari plugins, EpiCure).
  Single-sample (grey) pages of any integer or float type, either byte order. Anything else (OME-TIFF, a TIFF
  without that header, RGB pages) fails at open, saying what the file is.
- **Frame order.** The frames come in the order of the file's pages, and the header says what the pages are:
  ImageJ stores `images` pages, channels within slices within frames, so page `(t x slices + z) x channels + c` is
  channel c of slice z of frame t. Nothing is sorted and no name is read. `frames x slices x channels` must equal
  `images`, else open raises. A label movie and its raw are two such files: frame i of one is frame i of the
  other because both headers count the same frames in page order. The snippet opens one array and cannot compare
  the two; the harness refuses a label whose extent differs from its raw's.
- **A deflated zip member is inflated in place.** `io.open` cannot give ranges of a deflated member, so the
  snippet opens the zip itself with `io.open`, finds the member in the zip's directory and inflates its stream
  forwards, as far as a read needs and no further. Opening costs the zip's directory and the member's first block,
  whatever its size. A state of the inflater is kept every 8 MiB (at most 256 of them), so a frame costs the way to
  it once in a job: a later read of an earlier frame restarts from the kept state before it, and the packed bytes
  are in `io`'s block cache. The first pass that reaches the member's end checks its length and CRC against the
  directory. A member of at most 8 MiB packed is asked for whole, header and data in one read, so it is one or two
  requests (Zenodo limits requests). Nothing is staged. A stored member and a plain file are read by range.
  Only a server that gives no ranges has the file staged whole with `io.fetch` (`access: file`).
- **Pages.** When the first page is uncompressed and every page's pixels follow it in one run, with the other
  IFDs behind them (ImageJ's own files, and tifffile's uncompressed ones), page k is at `first + k x page bytes`
  and no IFD but the first is read; a read takes only the rows it asks for. Otherwise (compressed pages, an IFD
  before each page) page k is read from its own IFD, and the chain of IFDs is followed only as far as k: an
  uncompressed page by rows, a page compressed in strips (ZSTD, LZW, deflate, PackBits) by the strips that hold
  the rows, a tiled or JPEG page whole. Every page must have the first page's shape and dtype.
- **`dtype` returns whole numbers stored in another type as unsigned integers**, checked, never changed. A read
  converts the rows it took (their whole width) and compares them with the stored values; one that is not whole,
  is negative, NaN or infinite, or does not fit raises, with the values' range and the type to use:
  `<url>: page 3 has float32 values from 0.0 to 760.0 in the rows read, which params.dtype uint8 would change;
  the smallest of uint8, uint16, uint32 that holds them is uint16`. `open_array` reads no pixels and checks none.
- **Access** is `plane`: a box costs at most its page. Of a deflated member it also costs, the first time, the
  inflating of everything before that page; crops gathered on few frames are cheap, a first read of a late frame
  of a large member is not.
- **Voxel size.** ImageJ `unit` with `X/YResolution`, and `spacing` for z; `None` when the file names no unit.
  Time has no entry (`finterval` is not read). A file states what its writer put there: tifffile writes 1 pixel
  per `um` when a tool gives it no scale, so a label movie can state 1000 nm beside a raw that states 310.7.
- **Byte order.** Arrays are returned in the native byte order; a big-endian file's values are unchanged.

## Params

Every param is chosen from the record and from this snippet's own errors, which quote the file's header, axes,
shape and dtype (`ImageJ header images=60 frames=30 slices=1 channels=2, pages of (213, 213) (tifffile 'YX'),
uint16: axes 'tcyx' (30, 2, 213, 213), uint16`); `harness smoke` on a binding without params shows the shapes.

- `dtype` (optional; `uint8`, `uint16` or `uint32`): for a label stored as floats. Choose the smallest that holds
  the record's largest value; if the record is silent bind `uint8` and the first read names the type to use. A
  frame with larger ids raises at its read and never returns changed ids. Leave it out for a raw.
- `channel` (optional int, 0-based): present one channel; the array then has no `c`. Out of range raises with the
  range and the slice labels of the channel pages (`z:106/383 - LZP_Ch2_1.tiff`), when the file has them. Without
  it the channels are kept (`tcyx`), which is the default: a label without `c` pairs with every channel.
- `axes` (optional): rename the file's axes when its header names them wrongly, the common case being a
  time-lapse saved as a stack, `images=178 slices=178`, which opens as `zyx` and is a movie: `axes: tyx`. One
  letter per axis as open reports them, ending in `yx`. Only names change, not the page order. Give the reason
  (what says the planes are frames: the record, the file name, the label file's `frames=`) in the binding.

## Known limits

- ImageJ TIFFs only, single-sample pages; one file per array (a movie split over files is not joined).
- A deflated member is read from its beginning: the first read of frame t fetches and inflates the packed bytes
  of frames 0..t. In a member written by tifffile with an IFD before each page, the page order is followed along
  the IFDs, also from the beginning.
- An ImageJ stack over 4 GB (one IFD, `images` pages behind it) is read as one run; tested only on small files.
- No relabelling: in a tracked label movie an id is a track, the same cell in every frame.
- Columns are cut after the rows are read: a narrow box costs its rows at full width.
- Zip methods other than stored and deflate (deflate64, zstd) are left to `io.fetch`, which refuses them.

## Example

`examples/zenodo-20607705-epicure-epithelium-movies.yaml`: Zenodo 20607705 (EpiCure), three movies of
`MovieEpitheliumFigure5.zip` (25,843,092 B, every member deflated), each raw with its `epics_corrected` labels:

| movie | raw (ImageJ 1.54p, big-endian, uncompressed) | label (tifffile ImageJ, float32, ZSTD strips) |
|---|---|---|
| movie1 | `tyx` (30, 366, 340) uint8, 310.7 nm | `tyx` (30, 366, 340), ids 0..760 |
| movie2 | `tcyx` (30, 2, 213, 213) uint16, 275.0 nm | `tyx` (30, 213, 213), ids 0..5318 |
| movie3 | `tcyx` (11, 3, 628, 548) uint16, no unit | `tyx` (11, 628, 548), ids 0..2895 |

Tested on that data:

- `harness smoke` on an empty cache: ok, shapes as above, no errors, 10,114,452 bytes fetched; warnings only for
  dtypes that are not the record's (`uint16` raws of movie2 and movie3 beside the record's `uint8`, measured on
  movie1, and the labels' `uint16` beside the stored `float32`, which is the conversion).
- `harness crop --n 4` on an empty cache: 4 crops made, none rejected for content or for being unlabelled,
  20,600,212 bytes fetched. All four fell on movie3 (frames 4 and 7, channel 2). `harness preview`: the label
  outlines lie on the cell junctions of the raw crop. `harness verify` reports one error per crop, `crop.json
  has no licence`, because the record block of the issue carries no `license`; nothing else.
- Every frame and channel of the raws and of the `epics_corrected` and `epics_init` labels of movie1 to movie4,
  read through the snippet, equals what tifffile's own series reading returns of the member inflated by
  `zipfile`, with the same axes (`TYX`, `TCYX`, `CYX`, `YX`); the labels both as stored and as `uint16`.
- Frame pairing: for each label frame i, the mean raw brightness on its cell outlines was taken on every raw frame
  j. The brightest j is i for 30 of 30 frames of movie1, 30 of 30 of movie2 (channel 1) and 11 of 11 of movie3
  (channels 0 and 2); with the label flipped upside down the outlines are no brighter than the rest.
- movie4 (`Composite_cropped.tif`, `images=3 channels=3`, no frames) opens as `cyx` (3, 558, 869) with a `yx`
  label, ids 0..1709. It is not a movie and is not in the example.

`notumMovie.zip::notumMovie/Ecad.tif` is the dataset's large movie: 1,475,750,013 B, 1,027,590,919 B deflated,
ImageJ 1.54f `images=178 slices=178`, pages of 2036 x 2036 uint16 in one run, no unit. Its header calls the frames
slices, so it opens as `zyx` (178, 2036, 2036) and a binding sets `axes: tyx`. It is not in the example binding:
a crop on a random frame fetches and inflates half the member on average, and Zenodo answered about one
request a minute while this was written. What was tested of it: it opens for 1,486,930 B (the zip's directory
and the member's first block) as `zyx`, and with `axes: tyx` as `tyx` (178, 2036, 2036) uint16;
`notumMovie/epics/Ecad_labels.tif` (ImageJ `images=178 frames=178`, float32, 172.97 nm) opens for 1 MiB as `tyx`
(178, 2036, 2036) with `dtype: uint16`, and its `frames=178` is what says the raw's 178 slices are frames. A 256
box of frame 0 of both cost 3 MiB, and frame 1 another 6 MiB of the raw; on frame 0 the raw is 575.8 on the
label's cell outlines and 228.7 off them (275.5 with the label flipped). Later frames were not read.

Checked against files written by tifffile over a local range server, through the harness's loader, as deflated
and stored members and plain files: a big-endian `TYX` uint8 movie and a ZSTD float32 label movie against their
source (every frame, boxes, single rows and columns, stepped, reversed and empty slices), `TCYX` and `TZCYX`
hyperstacks with and without `channel`, `CYX`, a single page, a `ZYX` stack with `axes: tyx`, tiled deflate
pages, a 48 MiB movie in a deflated member read at frames 2, 20, 5, 47, 46, 0, 33 (it fetched the packed bytes
once, in 5 requests, and the damaged copy raised at the CRC), a server without Range, and the errors: a `dtype`
too small, fractions, a `dtype` that is not one of the three, a file without an ImageJ header, a member that is
not in the zip (the error lists the zip's TIFFs), `channel` out of range, on a file without channels and not an
integer, `axes` of the wrong length or not ending in `yx`, and two urls.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
