# tiff-json-named-channels-zip-canvas-i961

Reads a set of TIFF frames that **differ in height, width, dtype and channel layout**, one file per field of
view, each with a JSON file beside it that **names its channels**, chosen by glob from the members of a zip, as
one array: one file per z plane on a canvas, the channels chosen **by name**. It was written for the annotated
frames that Celldetective publishes (Zenodo 17068651): `<name>.tif`, `<name>_labelled.tif` and `<name>.json` side
by side, where one folder holds frames of 3, 4 and 5 channels, stored as planar samples of one page or as grey
pages, in an order that only the JSON tells.

| form | params | files | array |
|---|---|---|---|
| frames | `channels` | 1 to N planes each, named by `<name>.json` | `zcyx`, c in the order of `channels` |
| masks | no `channels` | one grey image each | `zyx` |

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is `canvas` (height,
width). A file's pixels sit unchanged at the **top left** of its plane (row 0, column 0), so a pixel's row and
column in the array are its row and column in the file; the rest of the plane is 0. Nothing is cropped, resampled,
rescaled or normalised, and no channel is filled in.

## What it reads

- **URLs.** Each url is a file or a glob the harness expands (`io.expand`): `<zip url>::<member glob>` (`*` also
  crosses `/`), `<zip url>::<member>`, a plain url, or `<dir url>/::<glob>`. This snippet takes globs. Every file
  is one z plane; the same file name in two folders is two planes. A glob that matches nothing, a member the zip
  does not have and a file named twice raise.
- **A frame's planes.** Either the pages of a grey TIFF (one sample per pixel, MINISBLACK, all pages of one size
  and type; ImageJ hyperstacks `CYX` and single images), or the samples of a TIFF of one page (tifffile writes
  an array of 3 or 4 channels so: photometric RGB, planar, a `{"shape": [4, 512, 512]}` description). Unsigned,
  signed and float samples, either byte order, strips or tiles, compressed or not. Palette files, and files of
  several pages with several samples each, raise.
- **A frame's JSON.** `<name>.json` beside `<name><suffix>` (without `suffix`: the file's extension replaced by
  `.json`), a mapping with `"channels": [<a name for each plane, in file order>]` and, optionally,
  `"spatial_calibration": <micrometres a pixel>`; other keys are ignored. The number of names must be the
  number of planes. Channel j of the array is, in each file, the plane its JSON gives the j-th name of
  `channels`: a frame stored `brightfield, dead, effector, live` and one stored `fluo, effector, live, dead,
  brightfield` give the same array channels.
- **One kind per array.** Every file must have every name of `channels` exactly once, a type the array's dtype
  holds exactly (the first file's, or `dtype`), the first file's `spatial_calibration`, and fit the canvas. A file
  that does not raises and says what it has. Split a set that mixes kinds into arrays by glob.
- **Masks.** Without `channels` no JSON is read and each file must be one grey image; int16 ids stay int16.
- **Array.** `access` is `plane`. `voxel_size_nm` is `{"y", "x"}` from the first file's `spatial_calibration`
  (µm × 1000) in the frame form, `None` where the JSON gives none and in the mask form. z is a stack of
  independent images, not depth.

## What open and read cost

- **Open, with `canvas`:** the zip's directory, the first file's first IFD and, for frames, its JSON (one small
  request). The IFD comes from the first 64 KiB of the member, inflated from a range read of the zip; a member
  deflated to 256 KiB or less (the masks) is fetched whole instead, one exact request. Pairing is checked from
  the directory.
- **Open, without `canvas`:** the same for every file (two requests a frame, one a mask), and every file is
  checked there.
- **Read:** the plane's member is fetched with `io.fetch` of `<zip>::<member>` (never the zip) and, for frames,
  its JSON; the file is checked against the canvas, the dtype, `channels` and the pixel size; only the strips
  or tiles of the planes asked for that meet the region are decoded. The last file stays open, so the channels
  of one crop cost one fetch.

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them) and the zip's listing
(`harness list`).

- **urls, `suffix`, `not_suffix`:** globs anchored at the folder. For frames `suffix: .tif` and, where the masks
  lie beside the frames and the glob matches both, `not_suffix: _labelled.tif`. For masks the same globs with
  `_labelled.tif` for `.tif`, `suffix: _labelled.tif` and `pairs_suffix: .tif`: open then fails unless masks and
  frames are the same names, so planes pair.
