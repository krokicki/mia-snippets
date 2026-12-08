# tiff-zip-channel-files-krokicki-104

Reads a set of single-page grey TIFF files in which every file is one plane of one channel
(`img_t=7_ch=3.tif`), and presents it as one array with a `c` axis: `zcyx`, the plane and the channel of each
file read from its name. The same snippet reads the files that have one file per plane (label images of the
same frames) as `zyx`, and checks that a label and its raw have the same planes.

It exists because the catalog had no way to build a channel axis from TIFF files of a zip.
`tiff-zip-staged-glob-krokicki-53` reads such files one channel at a time (`zyx`), so a four-channel image is
four arrays; `tiff-channels-glob` stacks every file as a plane, channels interleaved; `png-channels` and
`tiff-targz-members` build a `c` axis for PNG and tar.gz only.

- **URLs.** Zip members, `<zip url>::<member or glob>` (`fnmatch` syntax, `*` also crosses `/`), or plain file
  urls, or `<dir url>/::<glob>`; several urls are taken together. A glob leaves out macOS sidecars
  (`__MACOSX/...`, `._name`). **How to choose them:** one array is the files of one folder and one kind, e.g.
  `<zip>::.../video_0/img_t=*_ch=*.tif`. A glob that matches nothing raises with the zip's folders and the
  number of files in each.
- **`key`** (must be set): a regular expression (Python `re`, searched in a zip member's name with its folders,
  or in a plain file's url) with named groups: `(?P<z>...)` around the part of the name that is the plane (a
  time point, a slice) and `(?P<c>...)` around the part that is the channel. Example:
  `img_t=(?P<z>\d+)_ch=(?P<c>\d+)\.tif$`. **How to choose it:** bind the urls without `key`; the error lists
  how the chosen files are named, each run of digits written `N`, with the count and one name of each form
  (`'img_t=N_ch=N.tif' (76 files, e.g. '.../img_t=1_ch=1.tif')`). Put a group around the number that counts
  planes and one around the number that counts channels; the dataset's README or record says which is which.
  A chosen file the expression reads no key from raises (narrow the glob), and so do two files with one plane
  and channel (the glob covers two folders).
- **Axes and order.** Both groups: `zcyx`. `z` alone: `zyx`, one file per plane. `c` alone: `cyx`, one plane.
  The planes are in the order of their keys and so are the channels: runs of digits compare as numbers (`t=2`
  before `t=10`), anything else as text. The order of the zip and of the urls is not used. z is whatever the
  names count, here time points; it is not a depth.
- **Every plane has every channel.** A plane that lacks a file of a channel raises at open; the error gives
  each channel key with the number of planes that have it.
- **`channels`** (optional): the channel keys that form the `c` axis, in the order given, e.g. `['1', '3']`.
  A key is the text the `c` group matches (a number in the binding is taken as its text). Without it the axis
  holds every channel the files have, in key order. **How to choose it:** from the error above when a channel
  is incomplete, or from what the record says the channels are; a key the files do not have raises and lists
  theirs.
- **`pair_urls`, `pair_key`** (optional, on a label): the `urls` and `key` of the array it pairs with.
  `open_array` reads that array's plane keys from its file names (no file is opened) and raises unless they are
  this array's plane keys, listing the keys found on one side only. Without them the pairing rests on the
  binding's `reasons`, since the harness compares shapes only. Keys are compared as text (`07` is not `7`):
  write both expressions so that they capture the same text. Cost: nothing beyond the zip's directory, which
  the paired array has read.
- **`dtype`** (optional): the dtype the array presents when files store another, e.g. `uint16` for track ids
  that one folder stores as `float32`. Each file is converted when it is read, and a value that is not the same
  number in the new dtype (a fraction, a negative number for an unsigned dtype, one out of range, NaN) raises,
  naming the file and the value. Without it the array has the first file's dtype and a file of another dtype
  raises at read. **How to choose it:** leave it out; set it when a read raises that a file stores another
  dtype than the first, or when label ids are stored as floats (the opened array then reports a float dtype).
