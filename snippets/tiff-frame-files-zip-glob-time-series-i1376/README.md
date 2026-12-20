# tiff-frame-files-zip-glob-time-series-i1376

Reads a time-lapse that is kept as one single-page grey TIFF per frame (`0000.tif` .. `0033.tif`) and presents
it as one array with a `t` axis: `tyx`, also where the series has one frame. The frames are ordered by the
number in their file names, read as a number.

It was written for issue 1376, whose match found only `tiff-single-plane-glob-i540` for such files: that
snippet reads them correctly but presents the frames as `z` planes (`zyx`), which SPEC §2 forbids for a record
with time. It stays the reader of files that are one per z plane, so this snippet supersedes nothing.

Two snippets merged after that match's snapshot also give a file-per-frame series a `t` axis:
`tiff-timelapse-channel-files-i1280` (frame, and channel, by a regular expression the binding writes) and
`tiff-zip-frames-hdf5-time-axis-i1254` (a file per time point that may be a stack; no check against the paired
array). This one is the plain case the issue asks for: no pattern to write, `count` to pin the number of frames,
and `pair_urls` to hold a label to its raw's frame numbers. A series with a file per frame and channel, or
whose frame number needs a regular expression, is `i1280`'s; a volume per time point is `i1254`'s.

- **URLs.** Zip members `<zip url>::<member or glob>`, `<dir url>/::<glob>` over an HTTP directory index
  (`fnmatch` syntax, `*` also crosses `/`), or plain file urls; several urls are taken together, a file named
  twice counts once, and the order of the urls is not used. A zip glob leaves out macOS sidecars (`__MACOSX/...`,
  `._name`). **How to choose them:** one array is the files of one series, usually one folder: `harness list
  <zip url>` shows the folders. A glob that matches nothing raises with how the files of the zip or directory are
  named (each run of digits written `N`, with the count and one name of each form).
- **The order of the frames** is the order of the frame numbers in the file names, compared as numbers: `frame2`
  before `frame10`, and `007` is 7. Frame 0 of the array is the lowest number. A file's frame number is a run of
  digits in its name (a zip member's name with its folders, a plain file's path), the same run in every file:
  the one run in which the names of the series differ. The snippet takes the order from that number and from
  nothing else; the order of the listing, of the urls and of the zip is not used, and no time is read from a
  TIFF. To be read so, the files must be named alike but for digits. The open raises, saying what the names
  hold, when
  - the names have several forms (`d/N.tif` and `d/trk-N.tif`): the glob covers more than one series;
  - the names differ in several runs of digits (`tN_idN.tif`): the error lists every run with the numbers it
    holds, and `number` names the one that counts frames;
  - two files have one frame number (`1.tif` and `01.tif`), or a name has no digits at all.
- **`count`** (optional): the number of frames the urls must name. The open raises with the frame numbers found
  when the listing gives another number, so a deposit that changed is noticed. **How to choose it:** the number
  of files `harness list '<zip url>::<glob>'` prints, which the record's file count should confirm.
- **`pair_urls`** (optional; set it on a label): the `urls` of the array this one pairs with. The open reads
  that array's frame numbers from its file names, by the same rule (`pair_number` is its `number`), and raises
  unless they are this array's frame numbers, listing the numbers found on one side only. Frame i of the label is
  then frame i of the raw by the numbers in the names (`mask_7.tif` pairs with `0007.tif`). It costs nothing
  beyond the listing, and no file of the other array is opened. Without it the pairing rests on the binding's
  `reasons`: the harness compares shapes only, and equal lengths do not say the frames are the same ones.
  **How to choose it:** copy the raw's `urls`, when the record says the label files are numbered as the raw's.
- **`number`** (optional): which run of digits of the name is the frame number, as an index: 0 the first run, -1
  the last. Needed only where the names differ in several runs. **How to choose it:** bind without it; the
  error lists the runs (`run 0 (or -3): 2; run 1 (or -2): 0..2; run 2 (or -1): 400..402`), and the record or the
  deposit's README says which of them counts time points. An index the names do not have raises with the same
  list. With `number` set, two files of one frame number still raise.
- **`gaps`** (optional): frame numbers that are not evenly spaced (0, 1, 2, 4) raise at open, naming where they
  jump: a frame is missing there, which no shape shows. `gaps: true` presents the frames there are, in number
  order. Numbers with one step other than 1 (0, 5, 10) are evenly spaced.
- **Files.** Each file must be a TIFF that holds one grey image: one page of one sample per pixel, integers or
  floats, `MINISBLACK` (a series of axes of length 1 before YX, as tifffile writes a `(1, Y, X)` array, is
  taken as that image). Strips or tiles, any compression tifffile and imagecodecs decode, either byte order.
  All files of an array have one height, width and dtype: the first frame's file gives them at open, and every
  other file is checked when it is first read; the error names the file and what it holds. A file of several
  pages, an RGB page, a palette page (its values are indices into a colour table), a min-is-white page and a
  file that is not a TIFF are refused.
