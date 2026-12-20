# tiff-zip-frame-files-tyx-i1383

Reads a **2D time series stored as one single-page grey TIFF per time point** as one array with a `t` axis,
`tyx` (SPEC §2), and pairs a label with its raw **by the frame number in the file names**.

Written for NIST mds2-2960 (label-free imaging of iPSC colonies): 31 zips of 10–35 GB, each a set of folders
with one file per time point, `image-0000.tif`, `image-0001.tif`, …

| folder | a file | array |
|---|---|---|
| `phase/`, `fluorescence/` | uint16, uncompressed, one strip (tifffile) | raw, `tyx` |
| `fluorescence_segmented/`, `phase_inferenced/` | uint16 instance ids; uncompressed, or PackBits in 65 strips with the IFD behind the pixels (exp3-5, exp6-0) | label, `tyx` |
| `mitosis_inferenced/` | uint8 classes 0–3, uncompressed | label, `tyx` |

`training_3DUNET.zip::3DUNET_training/phase/image-*.tif` is `tyx [720, 3800, 3799] uint16`.

## Urls

A zip member glob, `<zip url>::<folder>/image-*.tif` (it takes globs: `io.expand` resolves them), member urls,
or plain urls; several urls are taken together. They name the files of **one** series. A glob that matches
nothing is answered with the series the zip holds, the numbers of the file names written `#`:
`exp3-5/fluorescence_segmented/image-#.tif (600 files), exp3-5/phase/image-#.tif (600 files), …`. That is how
a folder spelled differently in another zip is found.

## The order of the frames

**Frames are ordered by the one number in which the names differ**, never by name as text: `image-2` comes
before `image-10`. The urls are cut into digits and the text between them; the text must be the same in every
url and exactly one number may vary. That number is the frame's number; the opened array carries them as
`numbers`. The record says what the number is: here the time point (`image-NNNN.tif`, a frame every 2 min).

The series is **not presented**, with an error that says why, when the names do not give the order:

- the urls differ in something other than numbers (two folders under one glob): the error lists the series;
- two numbers vary (`pos1_t0`, `pos2_t0`; two zips): one series per array;
- two files have the same number (`image-1`, `image-01`);
- the numbers leave gaps of different lengths (0, 1, 2, 4): the error lists the numbers without a file. A
  constant step (1, 3, 5, …) is a series.

## Params, and how each is chosen

No param needs `harness describe`: a wrong one is answered by `harness smoke`'s error.

- **`frames_of`**: for an array paired with another frame by frame, **every label**: the urls of the other
  series (the raw) exactly as the binding writes them for it, one url or a list. The array then presents the
  frames whose numbers that series has, in its order, so frame `i` of both is the file with the same number.
  Equal lengths alone do not say that (SPEC §2); the numbers do, where the record says that equal numbers are
  the same time point (here its pairing rule: same zip, same file name across the folders). The binding's
  reason names that statement.
  - a number of the other series without a file here is refused, with the numbers;
  - a file here whose number the other series has not is **left out**, and the opened array lists those
    numbers as `unpaired`. `exp7.zip` holds 1084 `mitosis_inferenced` files beside 1080 `phase` files: with
    `frames_of` the label is `[1080, …]`, frame `i` is `image-<i>.tif` in both, and `unpaired` is 1080–1083.
    Without it the label would be 1084 frames long and the harness would refuse the pair;
  - it costs the other zip's directory, nothing when both are folders of one zip.

  Left out (a raw), the array presents every file its urls name.

## What a read costs