- **Files.** Each file must be a TIFF of exactly one grey page (integer or float samples; strips or tiles, any
  compression tifffile and imagecodecs decode), and all files of an array must have one height and width. The
  first file's header is read at open and gives the shape and dtype; every other file is checked when it is
  read, and the error names the file and what it holds. A file of several pages, an RGB or palette page and a
  file that is not a TIFF are refused.
- **Values** are the stored samples in native byte order. A min-is-white page is not inverted, and label
  values are not renumbered.
- **Access** `plane`: a file is one plane of one channel. A deflated zip member cannot be read in part, so it
  is fetched whole (`io.fetch`, which checks its CRC-32), decoded, and kept while the reads stay on the same z
  plane: its channels, and several crops of it, cost one fetch and one decode per file. A file that can be
  read by range (a stored member, a plain url) is read through `io.open`: of an uncompressed page only the rows
  asked for are fetched, any other page is decoded whole.
- **Voxel size.** The pixel size of an ImageJ TIFF that names a unit (`unit` with X/YResolution), from the
  first file, for y and x; otherwise `None`. A plain TIFF's resolution tags are not read: they are usually a
  print resolution. z has no size: it is whatever the file names count.

## Known limits

- Bytes and time: one request per file. A crop of a `zcyx` plane with C channels costs C files; reading an
  array whole costs all of its files (about 12 MB and 45 s for the 76 raw and 19 seg files of one folder of the
  example).
- Open reads one file's header. A file of another size, dtype or layout further on is found when its plane is
  read, not at open.
- Memory: the decoded files of one z plane (C pages), and the region a read returns.
- One page per file. Files that are stacks, hyperstacks or RGB images are other snippets' work.
- `channels` and the keys are texts of the file names; nothing is read from OME or ImageJ channel metadata.
- The grid must be full for the channels of the `c` axis. Planes that lack a channel are not skipped; narrow
  the urls to the complete planes.

## Example

`examples/figshare-25766259-division-detection-tracking-confocal.yaml`: four-channel confocal time-lapses of
live cells with tracking annotations (figshare file 46163280, one zip of 175,060,057 bytes, 2577 deflated
members of which 1265 are macOS sidecars and 1292 TIFFs).

- Raw: `Tracking/video_{0,1,2}/img_t={1..19}_ch={1..4}.tif`, 512 x 512 `uint8`, uncompressed, one strip. Each
  video is `zcyx` (19, 4, 512, 512): z 0..18 = t 1..19, c 0..3 = ch 1..4.
- Labels: the tracking maps `Tracking/video_{0,1,2}/{1..19}.tif`, `zyx` (19, 512, 512) `uint16`: one pixel per
  cell holding the number of its track, 8 to 51 pixels a plane, ids up to 207. The maps of video_0 and video_1
  are big-endian `uint16` ImageJ files; those of video_2 are `float32` holding whole numbers, which the binding
  presents as `uint16` with `dtype`.
- Pairing: `pair_urls` holds on all three. It was also checked against the data: every spot of each video's
  `_Tracks.xml` at TrackMate frame f lies on a dot of map f+1, and the dots lie on bright cells of the raw frame
  of the same number, not of the transposed image or of the frame the zip's name order would give.

Every plane of the three raws, their tracking maps and their `seg_t=N.tif` files, and of the ten
`Division Detection/video_{0..9}` folders (raw and seg), read whole and as a random 256 x 256 crop of each
channel, was compared with `tifffile.imread` of the same member of the zip downloaded whole: equal (1292 files,
176,522,890 bytes fetched member by member). Smoke of the example fetched 1,484,109 bytes in 5 s (the zip's
directory and one frame); `harness crop --n 4` wrote four crops, each one channel of one frame with its dots.
The paths this zip does not take (stored members read by rows, compressed, tiled and big-endian pages, plain
urls, ImageJ pixel size, the refusals) were run on synthetic files over the harness's local range server.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
