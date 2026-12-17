# tiff-zip-frame-files-krokicki-592

Reads a set of single-page grey TIFF files in which every file is one image of a time series: one frame, and
where the series has them one channel and one plane (`img_t=7_ch=3.tif`). It presents the set as **one array
with a `t` axis**: `tcyx` for a movie of several channels, `tyx` for a movie of one (the label files of the
same frames), `tzcyx` where each frame is a stack. The frame, the plane and the channel of each file are read
from its name by a regular expression, and a label is checked to have the frames of its raw.

It supersedes `tiff-zip-channel-files-krokicki-104`, which reads the same files but has no `t`: its key takes
a plane and a channel only, so a time-lapse came out as `zcyx`, a stack whose planes are frames, which SPEC §2
forbids for a record with time. Everything -104 reads this snippet reads the same way (a key with `z` and `c`
groups gives the same `zcyx` array, with the same `channels`, `pair_urls`, `pair_key` and `dtype`); what is
new is the `t` group and the order it gives.

- **URLs.** Zip members, `<zip url>::<member or glob>` (`fnmatch` syntax, `*` also crosses `/`), or plain file
  urls, or `<dir url>/::<glob>`; several urls are taken together. A glob leaves out macOS sidecars
  (`__MACOSX/...`, `._name`). **How to choose them:** one array is the files of one folder and one kind, e.g.
  `<zip>::.../video_0/img_t=*_ch=*.tif`. A glob that matches nothing raises with the zip's folders and the
  number of files in each.
- **`key`** (must be set): a regular expression (Python `re`, searched in a zip member's name with its folders,
  or in a plain file's url) with a named group around each part of the name that places the file:
  `(?P<t>...)` around the number that counts the frames, `(?P<z>...)` around the part that names the plane of
  a stack, `(?P<c>...)` around the part that names the channel. Examples:
  `img_t=(?P<t>\d+)_ch=(?P<c>\d+)\.tif$`, and `/(?P<t>\d+)\.tif$` for files named `7.tif`. **How to choose
  it:** bind the urls without `key`; the error lists how the chosen files are named, each run of digits written
  `N`, with the count and one name of each form (`'img_t=N_ch=N.tif' (76 files, e.g.
  '.../img_t=1_ch=1.tif')`). Put a group around each number; the dataset's README or record says which number
  counts what. A number that counts time points goes in `t`, never in `z`: `z` is for the planes of a stack.
  A chosen file the expression reads no key from raises (narrow the glob), and so do two files of one frame,
  plane and channel (the glob covers two folders, or a number of the name has no group).
- **Axes.** Those of the groups the key has, in the order `t`, `z`, `c`, then `yx`: `t` and `c` give `tcyx`,
  `t` alone `tyx`, all three `tzcyx`; without `t`, `zcyx`, `zyx` or `cyx` as -104 gave them.
- **The order of the frames** is the number the `t` group matches, compared as a number: `t=2` comes before
  `t=10`, and `07` is frame 7. The order of the zip's members, of the urls and of a glob's matches (all sorted
  by name: 1, 10, 11, ..., 19, 2) is not used. The `t` group must match digits only; anything else raises,
  because nothing else in a file name says in which order the frames were taken, and the snippet does not
  present a series whose order it cannot establish. That the number in the name is the acquisition order is
  what the dataset's documents say (here `Tracking/README.txt`: `img_t={TIME}_ch={CHANNEL}.tif`, TIME 1 to
  19); the binding's `reasons` cite it. Frame index i of the array is the i-th smallest frame number: numbers
  need not start at 0 or 1, and a gap in them is not noticed (frames 1, 2, 4 are three frames).
- **The order of planes and channels** is that of their keys: runs of digits compare as numbers, anything else
  as text.
- **Every frame has every plane and channel.** A frame that lacks a file raises at open; the error gives each
  channel key with the number of images that have it, or the frames that lack a plane.
- **`channels`** (optional): the channel keys that form the `c` axis, in the order given, e.g. `['1', '3']`.
  A key is the text the `c` group matches (a number in the binding is taken as its text). Without it the axis
  holds every channel the files have, in key order. **How to choose it:** from the error above when a channel
  is incomplete, or from what the record says the channels are; a key the files do not have raises and lists
  theirs.
- **`pair_urls`, `pair_key`** (optional, on a label): the `urls` and `key` of the array it pairs with.
  `open_array` reads that array's frame numbers and plane keys from its file names (no file is opened) and
  raises unless they are this array's, listing those found on one side only. This is what says that frame i
  of the label is frame i of the raw: both are the file with the i-th frame number, and the numbers are the
  same ones. `pair_key` must have the `t` and `z` groups `key` has; its `c` group is not compared. Frame
  numbers are compared as numbers (`007` pairs with `7`), plane keys as text (`07` is not `7`). Without the
  two params the pairing rests on the binding's `reasons`, since the harness compares extents only. Cost:
  nothing beyond the zip's directory, which the paired array has read.
