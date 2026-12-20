# tiff-timelapse-channel-files-i1280

Reads a time-lapse that is kept as single-page grey TIFF files, one file per frame and channel
(`C-02_F0001_T0007_Z0001_C03.tif`), and presents it as one array with a `t` axis: `tcyx`, or `tyx` where a frame
is one file. The frame and the channel of each file are read from its name.

It exists because the catalog had no reader that gives such files a time axis.
`tiff-zip-channel-files-krokicki-104` reads the same files, but presents the frames as `z` (`zcyx`), which SPEC §2
forbids for a record with time; it stays the reader of files that are one per z plane and channel.
`tiff-timelapse-stacks-http-glob-i938` reads multi-frame stack files, and `tiff-series-glob`,
`tiff-single-plane-glob-i540` and `tiff-http-tree-glob-i514` stack one file per z plane.

- **URLs.** `<dir url>/::<glob>` over an HTTP directory index, zip members `<zip url>::<member or glob>`
  (`fnmatch` syntax, `*` also crosses `/`), or plain file urls; several urls are taken together, a file named
  twice counts once. A zip glob leaves out macOS sidecars (`__MACOSX/...`, `._name`). **How to choose them:** one
  array is the files of one series: one well and field, one folder. A glob that matches nothing raises with how
  the files of the folder or zip are named (each run of digits written `N`, with the count and one name of each
  form), which shows what tells the series apart.
