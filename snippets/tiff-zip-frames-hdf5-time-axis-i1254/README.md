# tiff-zip-frames-hdf5-time-axis-i1254

Reads a **time series as one array with a `t` axis** (SPEC §2) from the two layouts in which a record of time
points is usually stored, and which no earlier snippet presents as a series:

| layout | urls | array |
|---|---|---|
| a TIFF per time point, one grey page each | `<zip url>::TP_*.tif` (a member glob), member urls, or plain urls | `tyx` |
| a TIFF per time point, a stack of grey pages each | the same | `tzyx` (`tcyx` with `page_axis: c`) |
| an HDF5 dataset with a time axis | one url (plain, `s3://`, or a zip member) and `key` | `t`, then those of `c`, `z` the dataset has, then `y`, `x` |

Written for HyLFM "small beads 2" (Zenodo 4020404), three arrays of 137 time points:

| file | stored | array |
|---|---|---|
| `small_2_lf.zip` | `TP_00000.tif` … `TP_00136.tif`, each one page 931 × 1406 uint16 | `tyx [137, 931, 1406]` |
| `small_2_lr.zip` | the same 137 names, each 49 pages (`{"shape": [49, 931, 1406]}`) | `tzyx [137, 49, 931, 1406]` |
| `small_2_ls_reg.h5` | dataset `ls_reg`, float64 `[137, 1, 121, 392, 592]`, gzip, one chunk per time point | `tczyx [137, 1, 121, 392, 592]` |

