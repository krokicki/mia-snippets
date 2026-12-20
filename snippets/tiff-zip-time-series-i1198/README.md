# tiff-zip-time-series-i1198

Reads a **single-channel time series kept as TIFF** and presents it as **one array with a `t` axis**: `tzyx`, or
`tyx` where a frame is one plane. The files are members of a zip or plain urls, and a series is either

- **one TIFF that holds every frame** (an ImageJ hyperstack with `frames`, an OME-TIFF with `T`), or
- **one TIFF per frame**, none of them with a time axis of its own (Cell Tracking Challenge `man_track018.tif`,
  `t018.tif`, `mask018.tif`).

Written for `zenodo-15181497-parhyale-leg-regeneration-tracking` (Zenodo 15181497,
`Suppl_data_4_trafeoffs_analysis.zip`): the raw `4E.tif` is one deflated member, an ImageJ hyperstack of 145 time
points x 20 planes x 512 x 512 (1.5 GB, 450 MB packed), and its ground truth is 55 deflated members
`01_GT/TRA/man_track018.tif` .. `man_track072.tif`, one 20 x 512 x 512 stack for each of the frames 18 to 72. The
readers there were present a series as a `zyx` stack with the time points end to end
(`tiff-timelapse-nested-zip-glob-i887`) or one time point of it (`tiff-zip-member-timepoint`), which SPEC §2 does
not allow for a record with time.

## Binding

- **`urls`**: the files of one series, as `io` names them. A zip member is `<zip url>::<member>`; one glob url
  `<zip url>::<glob>` (fnmatch, `*` also crosses `/`) stands for every member it matches, and several member urls
  may be listed instead. A plain http url of a TIFF is taken too. macOS sidecars (`__MACOSX/`, `._*`) are never
  taken. One file with a time axis is a series by itself; several files, or one file without a time axis, are a
  file per frame.
- **`frames`** (optional): `'<first>-<last>'`, both kept, the run of frames the array holds, **counted as the
  source counts them**: the 0-based time point in a file that holds every frame, the number in the name of a file
  per frame. Frame 0 of the array is then `<first>`. Left out, the array holds every frame the source has.

  It is how a raw and a label that cover different frames get the same extent along t: the harness refuses a
  label whose extent differs from its raw's. In the example the label has files for frames 18 to 72 and the raw
  holds 0 to 144, so the raw is bound with `frames: 18-72` and the label without it; frame i of both is then
  frame 18 + i of the recording. The frames that are left out have no annotation: they are not presented as
  frames with an empty label.

No param needs `harness describe`. Every choice comes from the snippet's own errors, which `harness smoke` prints:

| binding | error |
|---|---|
| a glob that matches nothing, or the bare zip url | the zip's TIFF files, by folder with a count and an example when there are more than 40 |
| `frames` that does not fit | `the source has frames 0 to 144, the time points of …/4E.tif (ImageJ axes 'TZYX' shape (145, 20, 512, 512))`, or `frames 18 to 72, the last number in the names of 55 files (man_track018.tif to man_track072.tif)` |
| a number with no file between the first and the last | `the series has no file for frames 31, 32: the source has frames 18 to 72, …` |
| a glob over more than one series | each series as `…/SEG/man_seg<n>.tif (55 files)`, `…/TRA/man_track<n>.tif (55 files)` |

## The order of the frames

- **One file.** The frames are the file's time points in the file's own order: ImageJ `frames` x `slices` (z
  fastest), an OME-TIFF's `T` and `Z` through tifffile's series 0. Frame numbers are 0 to T - 1.
- **A file per frame.** A file's frame is the **last number in its name** (before the extension):
  `man_track018.tif` is frame 18. The files are put in the order of those numbers, never in the order their names
  sort in or the zip lists them (`f9.tif` comes before `f10.tif`). The names must be the same apart from that
  number (same folder, same text around it); two files with one number, a file without a number, or a number
  missing between the first and the last frame kept are refused. One file without a time axis is a series of one
  frame, the one its name gives (0 without a number).

