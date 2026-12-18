# hdf5-yeaz-frame-mask-i1105

Reads **one frame of a YeaZ mask file** with `h5py`, from a zip member (`<zip url>::<member>`) or a plain URL
(https, public `s3://`), and presents it as a `uint32` label with axes `yx`. Exactly one URL per array, and one
array per frame.

YeaZ (the yeast segmentation and tracking tool) writes the masks of a time-lapse into one HDF5 file: a group
per field of view (`FOV0`, `FOV1`, ...) holding one 2-D dataset per frame (`T0`, `T1`, ...), stored (y, x). A
pixel is 0 for the background or the number of the cell it lies in, and tracking keeps a cell's number from
frame to frame. The file has no attributes: it states no voxel size and no axis names.

It was written for `zenodo-18670420-yeaz-lyn-yeast-tracking-lineage`, whose mask files store this one kind of
frame in five dtypes, two of them mixed inside one file, so that a frame bound as a label was refused by
`harness smoke` as soon as it was not one of the first (`label 1: dtype float64 is not an integer type`).

## What it does

- **Every frame is `uint32`**, whatever it is stored as (uint16, float64, int16, int32, int64 here; any
  integer, float or boolean type). The frames of one movie are then labels of one type. Values are handed on
  unchanged.
- **Every block a read returns is checked** before it is returned: each value must be a whole number from 0
  to 4294967295. A fraction, a NaN, an infinity, a negative number or a larger one is refused with the values
  that were met; nothing is rounded, clipped or mapped. From a synthetic file, through the loader:

  ```
  ValueError: frame 'FOV2/T0' (float64) is no mask of cell numbers: 4 of 2000 values in the region read are
  not whole numbers 0..4294967295: -inf, -2.0, 0.5, nan. A YeaZ mask holds 0 for the background and the
  number of its cell elsewhere; a fraction, a NaN or a negative value has no meaning there and is not
  rounded, clipped or mapped to one
  ```

  **Negative values.** A YeaZ mask has no use for one, and none of the 24 mask files of zenodo-18670420 holds
  one, the int16 file among them (table below). So a negative value is given no meaning (not background, not
  "ignore") and is refused like a fraction. A file that turns out to use one needs a reader that knows what
  its writer meant.
- **A `key` that is missing, or names no frame of the file, is refused with the file's frames**: each field
  of view, how many frames it has, their shape, and the stored dtype of each run of consecutive frames. Every
  frame is counted, however many there are. In `harness smoke`, for `colony001_segmentation.h5` bound without
  a key and with `FOV0/T181`:

  ```
  ValueError: params.key is needed: the frame to read, as its HDF5 path FOV<n>/T<t>, e.g. 'FOV0/T0' (a label
  takes the T of the raw frame it pairs with). The file's frames (key FOV<n>/T<t>; stored dtype and shape
  [y, x]): FOV0: 181 frames, each [650, 650]: T0..T7 uint16, T8..T180 float64

  KeyError: "no frame 'FOV0/T181' in the file. The file's frames (key FOV<n>/T<t>; stored dtype and shape
  [y, x]): FOV0: 181 frames, each [650, 650]: T0..T7 uint16, T8..T180 float64"
  ```

  A gap in the numbering starts a new run (`T0..T4 uint16, T6..T9 uint16`), frames of different shapes carry
  their shape each, and whatever else the file holds is named after `Not frames, and not read:`. The list
  shows up to 8 fields of view, 12 runs in each and 8 other objects, and says how many it left out.
- **Access.** A stored zip member, or a plain file on a server that honours Range, is opened with `io.open`
  and handed to h5py's file-object driver: the superblock, the object headers on the way to the one frame and
  the chunks under the requested region are fetched, through `io`'s block cache (`access: chunk`, or `plane`
  for a frame stored unchunked). A deflated member, or a server without Range, raises `NeedsFetch`; the file
  is then staged whole with `io.fetch` (`access: file`). Every member of zenodo-18670420 is deflated; its mask
  files are 0.05 to 6.1 MB each in the zip.
- **Reads.** The region becomes one h5py hyperslab of the frame (a backward slice is read forward and reversed
  in memory). Slices of either direction and any step, and an index in y or x, are read; only the gzip chunks
  under the region are inflated.
- **Voxel size.** `None`: a YeaZ mask file states none.

## Params