- **`dtype`** (optional): the dtype the array presents when files store another, e.g. `uint16` for track ids
  that one folder stores as `float32`. Each file is converted when it is read, and a value that is not the same
  number in the new dtype (a fraction, a negative number for an unsigned dtype, one out of range, NaN) raises,
  naming the file and the value. Without it the array has the first file's dtype and a file of another dtype
  raises at read. **How to choose it:** leave it out; set it when a read raises that a file stores another
  dtype than the first, or when label ids are stored as floats (the opened array then reports a float dtype,
  which the harness refuses for a label).
- **Files.** Each file must be a TIFF of exactly one grey page (integer or float samples; strips or tiles, any
  compression tifffile and imagecodecs decode), and all files of an array must have one height and width. The
  first file's header is read at open and gives the shape and dtype; every other file is checked when it is
  read, and the error names the file and what it holds. A file of several pages, an RGB or palette page and a
  file that is not a TIFF are refused.
- **Values** are the stored samples in native byte order. A min-is-white page is not inverted, and label
  values are not renumbered.
- **Access** `plane`: a file is one image of one channel of one frame. A deflated zip member cannot be read in
  part, so it is fetched whole (`io.fetch`, which checks its CRC-32), decoded, and kept while the reads stay
  on the same frame and plane: its channels, and several crops of it, cost one fetch and one decode per file.
  A file that can be read by range (a stored member, a plain url) is read through `io.open`: of an
  uncompressed page only the rows asked for are fetched, any other page is decoded whole. A read names one
  frame (`t` is an index), so no read joins the files of several frames; a range of `t`, which the harness
  does not ask for, is read a file at a time.
- **Voxel size.** The pixel size of an ImageJ TIFF that names a unit (`unit` with X/YResolution), from the
  first file, for y and x; otherwise `None`. A plain TIFF's resolution tags are not read: they are usually a
  print resolution. t has no entry, and z none either: the files do not say how far apart their planes are.

## Known limits

- The frame order is the number in the name and nothing else. Files that carry their order elsewhere (a
  timestamp in a TIFF tag, a table) or whose names hold a date or a text are not read as a series.
- Bytes and time: one request per file. A crop of a frame with C channels costs C files; reading a video whole
  costs all of its files (the 57 tracking maps of the example: 1.1 MB, 27 s).
- Open reads one file's header. A file of another size, dtype or layout further on is found when its frame is
  read, not at open.
- Memory: the decoded files of one frame and plane (C pages), and the region a read returns.
- One page per file. Files that are stacks, hyperstacks or RGB images are other snippets' work.
- `channels` and the keys are texts of the file names; nothing is read from OME or ImageJ channel metadata.
- The grid must be full. Frames that lack a channel or a plane are not skipped; narrow the urls to the
  complete frames.

## Example

`examples/figshare-25766259-division-detection-tracking-confocal.yaml`: four-channel confocal time-lapses of
live cells with tracking annotations (figshare file 46163280, one zip of 175,060,057 bytes, deflated members).

- Raw: `Tracking/video_{0,1,2}/img_t={1..19}_ch={1..4}.tif`, 512 x 512 `uint8`. Each video is `tcyx`
  (19, 4, 512, 512): t 0..18 = `img_t=1..19`, c 0..3 = `ch=1..4`.
- Labels: the tracking maps `Tracking/video_{0,1,2}/{1..19}.tif`, `tyx` (19, 512, 512) `uint16`: a dot per
  cell holding the number of its track, 8 to 51 pixels a frame, ids up to 207. The maps of video_0 and video_1
  are big-endian `uint16`; those of video_2 are little-endian `float32` holding whole numbers up to 142, which
  the binding presents as `uint16` with `dtype`.
- Pairing: `pair_urls` holds on all three. It was also checked against the pixels: the raw (maximum over its
  channels) under a frame's dots averages 120 to 152 per video on the frame of the same number, 46 to 57 on
  the frame the zip's name order would give, and 42 to 52 with the image transposed.

What was run on the real zip:

- `harness smoke` of the example: ok, raw `[19, 4, 512, 512]` x 3, labels `[19, 512, 512]` x 3, no warnings,
  1,484,109 bytes in 7 s (the zip's directory and one frame of each array).
- Every frame of the three Tracking videos, raw (285 files with the maps) and labels, read whole and as a
  random 256 x 256 crop of one channel, compared with `tifffile` on the same member of the zip downloaded
  whole: equal. The labels were opened and read in the order the issue asks for: `video_0/1.tif` (`uint16`)
  first, then the 19 `float32` maps of video_2 as `uint16`.
- The ten `Division Detection/video_{0..9}` folders, raw `tcyx` and `seg_t=N.tif` `tyx`, every frame compared
  the same way: equal.
- `harness crop --n 4` and `harness verify`: four crops, each one channel of one frame with its dots, all ok
  (with a licence in the record; the Record block of the issue carries none, and verify asks for one).
  `harness describe --binding`: ok; on the five frames measured of each label every id is one component,
  but for one id of video_1 that lies on two pixels of one frame.
- The paths this zip does not take (stored members read by rows, compressed and big-endian pages, plain urls,
  ImageJ pixel size, a stack per frame as `tzcyx`, frame numbers with leading zeros, the refusals) and that a
  key without `t` gives the array -104 gives were run on synthetic files over the harness's local range
  server.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