That a number in a name is the frame of the raw is the dataset's convention, not something the files state: the
binding's `reasons` say where it comes from (here the CTC layout and `man_track.txt`, whose tracks run from
frame 18 to 72, and a measurement, below). Where the numbers count from another start than the raw's time
points, `frames` on the raw is the place to say so.

## The array

- `tzyx (T, Z, ny, nx)` when a frame has more than one plane, `tyx (T, ny, nx)` when it has one. A read names
  one frame (`t` is an index) and gets the box of planes, rows and columns it asks for.
- Values and dtype are the stored ones (any integer or float sample type), returned in native byte order. A
  palette is not applied. Files with channels (ImageJ `channels`, a `C` axis, RGB) are refused: one channel only.
- In a file-per-frame series the first frame's header gives the shape and dtype; every other file is checked
  against it when its frame is first read, and one that differs (or has a time axis) raises with both.
- `voxel_size_nm`: from ImageJ's `unit` with `XResolution`/`YResolution` and `spacing`, or OME `PhysicalSize*`;
  the first file's in a file-per-frame series. A plain TIFF's resolution tags are a print size and give nothing.
  None where the file states nothing (the CTC masks of the example).

## How it reads

- A file that `io.open` reads by range (a stored zip member, a plain url) is read in part: uncompressed planes
  that follow each other in the file by the rows a read asks for (`access` `chunk`), compressed pages one whole
  page at a time (`plane`).
- A **deflated zip member** cannot be read in part (`NeedsFetch`) and is staged whole with `io.fetch`, which
  inflates and CRC-checks it into the dataset cache:
  - the one file of a series **when the array is opened**, because its header lies inside the deflate stream:
    `access` is `file`. For `4E.tif` that is 450 MB once (82 s and 116 s from Zenodo in two runs); reads then take rows from
    the staged file and cost no network.
  - a frame's file **on the first read of that frame**: `access` is `frame`. Opening stages only the first frame
    kept (87 KB in the example); a frame costs its file once (about 87 KB each).
- Pages decoded for a read are kept (up to 64 MiB), so the reads of a box of planes decode a page once; the files
  of the 8 frames read last stay open.

## Limits

- One channel; one series per array; a file per frame has the first frame's shape and dtype.
- No zip inside a zip (`tiff-timelapse-nested-zip-glob-i887` reaches those, but presents no t axis); it is not
  superseded here for that reason.
- A deflated file that holds every frame is fetched whole even for one frame.
- A series whose pages lie in other files (multi-file OME-TIFF), or with several axes besides time before y and
  x, is refused with tifffile's axes and shape.
- Frames without a file are never invented: a label that covers part of a recording is paired by limiting the
  raw with `frames`, not by padding the label.

## Tested on

`examples/zenodo-15181497-parhyale-leg-regeneration-tracking.yaml`: raw `4E.tif` with `frames: 18-72` and label
`01_GT/TRA/man_track*.tif`, both `tzyx (55, 20, 512, 512)` uint16.

- Raw reads (40 random 256 x 256 patches, a box of 8 planes with a step, whole frames) equal
  `tifffile.memmap` of the staged file at `[18 + t, z]`; all 55 label frames equal `tifffile.imread` of
  `man_track{18 + t:03d}.tif`.
- That the number in a label's name is the raw's time point was measured: the raw's mean under a label frame's
  ids, over the raw's mean, is highest at the raw frame of the same number and falls off on both sides (label
  018: 4.89 at raw 18, 4.50 / 4.46 at 17 / 19, 2.57 at 0; label 038, 058 and 072 alike), and flipping the label
  along z, y or x drops it to 1.5 - 2.1.
- The other layouts (a stored member read by range, an OME-TIFF with T and Z, a `tyx` movie, files out of name
  order, the errors above) were run on synthetic zips over the harness's range server.
- `harness smoke` from an empty cache: ok, both arrays `[55, 20, 512, 512]`, 451,554,787 bytes fetched, 82 s.
  `harness crop --n 4` made 4 crops (two placed on an annotation, two at random; frames 19, 35, 37, 43), and
  `harness verify` passes them once the record has a licence (the issue's record block carries none).