- `key`: the frame's HDF5 path, `FOV<n>/T<t>` (a leading `/` is allowed), e.g. `FOV0/T100`. The schema marks
  it optional only so that a binding without it reaches the snippet's error above, which is where the choices
  come from; no array is read without it.

  How to choose it. Bind the label without `key` and read the list in `harness smoke`'s error: the fields of
  view, the first and last frame and the frame shape. A label is one frame, like its raw: a time-lapse TIFF
  is bound one timepoint per array (`tiff-zip-member-timepoint`, `t`), and the label of the raw with `t: k`
  is `FOV<n>/T<k>` where the file has as many frames as the stack has pages, both counted from 0. Where the
  counts differ (below), the record or the dataset's description has to say which frames were dropped. The
  field of view is `FOV0` in a file with one; a file with several holds one movie per field of view, and the
  raw of field n is the stack whose frame shape the list gives for `FOV<n>`.

`harness describe` is not needed: the frames, their dtypes and shapes are in the snippet's own error.

## The files of zenodo-18670420

One zip on `zenodo.org`, `YeaZ-LYN-Track-and-Trace-Data.zip` (4.3 GB, 61 members, all deflated). Its 24 `.h5`
members are YeaZ mask files, each with the one group `FOV0`, gzip chunks and no attribute. All 24 were fetched
(38.7 MB) and **every one of their 2802 frames was read through this snippet**, whole and as a 256 × 256
window, and equalled what h5py returns for the dataset. Every value is a whole number, and none is negative.

| member | frames | frame [y, x] | stored dtype | largest cell number |
|---|---|---|---|---|
| `Data_budding_yeast/SJR1/colony001_segmentation.h5` | T0..T180 | 650 × 650 | T0..T7 uint16, T8..T180 float64 | 82 |
| `…/SJR2/colony002_segmentation.h5` | T0..T180 | 1200 × 900 | T0..T1 uint16, T2..T127 float64, T128 uint16, T129..T180 float64 | 155 |
| `…/SJR3/colony003_segmentation.h5` | T0..T180 | 575 × 625 | T0..T1 uint16, T2..T180 float64 | 97 |
| `…/SJR4/colony004_segmentation.h5` | T0..T180 | 639 × 636 | T0..T1 uint16, T2..T180 float64 | 132 |
| `…/SJR7/colony005_segmentation.h5` | T0..T180 | 534 × 426 | T0..T1 uint16, T2..T180 float64 | 38 |
| `…/SJR5/colony008_segmentation_cropped.h5` | T0..T144 | 1044 × 1448 | uint16 | 380 |
| `…/SJR6/segmentation_colony000_corrected_last_frames_removed.h5` | T0..T146 | 1290 × 1377 | int64 | 372 |
| `…/External/colony006_segmentation.h5` | T0..T119 | 641 × 669 | int32 | 331 |
| `…/YIT/test_set_{1..7}_segmentation.h5` | 60, 30, 20, 20, 20, 10, 10 frames from T0 | 512 × 512 | T0..T1 uint16, the rest float64 (sets 1 and 2: the last two frames uint16 again) | 30, 7, 191, 262, 199, 49, 187 |
| `Data_fission_yeast/Data_test/wt_pom1D_01_07_R3D_REF.dv_trk.h5` | T0..T179 | 1024 × 1024 | int16 | 166 |
| `…/Data_test/wt_pom1D_01_{15,20,30}_R3D_REF.dv_trk.h5` | T0..T179 | 1024 × 1024 | uint16 | 110, 199, 152 |
| `Data_fission_yeast/Data_train/240102_30C_fig_{SW182_01,SW182_02}-cleaned.h5` | T0..T144 | 960 × 960 | T0..T1 uint16, T2..T144 float64 | 125, 151 |
| `…/Data_train/240102_30C_fig_SX387_{01,03,05}-cleaned.h5` | T0..T74, T0..T114, T0..T114 | 960 × 960 | T0..T1 uint16, the rest float64 | 99, 99, 32 |

(The record gives uint16 for T0 and T1 of colony001 only: it listed the first 40 datasets in name order, T0,
T1, T10, T100, ..., which leaves out T2..T7.)

**Pairing with the raw, measured for colony001.** `colony001_microscopy.tif` is 181 pages of 650 × 650,
uint16. Frame `T<t>` lies on page `t` as stored: the brightfield image is brighter on the cells' rims than
inside them, and on page `t` the outlines of mask `T<t>` are 782 to 1068 grey levels brighter than the cells'
interiors for t = 2, 50, 100 and 150, more than on pages t-2, t-1, t+1 and t+2 (348 to 890) and far more
than with the mask flipped in y, flipped in x or transposed (-229 to 212). At t = 178, in the full colony,
page t-1 scores 976 and page t 948, which does not decide between the two there. In the `harness preview`
overlay of a T100 crop the outlines run round the cells.