- **Values** are the stored samples, in native byte order. A grey page that carries a `ColorMap` tag (ImageJ
  writes a display LUT into 16-bit label images this way) is read as stored; the LUT is not applied. A label is
  the ids the file stores, of the file's integer type.
- **Access** `plane`: a file is one frame, and a read names one frame. Open reads the listing (the zip's
  directory, or the directory index) and the first frame's file, no other, so a long series opens as fast as a
  short one. A read then takes the file of its frame alone. A deflated zip member cannot be read in part: it is
  fetched whole (`io.fetch`, which checks its CRC-32), in one request, header and data together. A stored member
  and a plain file are read by range (`io.open`): the header, then the rows the read covers where the pixels are
  stored raw in one run, else the strips or tiles the region meets. The file of the last frame read stays open,
  so further reads of that frame cost nothing more. The zip is never staged whole.
- **Voxel size.** The pixel size of an ImageJ TIFF that names a unit (`unit` with X/YResolution), from the first
  frame's file, for y and x; otherwise `None`. A plain TIFF's resolution tags are not read (usually a print
  resolution). Time has no entry, and no frame interval is read.

## Known limits

- The frame number is a text of the file name. The snippet cannot tell whether the numbers count frames in the
  order they were taken; the binding's `reasons` say why they do.
- Where the first frame's file is a deflated zip member, opening the array fetches that member whole (its
  header cannot be had without it).
- Open reads one file. A file of another size, dtype or layout further on is found when it is read.
- One grey image per file, `tyx` only: no channels, no z. A file per frame and channel, a stack per time point
  and one file that holds the whole movie are other snippets' work (see above).
- Memory: the region a read returns, and for a page that is not stored raw the strips or tiles it meets.

## Example

`examples/zenodo-22051172-mcas-qpi-microbial-segmentation.yaml`: Zenodo 22051172, the data of mCAS (microbial
cell-adaptive segmentation in quantitative phase imaging). One zip of 1.7 GB with 14,458 members; its `fig-4/`
holds a 34-frame QPI time-lapse of bacteria growing in a channel, one file per frame, and the labelled ground
truth of the same frames:

- Raw `fig-4/raw-QPI-timelapse/0000.tif` .. `0033.tif`: `tyx` (34, 1626, 44) `float32`. Each member is deflated
  (286,480 bytes, about 256 KB in the zip): an ImageJ TIFF, big-endian, one uncompressed strip.
- Labels `fig-4/ground-truth-labeled/0000.tif` .. `0033.tif`: `tyx` (34, 1626, 44) `uint16`, instance ids as
  stored (0 and 1 in frame 0, 0..6 in frame 33: one cell that divides). Each member is deflated (144,814 bytes,
  under 2 KB in the zip): a `MINISBLACK` page with a `ColorMap` display LUT, which is not applied.

The order is the four-digit number in the member name. The raw files confirm it: each carries the ImageJ
`Slice_Label` of its place in the stack it was split from, `001.tif` in `0000.tif` up to `034.tif` in
`0033.tif`, checked on all 34. The record pairs the two folders by that number ("NNNN.tif pairs with
raw-QPI-timelapse/NNNN.tif"), which `pair_urls` on the label checks. The headers name no unit and carry no
resolution tags, so the voxel size is `None`, as in the record.

Checked on the real files: every frame of both arrays read whole through the snippet, with a 256-row crop and a
stepped region of each, equals `tifffile` reading the same member (68 files). That the label frames lie on the
raw frames of the same number was also measured: the mean phase of raw frame j inside the cells of label frame
i, less the mean outside, is highest at j = i for 20 of the 34 label frames and at a frame one to three later
for the others (a growing cell still covers its earlier outline), never at an earlier or a distant one.

What does not fit is refused: the glob `fig-4/*/*.tif` names 170 files of five folders and raises that they are
named in several ways, listing each form with its count (`.../raw-QPI-timelapse/N.tif`,
`.../mCAS-LineageMapper-output/trk-N.tif`, ...); `count: 33` raises `the urls name 34 frames (frame numbers
0..33), not params.count 33`; a `pair_urls` of ten frames (`.../trk-000?.tif`) raises `24 frame numbers only
here (10..33), 0 only there (-)`; and a glob that matches nothing lists how the zip's 14,458 files are named.

Cost: smoke of the example on an empty cache fetched 3,133,220 bytes: the zip's directory (2,874,058 bytes for
its 14,637 entries, read once per job and kept) and the first frame's raw and label members whole (259,162
bytes), which also hold the patch smoke reads. `harness crop --n 4`, with the directory held, fetched 262,468
bytes for four crops: the raw and the label member of the one frame it gathered them on (t = 2). A crop of
another frame costs that frame's two members, about 258 KB. The raw is 44 pixels wide, so a crop is 44 x 44.
Zenodo answered many requests with 429 while this was tested, and the transport waits as the host asks: the
smoke took five minutes, nearly all of it waiting.

The paths these files do not take (stored members, plain urls and a directory index, pages that are
compressed, tiled or of several strips, little-endian and other dtypes, an ImageJ pixel size, names whose text
order is not their number order, `number`, `pair_number`, `gaps`, one frame, the refusals) were run on
synthetic files over the harness's local range server.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