Which layout an entry is follows from its urls: one url whose name ends in `.h5`, `.hdf5`, `.hdf` or `.he5`, or
(for a name that says nothing, like Zenodo's `…/content`) whose first eight bytes are the HDF5 signature, is an
HDF5 file; everything else is TIFF frame files. A param of the other layout is refused.

## The order of the frames

**TIFF frame files are ordered by the one number in which their names differ**, never by name as text: `TP_2`
comes before `TP_10`. The urls (after `io.expand` of a glob) are cut into digits and the text between them; the
text must be the same in every url and exactly one number may vary. That number is the frame's number, the files
are sorted by it, and frame `t` of the array is the `t`-th of them. The opened array carries the numbers as
`numbers`. For the example they run 0..136, so frame `t` is `TP_<t>.tif`.

The series is **not presented** (an error says why and lists the names) when the names do not say the order:

- the urls differ in something other than numbers (`TP_0.tif` beside `mask_0.tif`): narrow the glob to one series;
- two numbers vary (`pos1_TP_0`, `pos2_TP_0`): one glob per series, each its own array;
- the numbers leave gaps of different lengths (0, 1, 2, 4): the error lists the numbers without a file. Frame
  `i` would then not be time point `i`. A constant step (0, 2, 4, …) is a series and is read.

**An HDF5 dataset's frames are its indexes along the stored dimension that `axes` names `t`.**

Frame `i` of one array is frame `i` of another only by what the source says. Here the record says it: the
number in `TP_<nnnnn>.tif` is the index on the first axis of `ls_reg`, and both zips hold the same 137 names.
The snippet cannot check that, and a binding states it in its reasons. A series whose numbers start at 5 is
presented from frame 0 (its `numbers` say 5…); pairing it with an array indexed from 0 is the binding's care.

## Params, and how each is chosen

No param needs `harness describe`: a missing or wrong one is answered by `harness smoke`'s error.

- **`page_axis`** (TIFF, default `z`): what the pages of one frame file are, `z` or `c`. Only matters where a
  file holds several pages. The file does not say; the record does (a stack per time point is z; here the 49
  pages are the 49 axial planes). Any other value is refused with the two it takes.
- **`key`** (HDF5, needed): the path of the dataset. Left out, the error lists the root's members, the first 12
  with dtype, stored shape and chunks, e.g. `the file's root holds 1 member: ls_reg (float64 [137, 1, 121, 392,
  592], chunks [1, 1, 121, 392, 592])`. A path with a member that is not there lists the last group reached; a
  path that ends at a group lists that group. The file is never walked.
- **`axes`** (HDF5): one letter per stored dimension, in storage order, different letters of `tczyx` with `t`,
  `y` and `x` among them. Default by rank: `tyx`, `tzyx`, `tczyx`. The time dimension is the one whose length
  is the record's number of time points; a chunk shape of 1 along it (in `key`'s error) agrees. A value that
  does not fit is refused with the stored shape. The array is presented in `tczyx` order whatever the storage
  order; a dimension of length 1 is kept (the example's `c`).

## What a read costs

- **Opening reads no pixels and never every file.** For TIFFs: the zip's directory (`io.expand`) and the start
  of the *first* file, where the page shape, the dtype and the number of pages per file are read from the
  first IFD and its description (tifffile's `{"shape": [...]}`, or ImageJ's `images=`). A stored member or a
  plain url is opened by range. A deflated member cannot be (`NeedsFetch`), so the zip is opened by range and
  that member is inflated only as far as its first 256 KiB: one 1 MiB block. Opening `small_2_lr.zip` cost
  1.8 MB (directory 1.2 MB), not the 65 MB of `TP_00000.tif`. A first file whose description does not give the
  page count, or whose first IFD is not at its start (libtiff writes it behind the pixels), is opened whole
  once and its pages are counted. For HDF5: the superblock and the dataset's header by range.
- **`read` takes one frame** (`t` is an index; a slice is refused) and opens that frame's file alone: `io.open`
  where it can be read by range, else `io.fetch`, which stages the member whole, CRC-checked, in the dataset
  cache. Only the pages under the region are decoded (a page is decoded whole, then cut). The two files read
  last stay open. Every file is checked against the first when it is read (page count for a fetched file; shape
  and dtype of each page read); one that differs is refused by name.
- **`access`**: TIFF: `frame` when the files are taken whole and hold several pages (a read costs every plane
  of its time point: 50–65 MB an `lr` frame), `plane` for single-page files (2.3 MB an `lf` frame) and for files
  read by range. HDF5: `chunk`; but a dataset whose chunks each span a whole time point (as `ls_reg`: any box
  costs its frame, about 200 MB packed) reports `frame` (`plane` for `tyx`), and the snippet then decodes the
  frame once and holds it, so further boxes in the same frame cost nothing; a file that had to be fetched
  whole reports `file`. A rule that gathers crops by frame (`gather_frames`) suits `lr` and `ls_reg`.
- **Values and dtype** are the stored ones in native byte order. Nothing is scaled or cast.
- **`voxel_size_nm`**: TIFF: from ImageJ's `unit` with `XResolution`/`YResolution` and `spacing` (first file);
  a resolution without a unit (tifffile's 1/1, as here) or in dots per inch is not a voxel size. HDF5: from
  `element_size_um` on the dataset. None otherwise; none for the example, whose files state none.

## Measured on the example (Zenodo, 2026-12-18)

`harness smoke` of the three arrays: ok, 6.7 MB (two zip directories, two first IFDs, the HDF5 header, frame 0
of `lf`), in 71 s and, on a second run, 4.6 minutes: Zenodo's rate limit sets the pace, not the bytes.

Read through the snippet and compared with an independent decode:

- frames 0, 1 and 136 of `lf` (the whole plane and a 256 × 256 box) and frames 0 and 1 of `lr` (a box of 8
  planes and a whole plane) are equal to the member fetched and decoded whole by tifffile. Frame 1 was read after
  frame 0 and differs from it; frame 0 of `lf` has the record's value range, 3725..65535;
- frames 0 and 1 of `ls_reg` (a box of 8 planes, then a whole plane of the held frame at no further bytes) are
  equal to h5py's own hyperslab. A frame cost 197–200 MB and 2.7–4.3 minutes.

`harness crop --n 4`: 4 crops made, none rejected, 71 MB in 3.5 minutes: all four from frame 3 of `lr` (planes 19,
27, 32, 37), which the harness gathered into the one frame that `access: frame` told it a read costs. An `lr`
frame took 1.5–2.5 minutes to fetch.

## Limits

- A frame file is a single grey page or one stack of grey pages, each page with its own IFD. Colour pages, an
  ImageJ hyperstack with channels or frames of its own, a shaped description of more than `[n, y, x]`, and a
  file that differs from the first are refused with what the file has. A time series *inside* one TIFF is not
  this snippet's (`tiff-zip-member-timepoint` reads one time point of such a file).
- A deflated member is fetched whole per frame: the zip's deflate stream has no index. A crop of one plane of
  `lr` costs its 65 MB frame.
- One HDF5 dataset per array, with a time axis; a frame of a frame-chunked dataset is held in memory decoded
  (224 MB for `ls_reg`).
- It supersedes nothing: the readers of one time point per array (`tiff-zip-member-timepoint`,
  `hdf5-sample-axis-i847`) and of files end to end along z (`tiff-timelapse-nested-zip-glob-i887`,
  `tiff-multipage-zip-glob-lazy-i1142`) remain right for sources that are not a series of this layout.