Not looked at: the other raws. `SJR5`'s mask is 145 frames beside a raw named `downsampled_cropped`, `SJR6`'s
has 147 frames ("last frames removed") and `External`'s 120; whether their stacks have as many pages, and so
which page a `T<t>` belongs to, was not checked. The fission `.dv.tif` stacks (their z and t layout) and the
nested zips of `Data_train` were not opened. The lineage CSVs are tables of cell numbers, not arrays, and are
not read by this snippet.

## Known limits

- One frame per array. A movie is not presented as a stack: an `Array` has no time axis, and the raw is bound
  one timepoint per array as well.
- Only frames named `FOV<n>/T<t>` are read. Another dataset of an HDF5 file belongs to a reader of plain
  datasets.
- The check covers the regions read, not the file: a frame with a fraction somewhere no read reaches is not
  refused.
- uint32 is the one type offered; a number beyond 4294967295 is refused, not widened.
- A float mask is not thresholded or rounded, and a negative value is not given a meaning.
- The frame number is the binding's claim: the snippet checks that the frame exists, not that it belongs to
  the raw frame it is paired with (the harness checks the shape).
- A deflated zip member is fetched whole; that is at most 6.1 MB here.
- The key error reads every frame's header to list it (181 of them in a file here), which costs range
  requests on a file read by range; it happens only when the binding has no usable key.
- A file that h5py cannot open (not HDF5, or cut short) is reported with its url. Soft or external links are
  not resolved beyond what h5py does by default.
- The range-read path (a stored member, a plain URL) was run on synthetic files only; every real member here
  is deflated.

## Relation to hdf5-float-mask-channel-i1078

`hdf5-float-mask-channel-i1078`, merged after this snippet's issue was written, also reads these frames when
the binding sets `ids: true`: `harness smoke` on the same binding with it is ok (uint16 for T0, int32 for
T100). It is a reader of plain datasets and does not know the frames: its key error names the first 40
datasets in name order (T0, T1, T10, T100, ... of 181), a frame bound without `ids` is a float label, an
integer frame is returned unchecked in its own type, and a negative value passes. This snippet is the one
that knows the YeaZ layout.

## Example

`examples/zenodo-18670420-yeaz-lyn-yeast-tracking-lineage.yaml`: frames 0 and 100 of
`colony001_microscopy.tif` (`tiff-zip-member-timepoint`), each with its mask frame, `FOV0/T0` (stored uint16)
and `FOV0/T100` (stored float64). It is the issue's draft with this snippet on both labels.

- `harness smoke`, from an empty cache: ok, raws `[650, 650]` twice, labels `[650, 650]` twice, no error,
  98 576 014 bytes fetched, 1 min 31 s. Two warnings, which are what the snippet is for:
  `label 0: dtype uint32 is not the record's ['float64', 'int16', 'unknown']` and the same for label 1.
  Smoke reads a patch of raw 0 and of its label only (T0), so the float frame was read by the next two.
- `harness crop --n 8 --seed 1105`: 4 crops (the report: capacity 8, n 4, made 4, 2 draws rejected for
  overlap), all four of frame 100 with its float64 mask, no error. `harness verify`: every
  crop's files in order and one fault each, `crop.json has no licence`: the Record block of the issue, which
  is all this test had of the record, carries no `license`. `harness preview`: outlines round the cells.
- `harness describe --binding`: label 0 (T0) 2 ids, 1 and 2, `fraction_nonzero` 0.014; label 1 (T100) 25
  ids, 1 to 25, `fraction_nonzero` 0.106; every id one 4-connected component in both, which is what instance
  ids look like. Raw 0: min 294, p1 403, p50 472, p99 993, max 3914; raw 1: min 222, p1 370, p50 478,
  p99 2095, max 5732. `voxel_size_nm` 108.3 nm for the raws (from the TIFF) and null for the labels.
- Synthetic files through the harness's loader over a local range server (a plain file, a stored zip member
  and a deflated one; frames stored uint16, float64, big-endian float32, int16, int32, int64, uint64, uint8
  and bool, chunked with gzip and unchunked): every region kind (whole frame, windows, steps, backward
  slices, an index in y or x or both, negative bounds, empty) equalled numpy's on the written array as
  uint32; refused, each with the message its case calls for: fractions, NaN and infinities, a negative
  float, a negative int16 (and the same frame read where it holds none), values beyond uint32 as int64 and
  as float64, a missing key, an absent frame, an absent field of view, a key that is not `FOV<n>/T<t>`, a
  frame that is 3-D or text, a file without frames, a file that is not HDF5, two urls. 680 checks.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
