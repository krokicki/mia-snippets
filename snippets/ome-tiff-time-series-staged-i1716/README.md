# ome-tiff-time-series-staged-i1716

Reads **one OME-TIFF time-lapse file as one array with a `t` axis**, the whole series, one frame per read:
**opened by range, staged whole at its first pixel read**. Exactly one plain URL per array; no zip member, no
glob.

Why it exists: `ome-tiff-time-series-i1290` presents the same array and finds each page with
`tif.pages[index]` over `io.open`. A TIFF has no table of its pages: each IFD points at the next, and a file
written page after page keeps them between the pages' data, so the page of a late frame is reached through one
1 MiB range request per block in front of it, one after the other. On a 273 MB file of this dataset one frame
at t=258 of 516 cost 131 MB at 0.38 MB/s, and a crop job was killed at 120 minutes. `ome-tiff-staged-i576`
stages such a file whole, but at open, and presents one image without `t`. This reader keeps the array of
i1290 and never looks a page up by range:

- **open** reads the first page's tags and the OME-XML by range and stages nothing, so a binding of many
  files opens for about a block or two each;
- **the first read of pixels** of a file stages it whole with `io.fetch` (requests of 8 MiB, several at once)
  and keeps the local copy open; every read walks the IFDs on disk.

Bind it where the files are large page-after-page series and the host serves whole files fast. For a small
file, or one whose reads stay near its start, i1290 costs less; it also reads zip members. Neither supersedes
the other.

## What the array is

- **Axes** are `t`, `c`, `z`, `y`, `x`, in that order whatever order the file stores its planes in. `t` is
  always there, with the OME-XML's `SizeT` frames (1 for a file that is no series); `c` and `z` are there
  where `SizeC` or `SizeZ` is more than 1. A four-channel movie is `tcyx`, a label movie `tyx`, a movie of
  volumes `tzyx` or `tczyx`.
- **dtype** is the OME-XML's `Pixels Type` (`uint8`, `uint16`, `uint32`, `int8`, `int16`, `int32`, `float` as
  float32, `double` as float64, `bit` as bool), unchanged. A label movie stored as floats is not converted.
- **Voxel size** is `PhysicalSizeX`, `PhysicalSizeY` and `PhysicalSizeZ` of the `Pixels` element in nm (unit
  µm when `PhysicalSize?Unit` is absent, OME's default). An axis with no value, a value that is not positive
  or a unit that is not a length (`pixel`, `reference frame`) has no entry; `None` when no axis has one.
- **Access** is `file`: a read of pixels costs the file, because its pages are found on the local copy only.

## The order of the frames

It is the file's own, read from the OME-XML in the first page's ImageDescription, and nothing is sorted or
counted by this reader in any other way:

- each `TiffData` element of the Image's `Pixels` names a run of pages (IFDs of the file's main chain): it
  starts at page `IFD` (0 when absent) with the plane at `FirstT`, `FirstC`, `FirstZ` (0 when absent) and
  holds `PlaneCount` planes (1 when only `IFD` is given, every plane that follows when neither is);
- within a run the planes follow each other in `DimensionOrder`, whose third letter runs fastest: under
  `XYZCT` the pages run z within c within t, under `XYTCZ` t within c within z.

Frame `i` of the array is the planes whose T index is `i`. A label file's frame `i` is its raw file's frame
`i` when both state the same `SizeT`, because each is read by its own T index; the harness refuses a label
whose `t`, `z`, `y` or `x` extent differs from its raw's. Which label file belongs to which raw file is the
binding's (`pairs_with`), from the record: this reader joins no files.

## What a read costs

- **Open** reads the first page's tags and the OME-XML by range, and decodes no pixels. On the tested raws
  that is two 1 MiB blocks, the first and the last of the file (the writer put the XML at the end): 1.6 MB
  of the 273 MB file, 1.1 MB of the 2.6 GB one, 78 MB for all 74 files of the binding. A file shorter than a
  block is read whole by that.
- **The first read of pixels** of an array fetches its file whole, whatever its size, and the job's byte cap
  is charged the file: a file larger than what the job has left raises `BudgetExceeded` at that read, before
  anything is fetched. A staging that fails in transit (a dropped connection, a timeout, a 5xx such as a
  proxy's 502, a 429) is tried again after 15, 60 and 120 s; any other error is raised at once. The blocks
  that opening read by range are fetched again with the file (at most two blocks a file).
- **Later reads** cost no bytes. For each plane the region covers, the page is found by following the IFDs
  on disk from the last one seen, its tags are read once and kept, and only the strips or tiles the box
  touches are decoded with tifffile's segment decoder (uncompressed, deflate, LZW, PackBits, zstd and the
  others tifffile decodes, with or without predictor, either byte order, classic and BigTIFF). A JPEG page
  is decoded whole and cut. A strip or tile with no bytes (offset or count 0) reads as zeros.
- **Each page is checked when it is first read** against the OME-XML: its height, width and dtype are those
  the `Pixels` element states and it has one sample per pixel. A page that differs raises and names both.
  The staged file is checked to be the one that was opened: its first page carries the same OME-XML.
- **A host without Range** (or without a length), where `io.open` raises `NeedsFetch`, has its file staged
  at open instead: nothing of it can be read in part.

## Params

- **`image`** (optional): the 0-based index of the OME Image to present, for a file that holds several.
  How to choose it: bind without it. A file with one Image opens. A file with several raises and lists them,
  which is the choice to make:

  `<url>: the file holds 2 OME Images; set params.image, the 0-based index of the one to present (with a
  reason in the binding): 0: 'movie' T=4 C=1 Z=1 Y=20 X=30 uint8; 1: 'second' T=7 C=2 Z=1 Y=10 X=12 uint16`

  An index the file does not have raises with the same list. A label takes the Image with the sizes of its
  raw (T, Z, Y, X).

