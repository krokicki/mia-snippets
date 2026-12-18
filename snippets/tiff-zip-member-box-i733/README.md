# tiff-zip-member-box-i733

Reads one TIFF (multi-page or single page) with `tifffile`, from a zip member (`<zip url>::<member>`) or a
plain URL. Exactly one URL per array. Supersedes `tiff-zip-member-i566`: it takes the same params (`axes`,
`channel`, `all_channels`, `z_first`/`z_last`, `y_first`/`y_last`, `dtype`, `orientation`) with the same
meaning and, with only those, presents the same array (axes, shape, dtype, voxel size, access, values). It adds:

- **A run of columns** (`x_first`, `x_last`), beside the runs of planes and rows. The array is the picture's
  columns `x_first..x_last` (0-based, both ends included) of its rows `y_first..y_last` of its planes
  `z_first..z_last`; its index 0 on each axis is the file's `*_first`. Any end may be left out and is then the
  file's own. These are the `x_first`/`x_last` of `tiff-zip-member-box-i90`.
- **Columns of a read by offset.** Where a plane is read by byte offset (a one-IFD stack, one channel's strip),
  a staged file is read row by row from the first column asked for to the last, so a read costs its box and not
  its rows' full width.

Why it exists: in `zenodo-17637147-femur-vesseltree-young-female-mouse` the raw is a whole femur, one file per
channel, each a 16.2 GB uncompressed uint16 ImageJ stack of 658 x 5808 x 2124 voxels written behind a single IFD
(ImageJ's way past 4 GiB), inside a deflated zip member. The masks (449 x 627 x 1167) cover one box of that grid:
449 of its planes, rows 1485..2111, columns 664..1830. Of the catalog's snippets, `tiff-zip-member-box-i90` cuts
columns but reads plane `k` as `series[0].pages[k]`, which a one-IFD stack does not have (`IndexError` on every
plane but the first), and `tiff-zip-member-i566` reads the stack by offset but cuts planes and rows only, so its
raw was 2124 columns wide against the masks' 1167.

A box is a fixed part of the file that the binding declares; the snippet does not sample or choose anything,
and the harness draws every crop inside the array it is given (SPEC §2, pure readers).

## What it reads

- **Access.** A stored zip member or a plain file on a server that honours Range is opened with `io.open`
  (`access: plane`): the TIFF header, the IFDs tifffile needs and the requested planes are fetched. A deflated
  member (or a server without Range / Content-Length) raises `NeedsFetch`; the snippet then stages the whole
  file with `io.fetch` (`access: file`). `open_array` reads headers only.
- **Axes.** tifffile's `series[0].axes`, mapped to `czyx`: `Z`/`Q`/`I` → `z`, `C`/`S` → `c`, `Y`, `X`.
  Size-1 axes other than y/x are dropped. The native order is kept (an RGB `YXS` file is `yxc`, an LSM `ZCYX`
  is `zcyx`). Any other axis (`T`, …) or two letters mapping to the same axis fails with a message asking for
  `params.axes`. With `channel` the `c` is then removed.
- **A stack with one IFD for all its planes** (ImageJ's way past 4 GiB: the description says `images=N`, the
  file has one page, and the planes follow page 0's data) is read by byte offset: plane `k` lies at
  `page 0's data offset + k * plane bytes`. The open refuses such a file unless the page is plain contiguous
  samples and the file is long enough to hold every plane.
- **One channel by offset.** When the pages store their samples apart (TIFF planar configuration "separate")
  and uncompressed, and the page read has one strip per sample of the full plane's size, a read of one channel
  (`channel`, or a region with one `c`) seeks to that channel's strip.
- **What a read by offset reads.** The rows from the first to the last the region asks for. Of a staged file
  (`access: file`), where a seek costs nothing, each of those rows from the first column asked for to the last:
  a 256 x 256 patch of the example's 2124-column uint16 planes is 131,072 bytes of the staged file, not the
  1,087,488 of its full rows. Of a file read by range (`access: plane`) the rows are one read, as in
  `tiff-zip-member-i566` (`io` fetches 1 MiB blocks, which a narrower read would not save), and are cut to the
  columns asked for before anything else is done with them. The values are the same either way.
- **Every other page** is decoded whole by tifffile, `asarray(key=k)`, and then cut: compressed or tiled pages,
  several strips per sample, interleaved samples (RGB), a read of all channels.
- **Orientation.** The TIFF `Orientation` tag (274) of the series' first page says where the page's stored row
  0 and column 0 lie in the picture. Without the tag, or with 1, the page is read as stored. With 4 the rows
  are stored from the bottom up, with 2 the columns from right to left, with 3 both: the array presents them
  turned round, so that its row 0 is the top of the picture and its column 0 the left. Only the selection
  changes, through every read path above. Values 5 to 8 exchange rows and columns, and the open refuses them,
  naming the value and the two choices of `orientation`. A value TIFF does not define is taken as the default.
  With `orientation: stored` the tag is not looked at. Runs of rows and columns count in the picture, after the
  tag is applied.
- **dtype.** `params.dtype` when set, else the file's. Checked at `read`, not at `open`: a page decoded whole is
  checked whole, and a plane read by offset is checked on the rows and columns of the read. The error names the
  file and the plane, says which kind of value stands in the way and, when the numbers are whole and
  non-negative but too large, the smallest dtype that holds them.
- **Voxel size.** OME `PhysicalSize{X,Y,Z}` (with units); a Zeiss LSM's `VoxelSize{X,Y,Z}` (metres, as
  nanometres); or ImageJ `unit` + `X/YResolution` + `spacing`. Otherwise `None` (plain TIFF resolution tags
  describe print size, not voxels). A run of planes, rows or columns does not change it.
- **Channels of a Zeiss LSM.** One line per channel, in file order, in the error that asks for `channel`:
  `<index>: <name> (colour #RRGGBB) - track '<name>', laser <nm>, detector <name>, filter <name>, dye <name>`.
  The name and display colour are `ChannelColors` of CZ_LSMINFO. A name `<data channel>-T<n>` points at the
  n-th acquired track of the scan information; when that track has a detection channel of that name, the line
  adds the track's name, its lasers, and the channel's detector, emission filter or detection band, and dye.
  A data channel named `ChD` is Zeiss's transmitted-light detector, marked as such. Everything else on a line is
  the file's own words, cut to 60 characters.
- **A read of no plane** (an empty `z` slice) returns an empty array of the selection's shape.

## Params

All optional, except that a Zeiss LSM with several channels needs `channel` or `all_channels`. None needs
`harness describe`'s format parsers: each is chosen from the record, from the files' documentation, or from this
snippet's own errors, as said below.

- `z_first`, `z_last`, `y_first`, `y_last`, `x_first`, `x_last`: the box of the file that forms the array, as
  0-based indices with both ends included: planes, then rows counted from the picture's top, then columns
  counted from its left. **How to choose them:** from what the dataset says about where its labels lie on the
  raw's grid (a ROI table in its guide, an origin in a file's metadata, a cropping script), turned into 0-based
  voxel indices; a 1-based range `a-b` is `a-1 .. b-1`, and an origin in micrometres is divided by the voxel
  size. The array's shape is then `last - first + 1` on each axis and must be the label's shape: `harness smoke`
  compares shapes, not offsets, so the offsets rest on the evidence the binding's `reasons` give. A run that
  does not fit fails at open and names what the file has, for example
  `params.x_first 664 .. x_last 2124 is not a run of the file's 2124 columns (0-based, both ends included)`,
  and a run on an axis the file lacks names the file's axes. **Give a raw and its label the same box** when both
  files are on the whole grid; a label file that is already the box takes no run. A crop's `plane.z` and `box`
  in `crop.json` count from the run's start: file plane = `plane.z + z_first`, picture row = `box.y + y_first`,
  picture column = `box.x + x_first`.
- `axes`: one `czyx` letter per axis of tifffile's series after the size-1 non-y/x axes are dropped, in
  tifffile's order, including a `c` that `channel` collapses. Use it only when the file's own axes are wrong
  (a plain multi-page TIFF is `IYX` or `QYX`, read as `zyx` without it; when its pages are channels,
  `axes: cyx`). A wrong number of letters fails at open with the file's axes and shape.
- `channel`: 0-based index on the channel axis (tifffile `C`, or `S` for samples). For a Zeiss LSM, bind
  without it and run `harness smoke`: the error lists the channels. Take the one the labels annotate and say
  in `reasons` which line you chose. For any other file it fails at open, naming the number of channels, when
  the file has no channel axis or the index is out of range.
- `all_channels: true`: keep the `c` axis of a several-channel LSM. A crop then shows one channel drawn at
  random, so this is for a file whose every channel is a picture the labels fit. Not together with `channel`;
  changes nothing on a channelled file that is not an LSM.
- `dtype`: `uint8`, `uint16` or `uint32`, for a **label** file that stores whole numbers in a dtype the stage
  cannot take (a 0/255 mask or ids saved as float32). Choose the smallest that holds the record's largest
  value; if it is too small, or the file is not whole numbers after all, the read fails and says which dtype
  holds the values or that none does. Leave it out for raw images.
- `orientation`: `file` (the default) or `stored`. Leave it out. Set `stored` only on evidence that a file's tag
  is not true: the open refused a tag of 5 to 8 and the array's pair is stored the same way, or a measurement
  shows the array mirrored against its pair with the tag applied and in place without it. Any other value fails
  at open and names the two.

## Known limits

- Columns are cut from what was read except in a read by offset of a staged file: a page decoded whole is
  decoded whole for any region, and rows read by range are read at their full width.
- A staged file is read with one seek and one read per row of the box. That is cheap on a local file and is
  why a file read by range is not read that way.
- `dtype` is checked on what a read covers, not on the whole file at open. Where `tiff-zip-member-i566` checked
  the full width of the rows read by offset, this snippet checks their columns of the read: a value that does
  not fit and lies outside every read is not met. It names unsigned types only.
- The offset paths trust the layout tifffile reports: a one-IFD stack whose ImageJ description states the wrong
  plane count is read with the wrong shape, as ImageJ itself would read it.
- The channel list is read for a Zeiss LSM only. An OME-TIFF or an ImageJ hyperstack with several channels
  keeps its `c` axis without `channel`, and an out-of-range `channel` there names only their number.
- The Orientation tag is read from the first page of the series and stands for all its pages; a tag that
  exchanges rows and columns (5 to 8) is refused, not applied. The array does not say that it was turned round.
- Only `series[0]`; other series and pyramid levels are ignored. A generic multi-page TIFF (not
  ImageJ/OME/LSM/shaped) makes tifffile read every IFD at open.
- `voxel_size_nm` units other than nm/µm/mm (OME, ImageJ) are treated as unknown.
- No one-hot collapse of channels to class ids and no choice of one class of a class-id map.
- A deflated zip member is staged whole, however large: 16.2 GB on disk for each of the example's raws, from
  2.5 to 2.9 GB fetched.
- `smoke` warns that an array with `dtype` does not have the record's dtype. That is the declared conversion.

## Example

`examples/zenodo-17637147-femur-vesseltree-young-female-mouse.yaml`: the CD105 channel (`DS-AA464_C2.tif`) under
the CD105 vessel mask and the GPIX channel (`DS-AA464_C0.tif`) under the megakaryocyte mask, both raws with the
box `z 71..519, y 1485..2111, x 664..1830`, the labels without params. The binding's `reasons` say where the box
comes from. All four members are deflated, so each is staged whole (`access: file`).

| member | TIFF | array |
|---|---|---|
| `Fused_TIF.zip::Fused_TIF/DS-AA464_C2.tif`, `_C0.tif` (deflated, 2,818,126,790 and 2,532,169,027 B stored, 16,234,429,054 B each) | ImageJ 1.54p, big-endian, uncompressed uint16, **one IFD** for `images=658`, series `ZYX` (658, 5808, 2124), data from byte 382; unit µm, spacing 5.0001 | `zyx` (449, 627, 1167) uint16, `access: file`, voxel 2600.07 / 2600.07 / 5000.13 nm (x / y / z) |
| `CD105.zip::CD105/DS-AA464_shaft_1.tif` (2,070,008 B stored) | tifffile 'shaped', 449 uncompressed pages, axes `QYX`, uint8, values 0 and 255 | `zyx` (449, 627, 1167) uint8, `access: file`, no voxel size |
| `Megakaryocytes.zip::Megakaryocytes/DS-AA464_shaft_1_MK_binary.tif` (3,591,863 B stored) | tifffile 'shaped', 449 uncompressed pages, axes `QYX`, uint16, values 0 and 65535 | `zyx` (449, 627, 1167) uint16, `access: file`, no voxel size |

What was checked on the real files, through this snippet and the harness's loader and `io`:

- **The issue's test.** A binding of the CD105 mask with `{}` and `DS-AA464_C2.tif` with the draft's box
  `{z_first: 67, z_last: 515, y_first: 1485, y_last: 2111, x_first: 664, x_last: 1830}`: `harness smoke` ok, raw
  and label `[449, 627, 1167]`, no warnings, no errors, 2,821,529,083 B fetched. Smoke's patch is the read that
  raised `IndexError` in `tiff-zip-member-box-i90`; a 256 x 256 patch of array plane 0 (file plane 67) was read
  as well and equals the file's bytes (below).
- **`harness smoke` of the example binding**: ok, no warnings, no errors; raws `[449, 627, 1167]` twice, labels
  `[449, 627, 1167]` twice. Run in the workspace of the test above, where `DS-AA464_C2.tif` was already staged:
  2,536,687,411 B fetched with the draft's box, and 0 B (every member a cache hit) after the box's z run was
  corrected. A job that starts with an empty cache fetches both raws, about 5.36 GB, which is over the 5 GB cap
  of the documented smoke command; that is this binding's size, not a fault of the harness, and the worker's
  job needs a cap above it.
- **The reads are the file's bytes.** For each raw, against `numpy.memmap` of the staged member at the offset
  and byte order tifffile reports: ten 256 x 256 patches on planes 0, 1, 224, 448 and six drawn at random, three
  whole planes of the box, a box 32 planes deep, and the same plane read through the array of the whole file
  (658, 5808, 2124) and through the box. All equal.
- **Where the box lies.** The correlation of mask and raw, the mean over mask planes 224, 250, 280, 305, 330, 355
  and 380 (each mask holds labels on its planes 208 to 396 and nothing on the others), read through this
  snippet with the box moved a voxel at a time:

  | pair | z_first 67 | 69 | 70 | **71** | 72 | 73 | rows -1 / +1 | columns -1 / +1 |
  |---|---|---|---|---|---|---|---|---|
  | CD105 mask on C2 | 0.450 | 0.581 | 0.631 | **0.650** | 0.632 | 0.584 | 0.642 / 0.643 | 0.642 / 0.643 |
  | MK mask on C0 | 0.190 | 0.223 | 0.234 | **0.239** | 0.237 | 0.228 | 0.236 / 0.236 | 0.236 / 0.236 |

  Rows 1485..2111 and columns 664..1830 are where the dataset's guide and the debugging round put them. The
  planes are not: both masks fit the fused stack four planes deeper than the guide's `z 68-516`, on every one of
  the seven planes for CD105 and on six of seven for the megakaryocytes (the seventh is best at 72), so the
  example binds `z_first: 71, z_last: 519`. At that box the mean of C2 inside the CD105 mask is 356.0 against
  109.4 outside, and lower one plane, row or column to either side (348.6 and 351.8 a plane before and after,
  315.9 to 316.3 at four rows or columns).
- **`harness crop --n 8 --seed 3`** of the example binding: 8 crops, 4 of each raw, 0 B fetched (cached), 2
  draws rejected for content and 13 as unlabelled. Five crops lie on planes 257 to 394: in their previews the
  CD105 outlines lie on the vessel cross-sections of C2 and the megakaryocyte outlines on bright cells of C0.
  Three lie on planes 170, 171 and 202, where the masks are empty and the raw holds no tissue either: its 99th
  percentile there is 110 to 120, the background's, against 460 to 500 on planes 240 to 360 of C2, and
  planes 0 to 120 of the box (looked at every 24th) are zeros. The box is the masks' own extent, so the binding keeps all 449 planes;
  a binding that wants tissue only gives the labels `z_first: 208, z_last: 396` and the raws
  `z_first: 279, z_last: 467`.
  `harness verify` finds one thing on each crop, `crop.json has no licence`: the record block of the issue
  carries no licence, which is not this snippet's to give.

Not from real data, on files written for the purpose and served by the harness's range server (74 tests, kept
out of the repository because a snippet's pull request adds its directory only): for stored, deflated and plain
files holding a stack with an IFD per plane, a one-IFD stack (little- and big-endian), LZW pages, a tifffile
'shaped' stack, separate and interleaved samples, and Orientation tags 2, 3 and 4, every one of 61 regions
(ints, stepped, reversed, empty and overlong slices on each axis) equals the picture the writer was given, with
no params, with z and y runs, with `channel`, and with x runs alone and in a box; with the params
`tiff-zip-member-i566` has, the arrays and every read equal that snippet's, except that it raises on a read of
no plane; a staged file is asked for exactly the box's bytes (16 reads of 16 columns for a 16 x 16 patch) and a
range-read file for its rows in one read; `dtype` on a box that leaves a fractional value out; an x run that does
not fit, a non-integer `x_first` and an undeclared param are refused with the messages above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
