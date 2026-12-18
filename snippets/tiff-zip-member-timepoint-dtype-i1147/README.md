# tiff-zip-member-timepoint-dtype-i1147

Reads one TIFF (multi-page or single page) with `tifffile`, from a zip member (`<zip url>::<member>`) or a
plain URL, **at one timepoint** (`t`) and, with `dtype`, **as unsigned integers**. Exactly one URL per array, no
glob. An `Array` has no time axis, so a time-lapse file is presented with `params.t` fixed on its time axis:
tifffile `TYX` (64, 1024, 1024) opens as `yx` (1024, 1024), `TCYX` as `cyx`, `TZCYX` as `zcyx`.

Why it exists: ImageJ and the tools around it (Cellpose and TrackMate here) write a label movie as 32 bit
floats that hold whole numbers, one page per frame. A label array has to be of an integer type and has no time
axis. Of the snippets before this one, those with a `t` (`tiff-zip-member-timepoint`,
`tiff-pages-staged-frame-i853`) return the file's float32 (`label 0: dtype float32 is not an integer type`),
and those with a converting `dtype` (`tiff-zip-member-dtype-i351`, `tiff-zip-member-box-i733`) refuse the `T`
axis or can only call the frames z planes, which is wrong for a 2D time-lapse. This snippet does both, and
reads no more of a frame than the rows it is asked for.

Without `dtype` it presents the same array as `tiff-zip-member-timepoint` (same axis mapping, `t`, `channel`,
`axes`, voxel size and access), so a raw movie and its label movie can be bound through the one snippet.

- **`dtype` returns whole numbers stored in another type as unsigned integers.** A float32 frame of ids read
  with `dtype: uint16` is a `uint16` array of the same numbers. Nothing is rounded, clipped, wrapped or scaled.
- **The check.** A read takes rows of the frame from the file (see Rows), converts the part of them that
  belongs to the array and compares it with the stored values, number by number. It raises a `ValueError` when
  any value is not whole, is negative, is NaN or infinite, or is larger than the type holds. The message gives
  the range of the values and the type to use instead:

  `<url>: page 32 has float32 values from 0.0 to 1081.0 in the rows read, which params.dtype uint8 would
  change; the smallest of uint8, uint16, uint32 that holds them is uint16`

  or, for values that no unsigned type holds (fractions, negative numbers, NaN), `none of uint8, uint16, uint32
  holds them; leave params.dtype out to get them as stored`, after the count of the values that are not whole
  or not finite.
- **What a read checks.** The whole width of every row it asks for (columns are cut after the check), at the
  one `t` and, with `channel`, the one channel of the array. A value a read returns has always been checked. A
  bad value in a row, a frame or a fixed-away channel that no read asks for is not seen, and `open_array` reads
  no pixels, so it checks nothing.
- **Any stored type.** `dtype` applies to float, signed and unsigned integer and 1-bit (bool) pages by the same
  rule. A file already in the named type is returned as it is. Complex samples fail at open.
- **Rows.** A page is read along its first axis (the image rows; the sample planes of a page that stores its
  samples in planes):
  - an uncompressed page whose strips lie one after the other (what ImageJ and tifffile write): only the bytes
    of the rows asked for are read from the file, in either byte order. A 256 row box of a 1024 x 1024 float32
    page costs 1 MiB, on at most two of `io`'s 1 MiB blocks, of the page's 4 MiB;
  - a page compressed in strips (LZW, deflate, PackBits, with or without predictor): only the strips that hold
    the rows are fetched and decoded, with tifffile's own segment decoder;
  - a tiled page, a JPEG page, a compressed page with separate sample planes and a page with a missing strip
    are decoded whole by `tifffile` and then cut.

  The values are the same either way. No page of another timepoint (or, of a `TCYX` file, of a channel not
  asked for) is read.
