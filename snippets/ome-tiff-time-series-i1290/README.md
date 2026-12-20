# ome-tiff-time-series-i1290

Reads **one OME-TIFF time-lapse file as one array with a `t` axis**: the whole series, one frame per read.
Exactly one URL per array, a plain URL or a zip member (`<zip url>::<member>`), no glob.

Why it exists: a time series is one array with a `t` axis (SPEC §2), and the TIFF readers before this one
present a time-lapse file either at one time point (`tiff-zip-member-timepoint`,
`tiff-zip-member-timepoint-dtype-i1147`, `tiff-shaped-axes-i1043`) or as a stack whose z planes are the frames
(`tiff-timelapse-stacks-http-glob-i938`). For an OME-TIFF with SizeT > 1 this is the reader to bind.

## What the array is

- **Axes** are `t`, `c`, `z`, `y`, `x`, in that order whatever order the file stores its planes in. `t` is
  always there, with the OME-XML's `SizeT` frames (1 for a file that is no series); `c` and `z` are there
  where `SizeC` or `SizeZ` is more than 1. A two-channel movie is `tcyx`, a label movie `tyx`, a movie of
  volumes `tzyx` or `tczyx`.
- **dtype** is the OME-XML's `Pixels Type` (`uint8`, `uint16`, `uint32`, `int8`, `int16`, `int32`, `float` as
  float32, `double` as float64, `bit` as bool), unchanged. A label movie stored as floats is not converted.
- **Voxel size** is `PhysicalSizeX`, `PhysicalSizeY` and `PhysicalSizeZ` of the `Pixels` element in nm (unit
  µm when `PhysicalSize?Unit` is absent, OME's default). An axis with no value, a value that is not positive
  or a unit that is not a length (`pixel`, `reference frame`) has no entry; `None` when no axis has one.
- **Access** is `plane` for a file read by range (`io.open`), `file` for a deflated zip member or a server
  without Range, which `io.fetch` takes whole.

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

- **Open** reads the first page's tags and the OME-XML, and decodes no pixels. On the tested raw file that is
  the first 1 MiB block of its 8.3 MB (the XML is 0.5 MB, with a `Plane` element per page); the label file is
  0.6 MB, less than one block.
- **A read** takes, for each plane its region covers, that plane's page: its tags, then only the strips or
  tiles the box touches, decoded with tifffile's segment decoder (uncompressed, deflate, LZW, PackBits, zstd
  and the others tifffile decodes, with or without predictor, either byte order, classic and BigTIFF). A JPEG
  page is decoded whole and cut. A strip or tile with no bytes (offset or count 0) reads as zeros.
- **Finding a page** in a TIFF means following the chain of IFDs from the last one seen, so the first read of
  frame `t` reads the IFDs before it. Where a writer puts each IFD beside its page (tifffile does, as in the
  tested files) that touches the 1 MiB blocks in front of the frame: reading the last frame of an 8 MB file
  first costs the file. The harness caches the blocks, and a file is read at most once.
- **Each page is checked when it is read** against the OME-XML: its height, width and dtype are those the
  `Pixels` element states and it has one sample per pixel. A page that differs raises and names both.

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

- a TIFF without OME-XML (an ImageJ hyperstack, a plain multi-page TIFF): the error quotes the start of the
  first page's ImageDescription. Such a file states its frames in another way, and this reader does not guess;
- a multi-file OME-TIFF, where a `TiffData` names another file by `UUID`/`FileName`, and a `BinaryOnly` file
  whose metadata is in a companion file. A `UUID` that is the file's own (the root element's `UUID`, or a
  `FileName` equal to the URL's file name) is this file;
- pages with several samples per pixel (`Channel SamplesPerPixel` other than 1, RGB);
- an Image without any `TiffData` element (`MetadataOnly`, `BinData`), a `DimensionOrder` or `Type` OME does
  not define, and complex types.

A plane that no `TiffData` element names a page for, or whose page the file does not have (a truncated file,
a `SizeT` larger than the pages written), opens and raises when that plane is read, naming the plane
(`plane t=5 c=0 z=0 is page 10 by the OME-XML, and the file has no such page (it has 10)`). A `TiffData`
whose First indices lie outside the sizes is skipped: ImageJ leaves such elements behind when it crops.
OME `Modulo` annotations (an axis folded into another) are not unfolded, and SubIFDs (pyramid levels) are not
offered as scales.

## Tested on

`s-biad3676-ecoli-dormancy-exit-mother-machine` (BioStudies S-BIAD3676), trench 0, both written by tifffile
with `<TiffData IFD="0" PlaneCount="…"/>` and `DimensionOrder="XYZCT"`, one deflated strip per page:

- raw `ome_tiff/images/trench_0000.ome.tif`: 1,442 pages, `tcyx` (721, 2, 164, 34) uint16, channels PC and
  mCherry, 107.87 nm in y and x;
- label `ome_tiff/hypothesis_16_labels/trench_0000_hypothesis_16_labels.ome.tif`: 721 pages, `tyx`
  (721, 164, 34) uint8, ids 0..14.

Every frame of both, read one frame at a time, equals tifffile's own reading of the whole file
(`series[0].asarray()`), and so do 200 random boxes of each. The channel order within a frame shows in the
data: the OME-XML's description says mCherry was acquired at frames 0, 10, 20, … 720 with zero placeholders
between, and channel 1 of the array is nonzero on exactly those 73 frames and zero on the other 648, while
channel 0 (PC) is zero on none. The masks of label frame `t` drawn over PC frame `t` outline its cells (looked
at for t = 0, 150, 400 and 720), and the correlation of the mask of frame `t` with the PC image of frame
`t + d` has its extreme at `d = 0`, rising evenly to both sides (d = ±1, ±3, ±10, ±30).

The variants this dataset does not have were tested on files written with tifffile: every `DimensionOrder`
tifffile writes (`XYZCT`, `XYCZT`, `XYCTZ`, `XYZTC`) and a rewritten `XYTCZ`, a z axis, tiles, several strips
per page, LZW and deflate with predictor, big-endian files, BigTIFF, float and signed types, a JPEG page, two
Images in a file, one `TiffData` element per plane with the pages in reverse order, a `TiffData` without
attributes, and each error above.
