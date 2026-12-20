# tiff-zip-member-time-series-i1231

Reads one TIFF (multi-page or single page) with `tifffile`, from a zip member (`<zip url>::<member>`) or a plain
URL, and presents it **whole, with its time axis**: a movie is one array with a `t` axis and every frame in it.
tifffile `TYX` (33, 100, 100) opens as `tyx` (33, 100, 100), `TCYX` as `tcyx`, `TZCYX` as `tzcyx`. Exactly one
URL per array, no glob: one movie is one array.

Why it exists: a time series is one array with a `t` axis (SPEC §2), never one time point of it and never a stack
whose planes are frames. The snippets before this one read a movie file at one time point
(`tiff-zip-member-timepoint`, `tiff-zip-member-timepoint-dtype-i1147`, both superseded by this one: same axis
mapping, `axes`, `channel`, `dtype`, voxel size and access, without their `t`) or present its frames as z planes.

- **Frame order.** The frames are in the order of the file's own page index, which is the order they were
  written in: in a plain multi-page TIFF frame i is page i, the i-th IFD of the file's chain (wherever its
  pixels lie in the file); in an ImageJ hyperstack and an OME-TIFF frame i is what the metadata give time index
  i (tifffile's `series[0]`). Nothing is taken from a file name. Frame i of a label file, or of a file paired
  with another (a retrace movie with its trace movie), is frame i of that file by the same index; the snippet
  opens one array and cannot compare two files, and the harness refuses a label whose length along t differs
  from its raw's.
- **A read names one frame**: `t` arrives as an index, with a box of rows and columns (and of planes and
  channels where the file has them). No page of another frame is read.
- **A file that does not name its axes is not guessed at.** A plain multi-page TIFF without ImageJ or OME
  metadata (tifffile `IYX` or `QYX`) does not say whether its pages are frames, planes or channels. Open
  without `axes` raises with what the file has and the values that fit; the binding then names them
  (`axes: tyx`) from the record. (The superseded snippets read such pages as z without being told.)
- **A file without a time axis** (ImageJ `ZYX`, `CYX`, a single page) is presented as it is: `zyx`, `cyx`, `yx`.
  A movie that ImageJ saved as slices (`images=96 slices=96`, tifffile `ZYX`) says z; `axes: tyx` reads it as
  the movie the record says it is.
- **`dtype` returns whole numbers stored in another type as unsigned integers** (a float32 label movie of
  instance or track ids, as ImageJ, Cellpose and TrackMate write them; a label has to be of an integer type).
  A read converts the rows it takes from the file and compares them with the stored values, number by number,
  over their whole width; it raises a `ValueError` when a value is not whole, is negative, NaN or infinite, or
  does not fit, with the values' range and the type to use:

  `<url>: page 3 has float32 values from 0.0 to 1081.0 in the rows read, which params.dtype uint8 would change;
  the smallest of uint8, uint16, uint32 that holds them is uint16`

  Nothing is rounded, clipped, wrapped or scaled. `open_array` reads no pixels, so it checks nothing.
- **Rows.** A page is read along its first axis (the image rows; the sample planes of a page that stores its
  samples in planes):
  - an uncompressed page whose strips lie one after the other: only the bytes of the rows asked for are read
    from the file, in either byte order;
  - a page compressed in strips (LZW, deflate, PackBits, with or without predictor): only the strips that hold
    the rows are read and decoded, with tifffile's own segment decoder;
  - a tiled page, a JPEG page, a compressed page with separate sample planes and a page with a missing strip
    are decoded whole by `tifffile` and then cut.
- **An ImageJ stack over 4 GB** has one IFD and the pixels of all pages behind it; its pages are found by their
  place in that run. Tested on a small file written that way, not on a real one over 4 GB.
- **Access.** A stored zip member or a plain file on a server that honours Range is opened with `io.open`
  (`access: plane`): the TIFF header, the IFDs and the rows asked for. A deflated member (or a server without
  Range / Content-Length) cannot be read in part: the snippet stages the whole file once with `io.fetch`
  (`access: file`) and reads rows from the local copy.
- **Axes.** tifffile's `series[0].axes`, mapped to `tczyx`: `T` → `t`, `Z` → `z`, `C`/`S` → `c`, `Y`, `X`. Size-1
  axes other than y/x are dropped and the file's order of the others is kept (`tzcyx`, `tyxc`). Any other
  letter (`I`, `Q`: pages the file does not name), or two letters mapping to one axis, fails at open and asks
  for `params.axes`. `c` is removed when `channel` is set.
- **Voxel size.** OME `PhysicalSize{X,Y,Z}` (with units), or ImageJ `unit` + `X/YResolution` + `spacing`.
  Otherwise `None` (plain TIFF resolution tags describe print size, not voxels). Time has no entry, and the
  frame interval (ImageJ `finterval`, OME `TimeIncrement`) is not read.
- **Byte order.** Arrays are returned in the native byte order; a big-endian file's values are unchanged.

## Params

Every param is chosen from the record and from this snippet's own errors; no other tool is needed.

- `axes` (optional): one `tczyx` letter per axis of tifffile's series after the size-1 non-y/x axes are
  dropped, in tifffile's order, including a `c` that `channel` collapses.
  - Needed for a file that does not name its pages. Open without it raises:

    `<url>: tifffile axes 'IYX' (33, 100, 100), float32: the file does not say what its 33 pages are (tifffile
    I: a multi-page TIFF without ImageJ or OME metadata that names them); set params.axes, one of 'tyx', 'zyx',
    'cyx': t when the pages are the frames of a movie, z the planes of a stack, c channels (from the record,
    with a reason in the binding)`

    Which of the three it is comes from the record (its `dimensionality`, its description of the files).
  - Needed for a file that names them wrongly: a movie saved by ImageJ as slices opens as `zyx` without it;
    the record says it is a movie, so `axes: tyx`.
  - Left out for a file whose own axes are right (ImageJ frames, OME `SizeT`).

  A wrong number of letters, a repeated letter, a letter outside `tczyx` or a value without y and x raises
  with the file's axes and shape. Give the reason in the binding's `reasons`.
- `channel` (optional int): 0-based index on the channel axis (tifffile `C`, or `S` for samples) of the one
  channel to present. Fails at open, naming the range (`channel is 0..1`), when the index is out of range, and
  when the file has no channel axis.
- `dtype` (optional; `uint8`, `uint16` or `uint32`): the unsigned integer type of the array, for a file that
  holds whole, non-negative numbers in another type. Leave it out for a file that is to be read as stored (a
  raw movie, an integer label). Choose the smallest of the three that holds the largest value the record
  states for the file; if the record is silent, bind `uint8`: the first read (`harness smoke`) raises with the
  values' range and the smallest type that holds them. Any other name raises at open with the three choices.

## Known limits

- **One file per array.** A series whose frames are separate files, or several movies end to end, is not read.
- **Paired files are matched by frame index only**; a label gets the `axes` and `channel` of the raw it goes with.
- **No relabelling.** Ids are returned as stored: in a tracked label movie an id is a track.
- Only `series[0]`; other series and pyramid levels are ignored.
- Only `uint8`, `uint16` and `uint32` for `dtype`.
- A generic multi-page TIFF (not ImageJ/OME/shaped) makes tifffile read every IFD at open. Over HTTP (a stored
  member, a plain URL) that costs every 1 MiB block that holds an IFD, the whole file when an IFD lies between
  the pages. A deflated member is fetched whole anyway.
- A deflated member costs its packed size once, whatever is read of it (up to 12.9 MB for one movie of the
  tested dataset).
- Columns are cut after the rows are read: a narrow box costs its rows at full width.
- `voxel_size_nm` units other than nm/µm/mm are treated as unknown.

## Example

`examples/zenodo-21744777-hs-afm-spider-trace-retrace.yaml`: Zenodo 21744777, raw high-speed AFM movies
(annexin A5 and VIPP1 on lipid bilayers) as 192 deflated TIFF members of one 652,710,175 byte zip, a trace and a
retrace movie per scan. The binding takes the Fig2e-f pair, each file a plain little-endian multi-page TIFF
(tifffile `IYX` (33, 100, 100) float32, no ImageJ or OME metadata, 1,327,104 bytes; each page two uncompressed
strips of 50 rows followed by its own IFD, so the pages are not one run: first pixels at byte 64, second IFD at
80274), as two raws `tyx` (33, 100, 100) float32 with `axes: tyx`, voxel size `None`, `access: file`.

Tested on that data:

- `harness smoke`: ok, shapes [33, 100, 100] and [33, 100, 100], no errors, 1,002,869 bytes fetched (the zip's
  directory and the two members); two warnings, `raw N: dtype float32 is not the record's ['unknown']` (the
  record had not read the files).
- `harness crop --n 4`: 4 crops made of a capacity of 66 (each a whole 100 x 100 frame: t 0, 29, 11, 19), none
  rejected, `source_access` file. `harness verify` of them reports one error per crop, `crop.json has no
  licence`, because the record block of the issue carries no `license`; with a licence added to the record copy
  all four verify. The crops show the scan lines along x.
- Every frame of six files, read whole and as a box through the snippet, equals tifffile's own decoding
  (`imread` of the fetched member): the bound pair, `Fig2h/dataset2/v100/raw/trace.tif` and `retrace.tif`, and
  `Fig1/raw/1Ch.tif` and `1ChRet.tif`.
- **The dataset has two kinds of file, both read with `axes: tyx`.** The Fig2e-f files are the plain kind
  above and are refused without `axes` with the message quoted under Params. The Fig2h and Fig1 files are
  big-endian ImageJ stacks that call their frames slices (`ImageJ=1.54g images=96 slices=96`, tifffile `ZYX`
  (96, 100, 100) and (16, 256, 255) float32, one strip per page, the IFDs at the end of the file): they open as
  `zyx` without `axes` and as `tyx` (96, 100, 100) and (16, 256, 255) with it. None states a pixel size
  (`unit` absent or blank).
- Frame i of a retrace file against frame i of its trace file (line-levelled, 7 x 7 mean): in Fig1 every one
  of the 16 trace frames correlates best with the retrace frame of the same index (mean 0.84, 0.69 one frame
  off), and flipped left-right or up-down the correlation is about 0.02 in size (0.32 as read, unsmoothed).
  In the bound Fig2e-f pair the sample is the same lattice in every frame, so the frames themselves do not
  tell (0.335 at the same index, 0.30 beside it); the change from one frame to the next does: of the 32
  differences, 26 correlate best with the retrace's difference of the same index (mean 0.19, -0.11 and -0.08
  one off). In `Fig2h/dataset2/v100` trace and retrace are anticorrelated at every lag (-0.51) and their
  differences barely correlate (0.03 at the same index, at most 0.02 in size elsewhere): that pair shows
  nothing either way. The values differ in kind between the files of a pair (Fig2e-f trace -0.92..1.05,
  retrace 5.83..8.99); the snippet returns them as stored.

Checked against files written by tifffile over a local range server, through the harness's loader: every frame
of a plain multi-page float32 movie written as the tested files are (two strips, then the page's IFD) in both
byte orders, as a deflated and as a stored zip member (whole frames, boxes, single rows and columns, stepped,
reversed and empty slices); the same file with the pixels of two pages swapped, which reads in IFD order; a
big-endian ImageJ stack of slices with and without `axes: tyx`; ImageJ `TYX` and `TZCYX` hyperstacks with and
without `channel` and their voxel sizes; an OME-TIFF `TCYX`; pages stored in many strips, LZW and deflate in
strips (with a predictor) and tiled; RGB movies with interleaved and separate samples; an ImageJ stack behind
one IFD; `dtype` on float32 ids and its errors (a value too large, fractions, a name that is not one of the
three); a 256 x 256 box of a 40 MiB movie by range for at most 2 MiB; a stack without time and a single page;
and the errors: no `axes` on a plain file, an `axes` of the wrong length, with a repeated letter or without y
and x, a `channel` out of range, not an integer or on a file without channels, two urls, an axis the array does
not have and a `t` out of range.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