- **An ImageJ stack over 4 GB** has one IFD, and the pixels of all pages follow it without one. Its pages are
  found by their place in that run (first page's offset + page number x page size), so it is read like any
  other uncompressed stack; open raises when the file is shorter than its pages. Tested on a small file
  written that way (`tifffile.imwrite(..., imagej=True, truncate=True)`), not on a real one over 4 GB.
- **Access.** A stored zip member or a plain file on a server that honours Range is opened with `io.open`
  (`access: plane`): the TIFF header, the IFDs tifffile needs and the rows asked for. A deflated member (or a
  server without Range / Content-Length) raises `NeedsFetch`; the snippet then stages the whole file with
  `io.fetch` (`access: file`), every timepoint included.
- **Axes.** tifffile's `series[0].axes`, mapped to `tczyx`: `T` → `t`, `Z`/`Q`/`I` → `z`, `C`/`S` → `c`, `Y`,
  `X`. Size-1 axes other than y/x are dropped and the file's order of the others is kept. Any other axis, or
  two letters mapping to the same axis, fails at open with the file's axes, shape and dtype in the message,
  asking for `params.axes`. The `t` axis is then removed (fixed at `params.t`), and so is `c` when `channel` is
  set.
- **Time axis.** Not presented; the frame interval (ImageJ `finterval`, OME `TimeIncrement`) is not read.
- **Voxel size.** OME `PhysicalSize{X,Y,Z}` (with units), or ImageJ `unit` + `X/YResolution` + `spacing`.
  Otherwise `None` (plain TIFF resolution tags describe print size, not voxels): a label movie that ImageJ
  saved without calibration has `None` beside a raw that states its pixel size.
- **Byte order.** Arrays are returned in the native byte order; a big-endian file's values are unchanged.

## Params

Every param is chosen from the record and from this snippet's own errors; no other tool is needed. An open
without params on a time-lapse file raises with the file's axes, shape, dtype and the range of `t`:

`<url>: tifffile axes 'TYX' (64, 1024, 1024), float32 has 64 timepoints and an Array has no time axis; set
params.t, the 0-based timepoint to present (0..63, with a reason in the binding)`

- `t` (optional int): 0-based index on the time axis.
  - Time axis longer than 1: **required**. Without it open raises as above, rather than pick a timepoint
    silently. Out of range raises, naming the range.
  - No time axis longer than 1 (a file without `T`, or with one frame, whose size-1 axis is dropped): must be
    left out; open raises if it is set.

  A label gets the same `t` as the raw it pairs with; the snippet opens one array and cannot check that. Give
  the reason for the chosen timepoint in the binding.
- `dtype` (optional; `uint8`, `uint16` or `uint32`): the unsigned integer type of the array, for a file that
  holds whole, non-negative numbers in another type. Leave it out for a file that is to be read as stored (a
  raw movie, an integer label). Choose the smallest of the three that holds the largest value the record
  states for the file (`value_range`; 255 → `uint8`, 1081 → `uint16`). If the record is wrong or silent, bind
  `uint8`: the first read (`harness smoke`) raises with the values' range and the smallest type that holds
  them. A frame with larger ids than the one tried raises the same way at its read, never returns changed
  ids. Any other name raises at open with the three choices and the file's axes, shape and dtype.
- `channel` (optional int): 0-based index on the channel axis (tifffile `C`, or `S` for samples) of the one
  channel to present. Fails at open, naming the range, when the index is out of range, and when the file has
  no channel axis.
- `axes` (optional): one `tczyx` letter per axis of tifffile's series after the size-1 non-y/x axes are
  dropped, in tifffile's order, including the `t` that `t` fixes and a `c` that `channel` collapses. Use it
  only when the file's own axes are wrong or unnamed (a time-lapse saved as a plain multi-page TIFF, which
  tifffile reports as `IYX` or `QYX` and this snippet would read as `zyx`: `axes: tyx`), and give the reason in
  the binding's `reasons`. A wrong number of letters raises with the file's axes and shape.

## Known limits

- **One timepoint per bound array.** To crop several timepoints of a time-lapse, list the file several times
  in the binding's `raw` (and its label alongside), each with its own `t`. A deflated member is downloaded
  once per job, but each bound array opens it again.
- **Raw and label timepoints are matched by index only.**
- **No relabelling.** Ids are returned as stored: in a tracked label movie an id is a track, the same in every
  frame, not a number from 1 to the count of objects in the frame.
- Only `series[0]`; other series and pyramid levels are ignored.
- Only `uint8`, `uint16` and `uint32`; ids over 4294967295 or negative ids are refused, not remapped.
- A generic multi-page TIFF (not ImageJ/OME/shaped) makes tifffile read every IFD at open; over HTTP that can
  cost one 1 MiB block per IFD when IFDs are spread through the file (`tiff-pages-staged-frame-i853` stages
  such a file whole instead).