There is no param for a channel, a time point or an axis override: the array has every channel and every
frame, and its axes are what the OME-XML states.

## What it does not read (each raises at open and says what the file is)

- a zip member or a glob (`::` in the URL): `ome-tiff-time-series-i1290` reads a zip member;
- a TIFF without OME-XML (an ImageJ hyperstack, a plain multi-page TIFF): the error quotes the start of the
  first page's ImageDescription. Such a file states its frames in another way, and this reader does not guess;
- a multi-file OME-TIFF, where a `TiffData` names another file by `UUID`/`FileName`, and a `BinaryOnly` file
  whose metadata is in a companion file. A `UUID` that is the file's own (the root element's `UUID`, or a
  `FileName` equal to the URL's file name, which is its last path part or the one before it, as in Zenodo's
  `.../files/<name>/content`) is this file;
- pages with several samples per pixel (`Channel SamplesPerPixel` other than 1, RGB);
- an Image without any `TiffData` element (`MetadataOnly`, `BinData`), a `DimensionOrder` or `Type` OME does
  not define, and complex types.

A plane that no `TiffData` element names a page for, or whose page the file does not have (a truncated file,
a `SizeT` larger than the pages written), opens and raises when that plane is read, naming the plane
(`plane t=5 c=0 z=0 is page 5 by the OME-XML, and the file has no such page (it has 4)`). A `TiffData`
whose First indices lie outside the sizes is skipped: ImageJ leaves such elements behind when it crops.
OME `Modulo` annotations (an axis folded into another) are not unfolded, and SubIFDs (pyramid levels) are not
offered as scales.

## Known limits

- A job pays for every file it samples, whole: this dataset's raws are 0.27 to 3.2 GB, so a job with a 5 GB
  cap reads crops from one or two of the large ones. The harness draws 8 crops in a volume before it draws
  the next (`file` access), and a cached file costs nothing in a later job.
- The local copy lies in the job's cache for as long as the harness keeps it; the array holds one open file
  handle per staged file.

## Tested on

`zenodo-25391882-a549-pyroptosis-onset-timelapse` (Zenodo 25391882): 37 regions, each a raw
`<region>_image.ome.tif` and a mask `<region>_onset_mask.ome.tif` at
`https://zenodo.org/api/records/25391882/files/<name>/content`. All BigTIFF written by tifffile, uint8, one
grey page per plane, ADOBE_DEFLATE strips without predictor (2 strips of 400 rows in the 655 px files, 12 of
148 rows in the 1762 px ones), each IFD after its page's data. The OME-XML of all 74 files, read through
this snippet's open: one Image, one `<TiffData IFD="0" PlaneCount="SizeT*SizeC"/>`, no UUID,
`DimensionOrder` `XYZCT` in the raws and `XYCZT` in the masks, no PhysicalSize; raw and mask of every region
state the same SizeT, SizeY and SizeX. Raws are `tcyx`, 310 to 1000 frames of 4 or 5 channels, 655 to
1762 px square; masks `tyx`.

Times and bytes, through the harness's `io` from a cluster node (2026-12-20):

| read | bytes | time |
| --- | --- | --- |
| open `rep6__0203-ST__x_0-655_y_0-655_image.ome.tif` (516x4x655x655, 273 MB) | 1,603,361 | 1.4 s |
| its frame t=0, a 256 px box of 4 channels: the first read, which stages the file | 273,184,545 | 21.7 s |
| its frames t=258 and t=515, a box and then the whole frame each | 0 | 0.2 s each |
| open `rep2__0203-ST__x_0-1762_y_0-1762_image.ome.tif` (310x5x1762x1762, 2.62 GB) | 1,085,420 | 3.2 s |
| its frame t=300, a 256 px box of 5 channels: the first read, which stages the file | 2,623,573,996 | 211.9 s |
| its frame t=300 whole (5x1762x1762), then t=5 and t=309, box and whole frame | 0 | 0.04 to 0.1 s each |

That is 12.4 MB/s for the frame the range reader could not afford (page 1500 of 1550, behind 2.6 GB of
pages), against 0.38 MB/s for the IFD walk by range.

What was read was compared with tifffile's own reading of the staged files (`series[0]`, which is `TCYX` or
`TYX` of the same shape): in the small raw 39 whole frames (t=0, t=515 and 37 drawn at random) and 100
random boxes (one channel, any rows with a step of 1 to 3, any columns); in the large raw 14 whole frames
(t=0, t=309 and 12 at random) and 100 boxes; in the two masks of those regions 364 and 32 whole frames and
100 boxes each. All equal. `harness smoke` of the example binding: `ok`, no warnings, 74 arrays, 824,684,291
bytes (the opens and raw 0, a 1000-frame file staged whole for the patch).

The variants this dataset does not have were tested on files written with tifffile and served by the
harness's range server: a z axis written `TZCYX` (presented `tczyx`), tiles, LZW with predictor, uint16,
PhysicalSize in µm, a file of one plane, two Images in a file (the error's list and `image`), RGB pages, a
file that is not OME-TIFF, a `SizeT` larger than the pages written, a host that ignores Range (staged at
open), and a staging that fails twice in transit before it succeeds. The same test shows that opening a
14 MB file fetches at most two blocks, that the first read fetches the file, and that later reads and a
second array of the same file fetch nothing.