- **`key`** (must be set): a regular expression (Python `re`, searched in a plain file's url, or in a zip
  member's name with its folders) with named groups: `(?P<t>\d+)` around the number that counts the frames and
  `(?P<c>...)` around the part that names the channel. Example: `_T(?P<t>\d+)_Z0001_C(?P<c>\d+)\.tif$`. **How to
  choose it:** bind the urls without `key`; the error lists how the chosen files are named
  (`'C-N_FN_TN_ZN_CN.tif' (54 files, e.g. '.../C-02_F0001_T0001_Z0001_C01.tif')`). Put the `t` group around the
  number that counts time points and the `c` group around the one that counts channels; the record or the
  dataset's README says which is which. A chosen file the expression reads no key from raises (narrow the glob),
  and so do two files of one frame and channel (the glob covers two series: two fields, two folders).
- **The order of the frames** is the order of the numbers the `t` group reads, compared as numbers: `T2` before
  `T10`, and `T02` is frame number 2. That number in the name is what the snippet takes the order from; the
  order of the urls, of the listing and of the zip is not used, and nothing in these TIFFs states a time. Frame
  0 of the array is the lowest number kept. A `t` key that is not a whole number raises.
- **Axes.** Both groups: `tcyx`. `t` alone: `tyx`, one file per frame. The array always has `t`, also with one
  frame (`[1, 2, 1900, 1900]`). The channels are in the order of their keys, runs of digits compared as numbers
  and anything else as text, or in the order of `channels`.
- **Every frame has every channel.** A frame that lacks a file of a channel raises at open; the error gives
  each channel key with how many frames have it and which (`'02' (13 frames: 1..13), '05' (1 frame: 14)`), and
  that is what `frames` and `channels` are chosen from.
- **`frames`** (optional): `[first, last]`, the lowest and the highest frame number kept, as the names count
  them, both included. Files of other frames are left out before anything else is checked. **How to choose
  it:** from the channel error above, when the urls also name an acquisition that is not part of the series: a
  terminal time point with another channel set stays out with `[1, 13]`, and is an array of its own with
  `[14, 14]` and its `channels`. A character class in the glob (`T000[1-9]`, `T001[0-3]`) does the same; `frames`
  says it in one url. A range that keeps no file raises with the frame numbers there are.
- **`channels`** (optional): the channel keys that form the `c` axis, in the order given, e.g. `['01', '05']`.
  A key is the text the `c` group matches (a number in the binding is taken as its text, and `'1'` is not
  `'01'`). Without it the axis holds every channel the kept files have, in key order. **How to choose it:** from
  the channel error, or from what the record says the channels are; a key the files do not have raises and
  lists theirs.
- **`gaps`** (optional): frame numbers that are not evenly spaced (1, 2, 3, 5) raise at open, naming where they
  jump: a frame is missing there, so the frames on its two sides are not one interval apart, and the harness
  cannot see that from a shape. `gaps: true` presents the frames there are, in number order; `frames` can keep a
  run without a gap instead. Numbers with one step other than 1 (0, 5, 10) are evenly spaced.
- **`pair_urls`, `pair_key`** (optional, on a label): the `urls` and `key` of the raw it pairs with.
  `open_array` reads that array's frame numbers from its file names (within `frames`; no file is opened) and
  raises unless they are this array's frame numbers, listing the numbers found on one side only. Frame i of the
  label is then frame i of the raw by the numbers in the names, compared as numbers (`mask_007` pairs with
  `T7`). Without them the pairing rests on the binding's `reasons`, since the harness compares shapes only.
  Cost: nothing beyond the listing, which the raw has read.
- **Files.** Each file must be a TIFF of exactly one grey page (integer or float samples; strips or tiles, any
  compression tifffile and imagecodecs decode), and all files of an array must have one height, width and
  dtype. The first file's header is read at open and gives the shape and dtype; every other file is checked
  when it is first read, and the error names the file and what it holds. A file of several pages, an RGB or
  palette page and a file that is not a TIFF are refused.
- **Values** are the stored samples in native byte order. A min-is-white page is not inverted.
- **Access** `plane`: a file is one channel of one frame. Open reads the listing (the directory index or the
  zip's directory) and the header of the first file, no other file, so an array of 52 files opens as fast as
  one of 2. A read then takes the files of the frame and channels it names. A file that can be read by range (a
  plain url, a stored zip member) is read through `io.open`: its header once, and of an uncompressed page only
  the rows the read covers; any other page is decoded whole. A deflated zip member cannot be read in part: it
  is fetched whole (`io.fetch`, which checks its CRC-32). Files decoded whole are kept while the reads stay on
  one frame.
- **Voxel size.** The pixel size of an ImageJ TIFF that names a unit (`unit` with X/YResolution), from the
  first file, for y and x; otherwise `None`. A plain TIFF's resolution tags are not read: they are usually a
  print resolution (96 dpi in the example). Time has no entry, and the snippet reads no frame interval.

## Known limits

- Bytes: `io` reads in 1 MiB blocks, and a file's header is read before its rows. Where the IFD lies at the
  end of the file, as in the example (pixels from byte 8, the IFD and its strip tables after them), a file's
  header costs its first and its last block, about 2 MB of a 7.2 MB file, once per file and job; a 256 x 256
  crop then costs the block or two its rows lie in. A whole frame of C channels costs C files.
- Open reads one file's header. A file of another size, dtype or layout further on is found when it is read,
  not at open.
- Memory: the region a read returns, and for pages that must be decoded whole the files of one frame.
- One page per file. Files that are stacks, hyperstacks or RGB images are other snippets' work, and so is a
  series with z planes (a file per frame, plane and channel): a `z` in the name is not read, so `key` must tell
  such files apart or the open raises that two files are one frame and channel.
- The frame numbers and channel keys are texts of the file names; nothing is read from OME or ImageJ metadata,
  and no acquisition time is read. The snippet cannot tell whether the numbers count frames in the order they
  were taken; the binding's `reasons` say why they do.
- The grid must be full for the channels of the `c` axis. Frames that lack a channel are not skipped.

## Example

`examples/s-biad2515-hela-staurosporine-apoptosis-timelapse.yaml`: BioStudies S-BIAD2515, live HeLa cells in a
96-well plate imaged at 13 time points in four channels (C01 Hoechst 33342, C02 to C04 the ChromaLIVE
channels), then fixed and imaged once more (T0014: C01 and C05, AnnexinV). One flat HTTP folder of 6482 files:
6480 TIFFs `<well>_F<field>_T<time>_Z0001_C<channel>.tif` of 7,225,258 bytes each (1900 x 1900 `uint16`,
little-endian, uncompressed, 634 strips of 3 rows from byte 8, the IFD at byte 7,220,008; no ImageJ or OME
metadata), a file list and a json.

- Raw: well C-02 field 1, `tcyx` (13, 4, 1900, 1900) `uint16`: t 0..12 = T0001..T0013, c 0..3 = C01..C04. The
  glob `C-02_F0001_T*_Z0001_C*.tif` names 54 files; `frames: [1, 13]` keeps the 52 of the live series and
  leaves out T0014. The other 119 well and field groups are bound the same way.
- No labels: the deposit's only annotation is the AnnexinV intensity image, which is not a mask.

Checked on the real files: seven files of the series (t, c = 12,0; 0,0; 0,3; 5,2; 8,1; 9,3; 12,3) read whole
through the snippet, and a random 256 x 256 crop and a stepped region of each, equal `tifffile.imread` of the
same file fetched whole. t=12, c=0 is `C-02_F0001_T0013_Z0001_C01.tif` with values 0..1207, mean 19.1, the
record's value range. The terminal acquisition opened with `frames: [14, 14]`, `channels: ['01', '05']` is
(1, 2, 1900, 1900), and its c=1 equals `C-02_F0001_T0014_Z0001_C05.tif` (0..8242, mean 110.9, the record's). The
two character-class globs of the issue's draft give the same 52 files in the same order. Without `frames` the
open raises: `channel '02' has no file for 1 of the 14 frames: 14; the files have 14 frames (1..14) and the
channels '01' (14 frames: 1..14), '02' (13 frames: 1..13), '03' (13 frames: 1..13), '04' (13 frames: 1..13),
'05' (1 frame: 14)`.

Cost: smoke of the example fetched 3,538,835 bytes in 31 s, all of them at open (the folder's index of 6482
names, 1,556,457 bytes, and the first file's first and last block, 1,982,378; the patch it reads lies in the
first block). A first 256 x 256 crop of another file fetched 4,079,530 bytes (its header's two blocks and the
two blocks of its rows), a second crop of that file 1,048,576. `harness crop --n 4`, with the index held, wrote
four crops of frame 8, channel 0 (nuclei) for 9,207,636 bytes: the first file's header and the whole file of
that plane, which the crop job reads once for its four crops.

The paths these files do not take (zip members stored and deflated, compressed, tiled, multi-strip and
big-endian pages, float samples, ImageJ pixel size, `tyx`, names whose text order is not their frame order,
`channels`, `gaps`, `pair_urls`, the refusals) were run on synthetic files over the harness's local range
server.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