- Columns are cut after the rows are read: a narrow box costs its rows at full width.
- `voxel_size_nm` units other than nm/µm/mm are treated as unknown.
- No z run (`z_first`/`z_last` of `tiff-zip-member-2`) and no one-hot collapse of channels to class ids.

## Example

`examples/s-biad1377-mdck-wound-healing-nuclei-tracking.yaml`: BioImage Archive S-BIAD1377, MDCK wound healing
movies (64 frames, 2 channels, 1024 x 1024) with Cellpose nuclei labels coloured by TrackMate track index, as
plain files on `ftp.ebi.ac.uk`. The binding takes frame `t: 32` of `MAX_CTRL_Wound3_project.tif` (big-endian
ImageJ hyperstack, tifffile `TCYX` (64, 2, 1024, 1024) uint16, 268,459,522 bytes) as `cyx` (2, 1024, 1024)
uint16 with voxel size y 602.93, x 602.93 nm from the ImageJ metadata, and the same frame of
`LblImg_MAX_CTRL_Wound3_project_denoised.tif` (big-endian ImageJ time series, `TYX` (64, 1024, 1024) float32,
268,447,989 bytes, one uncompressed strip per page) with `dtype: uint16` as `yx` (1024, 1024) uint16.

Tested on that data:

- `harness smoke`: ok, raw shape [2, 1024, 1024], label shape [1024, 1024], no errors, 5,279,479 bytes
  fetched; one warning, `label 0: dtype uint16 is not the record's ['float32', 'unknown']`, which is the
  conversion this snippet is for.
- `harness crop --n 4` (4 crops made, none rejected for content or for being unlabelled, 10,522,359 bytes
  fetched) and `harness preview`: the label outlines lie on the nuclei of the raw crops. `harness verify` of
  those crops reports one error per crop, `crop.json has no licence`, because the record block of the issue
  carries no `license`; with a licence added to the record copy all four crops verify.
- Frames 0, 32 and 63 of both label movies (Wound3 and Wound4), read whole through the snippet as uint16,
  equal the float32 pages `tiff-zip-member-timepoint` returns (tifffile's own decoding) and the file's raw
  bytes at `2327 + t x 4194304` read as big-endian float32. Frame 32 of Wound3 has 446 nonzero ids, 0..1081
  (the record: 447 whole values 0..1081); the largest id seen is 1187 in Wound3 (t 63) and 1969 in Wound4
  (t 63), all within uint16. Opening a label movie costs 1,061,109 bytes (the first block and the IFDs at the
  end of the file) and a 256 x 256 box of a frame 2,097,152 bytes (its 256 rows, 1 MiB, on two blocks).
- Label against raw at `t: 32`, whole frames: the mask `label > 0` correlates 0.72 with raw channel 1 (the
  nuclei) and 0.12 with channel 0; flipped up-down, left-right or transposed it correlates 0.21 or less with
  either, and against raw frames 31 and 33 it correlates 0.49 and 0.47 with channel 1. So the frame is read
  the right way up and `t` counts the same frames in both files.
- `dtype: uint8` on frame 32 raises with the message quoted above, no `t` and `t: 64` raise naming `0..63`, and
  `dtype: uint16` on the N2V-denoised float movie (`MAX_CTRL_Wound3_project_denoised.tif`, read at `t: 32`
  without `dtype` as `cyx` float32) raises `4096 of 4096 not whole numbers`.
- The raw frame read through this snippet equals the one `tiff-zip-member-timepoint` reads.

Checked against files written by tifffile over a local range server, through the harness's loader: every `t`
of a big-endian ImageJ `TYX` float32 movie against the source data (whole frames, boxes, single rows and
columns, stepped, reversed and empty slices), the bytes fetched for a box (the rows, not the page), stored and
deflated zip members, `TCYX` and `TZCYX` hyperstacks with and without `channel` against
`tiff-zip-member-timepoint`, an OME-TIFF, plain multi-page files with `axes: tyx` stored uncompressed in many
strips, LZW and deflate in strips (with a predictor), tiled, with samples per pixel and in separate planes, an
ImageJ stack behind one IFD, stored types uint8, int16, int32, uint32 and float64 in both byte orders, and the
errors: a fraction, a negative number, a NaN, a value too large for the type, a missing, out-of-range or
non-integer `t`, `t` on a file without a time axis, a `channel` out of range, an `axes` of the wrong length and
a `dtype` that is not one of the three.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