- **Opening reads no pixels and never every file**: the zip's directory, and the first IFD of the *first* file
  for the page shape and dtype. A stored member or plain url is opened by range. A deflated member cannot be
  (`NeedsFetch`), so the zip is opened by range and that member is inflated only as far as its first 256 KiB.
  Opening the raw above cost 2.3 MB, its label 1.0 MB more. A first file whose IFD is not in that head (libtiff
  and MATLAB write it behind the pixels, as in exp3-5's masks) is fetched whole once.
- **`read` takes one frame** (`t` is an index; a slice is refused) and opens that frame's file alone. Each file
  is checked against the first when it is read: one page, the same shape and dtype; a file that differs is
  refused by name. The two files read last stay open.
- **Only what lies under the region is read and decoded.** An uncompressed page whose rows lie one after the
  other: the byte range of the rows asked for. Any other page: the strips or tiles the region touches, each
  decoded by tifffile.
- **`access`**
  - `plane` for **deflated members**, which is every member of mds2-2960: a deflate stream has no index, so
    `io.fetch` takes the member whole (CRC-checked, kept in the dataset cache). A raw frame costs 24–27 MB, a
    mask frame 0.2–0.9 MB. The record's sample description calls the members stored; the zips' directories say
    deflated (`compress_type` 8) for every `.tif` of the seven zips looked at;
  - `chunk` for stored members and plain urls, read by range: the IFD's 1 MiB block and the blocks under the
    rows or segments of the box. `plane` there for a page that is one compressed strip.
- **Values and dtype** are the stored ones in native byte order. Nothing is scaled or cast.
- **`voxel_size_nm`** from `XResolution`/`YResolution` where the file gives them a unit of length: ImageJ's
  `unit`, or `ResolutionUnit` centimetre. A resolution without a unit (tifffile's 1/1, as here) or per inch
  (72 dpi, exp3-5's masks) is not a voxel size: None. The record's 637 nm is from the paper.

## Measured on the example (data.nist.gov, 2026-12-18)

- `harness smoke`: ok, raw and label `[720, 3800, 3799]`, 28.5 MB (the directory, two heads, frame 0 of both)
  in 3 s.
- Read through the snippet and compared with tifffile's own decode of the member fetched whole, on the whole
  plane, a 256 × 256 box and a strided box at the bottom edge: equal for frames 0, 1 and 719 of `phase` and
  frames 0, 1, 360 and 719 of `fluorescence_segmented`. Frame 1 differs from frame 0. Frame 0 of the raw has
  the record's range 0..65535, of the label its 4140 ids up to 4173.
- Other sets, opened with the same params: `exp1` (`[720, 3798, 3799]`, `mitosis_inferenced` uint8), `exp3-5`
  (`[600, 3827, 3827]`) and `exp6-0` (`[105, 5652, 5653]`), whose PackBits masks are equal to tifffile's
  decode at frames 0 and 50, and `exp7` as above (frame 1079 of the label is `image-1079.tif`, equal).
- Label frame `i` is on raw frame `i`: within rows and columns 1000..3000 the phase image is 1.11, 1.07 and
  1.08 times brighter inside the nuclei of the mask of its own number than outside (frames 0, 360, 719),
  against 1.01–1.05 for the masks of the other two frames; the GFP image of the same number 1.49, 1.75 and 1.60
  against 1.03–1.19.
- `harness crop --n 4`: 4 crops made, none rejected, 29.1 MB in 3 s, all four from frame 45, which the harness
  gathered into the one frame that `access: plane` told it a read costs.

## Limits

- A frame file is **one grey page** `[y, x]` stored top row first. A stack or a movie per file (a description
  that counts several pages, or several IFDs), colour pages and an `Orientation` other than 1 are refused with
  what the file has. `tiff-zip-frames-hdf5-time-axis-i1254` reads a stack per time point (`tzyx`) and single
  pages too; it has no `frames_of` and decodes a page whole.
- A deflated member is fetched whole per frame. Inflating only as far as the last row asked for would read
  half a member on average, unchecked by its CRC and not kept by the dataset cache; it is not done.
- `frames_of` pairs by number. Two series that count the same frames differently (one from 0, one from 1) are
  refused where a number is missing; where the record says they belong together all the same, the names
  cannot show it and this snippet does not read them.
- Every file of a series has the first file's page shape and dtype; the sets of mds2-2960 differ in size
  (3798–3829 px; exp6 5652 × 5653), so each set is its own raw.
- It supersedes nothing: `tiff-zip-member-timepoint` and `tiff-zip-member-timepoint-dtype-i1147` (one time
  point) and `tiff-timelapse-stacks-http-glob-i938` (files end to end along z) remain right for records
  without time. For a record with time, a file per frame is this layout and not theirs.