- **`channels`:** open a frame array with a name no file has (`channels: ['?']`); the error lists the first
  file's names, e.g. `the channels 0 'brightfield_channel', 1 'dead_nuclei_channel', 2 'effector_fluo_channel',
  3 'live_nuclei_channel'`. Give the names wanted, in the order wanted. Opened without `canvas`, a file that
  lacks one raises at open with its own names: keep the names all files have, or bind the files that have more
  as another array.
- **`canvas`:** open once without it and take y and x of the shape `harness smoke` reports (cheapest on the
  masks, which are small); use the same canvas for a raw and its labels. Without `canvas` every file is also
  checked for type, channels and pixel size at open, so a set that mixes kinds says so there, naming the file
  that differs: split the urls by the names such files share until each array opens.
- **`dtype`:** only for an array that is to hold files of several types (`float32` holds uint16 and int16
  exactly). Not for labels: a stage writes integer ids.

## Known limits

- With `canvas`, a file that does not fit, lacks a channel or is of another type or pixel size is found when
  it is read, not at open. Bind the canvas as measured, and open once without it.
- The fill is 0 and cannot be told from data by its value (0 is the masks' background). The harness draws crops
  anywhere on a plane; where sizes spread widely, bind one array per group of similar sizes.
- A plane's file is fetched whole for any region on it: a deflated zip member cannot be read from its middle.
- Which plane is which channel is taken from the JSON alone; ImageJ's own axes are not consulted, so a z or time
  stack whose JSON happened to list as many names as it has pages would be read as channels.
- Two pixel sizes are compared as the JSON writes them (0.2 is not 0.20001).
- NaN in float frames is passed on as it is.
- Deflated members of a plain zip url, uncompressed strips, tifffile planar samples (3 and 4), ImageJ pages
  (1, 2, 4 and 5; uint16, float32) and ImageJ int16 masks are the example's. Stored members, plain urls, tiles,
  compressed strips, big-endian files and `dtype` over mixed files were not met there.

## Example

`examples/zenodo-17068651-celldetective-nk-mcf7-segmentation.yaml`: the three `db_*.zip` of Zenodo record
17068651 (336, 629 and 510 MB; 122, 105 and 135 frames, every file member deflated). What the frames are, from
the first IFD and JSON of all 362:

| zip | frames | layout | dtype | µm/px | size |
|---|---|---|---|---|---|
| mcf7 | 75 | 1 page, 4 samples | uint16 | 0.3112 | 512x512 |
| mcf7 | 19 | 1 page, 3 samples (no effector channel) | uint16 | 0.3112 | 512x512 |
| mcf7 | 18 + 4 | 4 and 5 pages | uint16 | 0.3112 | 527x502 to 1475x1377 |
| mcf7 | 6 | 5 pages | float32 | 0.1568 | 896x969 to 1628x1628 |
| NK | 68 + 9 | 1 page, 4 and 3 samples | uint16 | 0.3112 | 512x512 |
| NK | 9 | 4 pages | uint16 | 0.3112 | 484x764 to 726x839 |
| NK | 3 | 5 pages | uint16 | 0.1568 | 890x919 to 1036x1095 |
| NK | 16 | 5 pages | float32 | 0.1568 | 1024x1024 (8), 1628x1628 (8) |
| RICM | 93 + 42 | 1 and 2 pages | float32 | 0.2 (119), 0.125 (16) | 1002x1004, one 505x565 |

The channel order differs between these kinds (four orders of the same five names), and within the first two
zips the dtype and the pixel size differ too, so the binding has eleven raws, each the globs of one kind, and
one label for each.

Tested:

- **Every frame, pixel for pixel**, on the three zips read whole and served to the snippet through a local
  stand-in for `io` that, like the harness, refuses to open a deflated member by range. Each of the binding's 22
  arrays was opened without `canvas` (the measured canvases are the binding's) and with it; the 22 raw globs
  match each of the 362 frames once; every plane of every raw and label, read whole, equals a separate decoding
  of its member (`tifffile.imread`, channels picked by the JSON's names) at the top left, with 0 elsewhere;
  every mask has its frame's height and width; patches with steps and single channels equal the whole plane's.
  Mask ids run from 0 to 255 at most, none negative. 78 RICM frames hold NaN.
- **The issue's case**: `110_snap_0_1_46.tif` (one page, 4 samples) and then
  `20240723_activated_effector_bsFab_atto_200_0061_roi_1200_1895_291_1465.tif` (5 pages) as two planes of one
  array of four named channels: both read, equal to the separate decoding.
- **Errors**: an unknown channel name, a frame opened without `channels`, `channels` on a mask, a file that lacks
  a channel, two types, two pixel sizes, a canvas too small, masks matched by a frame glob and a glob that
  matches nothing each raise the message that names the file and what it has.
- **`harness smoke`** on the binding from `zenodo.org`: ok, no warnings, 22 arrays opened, 14,573,611 bytes
  fetched in 40 requests, 15 minutes (the host answered 318 further requests with 429, which the harness waited
  out). Its patch is the top left of plane 0 of raw 0 and of its label, so it read pixels of a frame.
- **`harness crop --n 4`** (seed 1) on the binding: 4 of 4 crops, two from raw 3 (a 512x512 frame of 4 planar
  samples) and two from raw 8 (a 1628x1628 frame of 5 float32 pages), each with its mask (10 ids and 1 id in the
  two crops placed on an annotation); none rejected for content, 2 draws for overlap, no warnings; 59,276,246
  bytes fetched in 9 minutes. The brightfield channel of the first crop shows the cells its mask outlines.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
