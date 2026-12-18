# ome-zarr2-zip-channels-i814

Reads **chosen channels, at one timepoint, of an OME-Zarr image (Zarr v2) whose store is a directory inside a
zip**. It is for images that keep everything in one array: the label-free image, the fluorescence images and
the label masks are channels of one `tczyx` array, so a raw is some of its channels and a label is another.

Written for issue 814 (S-BIAD1702, Cytoland virtual staining): twelve zips, each an OME-NGFF 0.4 HCS plate
`<name>.zarr` whose fields of view are `<row>/<column>/<fov>/0`, one `tczyx` float array each (iohub's layout).
`ome-zarr2-http-timepoint` opens such an array through the zip but selects no channel; `ome-zarr2-zip-i303`
refuses a `t` axis; the plain-Zarr zip readers cannot name five dimensions.

- **URL.** One level array of one image: its `.zarray` member, `<zip url>::<image dir>/<level>/.zarray`, or the
  array's directory (`…/<level>`, trailing slash or not). **Prefer the `.zarray` form in a binding**: it is a
  member of the zip, the directory is not, and `harness fetch` fetches every binding URL. The URL names the
  level, so any level can be bound (these plates have one, `0`). In a plate the image is a field of view:
  `…/a.ome.zarr.zip::a.zarr/0/0/49/0/.zarray`, `…::b.zarr/A/1/0/0/.zarray`.
- **A url that names no array** (the plate, a well, the image group, a misspelt path) is refused with the zip's
  Zarr v2 arrays listed, those under the url first, up to 40 of them and their number. `harness list <zip url>`
  prints the members too: the arrays are the directories of the `.zarray` members.
- **Several images as one array (globs).** Several urls, or a glob over the `.zarray` members of a plate
  (`<zip url>::<name>.zarr/*/*/*/0/.zarray`; `io.expand`, `fnmatch` syntax, `*` crosses `/`), are opened as
  **one array whose z planes are the images**, in url order (a glob's matches sorted by member name, so `1027`
  comes before `142` before `49`). That is done only when **each image is one z plane deep** (or has no z axis)
  and all have the same axes, shape and dtype: the 2D plates of this deposit. Anything else is refused with every
  image's axes, shape and dtype listed; an image with more z planes is bound alone, one url per binding entry. A
  raw and its label take the same urls, so plane k is the same image in both. A url repeated is opened once.
- **Group metadata.** The image group is the directory above the array; its `.zattrs` is read at open.
  - **axes**: the `multiscales` entry that lists the array's directory as a dataset `path`: OME-NGFF 0.4 axis
    objects or 0.3 names, from `t c z y x` (case-insensitive: these files write `T, C, Z, Y, X`), distinct, one
    per dimension, with `y` and `x`. Without `axes` (0.1 / 0.2, or no `.zattrs`) a rank-5 array is `tczyx`; any
    other rank raises.
  - **voxel size**: the dataset's `coordinateTransformations` `scale` times the multiscale's own, in nm through
    each space axis's `unit` (`picometer` … `meter`). **`None` when no `scale` is stated.** `identity`, which
    iohub writes where it knows no pixel size (the 2D test plates of this deposit), states none and is not read
    as 1 micrometer. Also `None` for a space axis without a unit this snippet converts, or a scale that is not
    positive. `translation` is not read. Images presented as planes report no size along z.
  - **channel names**: the `label` of each entry of `omero.channels`, when there is one entry per channel.
- **Time axis.** Not presented; `params.t` is the index read on it.
- **Channel axis.** `params.channel` decides: one channel, presented without `c`, or a list, presented as `c`.
- **`.zarray`.** `zarr_format: 2`, a bool, integer or float `dtype` (any byte order; the array reports the native
  one), `order` `C` or `F`, no `filters`, `compressor` `null`, `blosc` (any inner codec and shuffle), `zlib`,
  `gzip` or `zstd`, `dimension_separator` `/` or `.` (the default). Anything else raises at open, naming it.
- **Open.** `open_array` reads the zip's directory (`io.list`), and each image's `.zarray` and `.zattrs`, staged
  with `io.fetch` four at a time: a few hundred bytes to a few KB and one request each. No chunk.
- **Read.** `read` stages the chunk members that hold a voxel of its region, each whole with `io.fetch` (its own
  bytes in one request, several for a member over 8 MiB; the zip's CRC-32 checked; none when the dataset cache
  holds it; four at a time), and decodes them. Only those chunks: of a list of channels the ones asked for, of
  a stepped z range the planes it names. Up to 256 MiB of decoded chunks are kept per opened array, and always
  the last one.
- **Missing chunks.** A chunk the zip has no member for was never written and reads as `fill_value` (`null`
  reads as 0), as in Zarr. That is read from the zip's directory and costs no request.
- **Access.** `plane` when one chunk spans the whole yx plane of every image (all of this deposit), else `chunk`.

## Params

None needs anything but the binding, the record and this snippet's own errors to be chosen.

- **`channel`**: which channels of the array are presented.
  - an **int** is the 0-based index on the stored `c` axis; a **str** is the channel's `omero.channels` label,
    exactly as written (`Nuclei-Labels`). Either presents that **one channel without a `c` axis** (`zyx`): what
    a label needs, since the harness reads a label that has a `c` axis at the raw crop's channel index.
  - a **list** of ints and strs presents those channels **as the `c` axis, in the list's order** (`czyx`), also
    when it names one channel. That is a raw of several image channels.
  - **Required when the array has more than one channel.** Left out, open raises with every channel's index and
    name: `… The channels are: 0 'Phase_Density', 1 'Nuclei_Density', 2 'Membrane_Density', 3 'Nuclei-Labels'`.
    So does an index out of range, a name the image does not have, a name two channels share (use the index), an
    empty list or one that repeats a channel. Which channels are images and which are labels is in the record's
    array descriptions and usually in the names.
  - With several images a name is looked up in each image and an index is the same index in all; open raises,
    listing each image's channels, when that is not the same channels by name in every image.
  - May be left out when the array has one channel (not presented, as in `ome-zarr2-http-timepoint`) or no `c`
    axis; given on an array without a `c` axis it is an error.
- **`t`** (optional int): 0-based index on the time axis. Required when the axis is longer than 1 (open raises
  with the range); may be left out when it has one entry; an error when the array has no time axis. A label gets
  the same `t` as its raw.
- **`ids`** (optional, `true`): for a **label channel stored as floats that hold whole numbers**, as here, where
  the masks are channels of a float32 (float64) image array. A label array must be of an integer type (SPEC §2),
  so the channel is presented as the **signed integer type of the float's width** (float32 → `int32`, float64 →
  `int64`), value for value: nothing is rounded, scaled or renumbered. A read that meets a value that is not a
  whole number of that type (a fraction, NaN, infinity) **raises**, with the value, how many of the voxels read
  are such, and the channels: the channel is an image, not a label. The type is known at open and the values only
  at a read, so a wrong channel fails at the first read (in `smoke`), not at open. On an integer or bool array it
  changes nothing. It needs one channel: with a list as `channel` it is refused.

## Known limits

- **Images as planes are not a volume.** With several urls, z counts images that have nothing to do with their
  neighbours in z. Plane crops are right; a crop with a size along z would cross images, so a stage rule with
  `size: {z: …}` is not for such an entry.
- **Opening costs two requests an image** (`.zarray`, `.zattrs`), four in flight. `ftp.ebi.ac.uk` took 4 to 5 s
  a request while this was written: the 12 images of the example open in well under a minute, a plate of 138
  would take minutes. The channel names of every image are read because a name is looked up per image.
- **A chunk is staged and decoded whole**, also for one row of it. The 2D plates have one chunk a plane and
  channel (1 to 30 MB in the zip); the 3D and timelapse arrays keep a whole z stack in a chunk (`1, 1, Z, Y, X`:
  45 MB for a neuromast FOV, 115 MB for a timepoint of the A549 timelapse), so their first plane costs the stack.
- **Raw and label timepoints, and the planes of two globs, are matched by index only**: the snippet opens one
  array and cannot check its partner.
- **Only the `.zarray` members are in a binding's `urls`.** `.zattrs` and the chunk members are staged through
  `io.fetch` into the dataset cache as they are read, not prefetched by `harness fetch`.
- The group must be the array's parent directory. `plate` and `well` metadata are not walked: the images are
  named by url or glob. `omero` windows, colours and `rdefs` are not read, nor the `normalization` statistics
  iohub keeps beside them.
- Zarr v2 only: no `zarr.json` (OME-Zarr 0.5 / Zarr v3), no shards, no filters, no structured, string or object
  dtypes, no `lz4`/`bz2`/`lzma` compressors outside blosc. Zip members must be stored or deflated.
- `ids` yields signed integers; a label with more than 2^31 − 1 in float32 is refused at the read.

## Example

`examples/s-biad1702-cytoland-virtual-staining.yaml` binds the smallest zip of the deposit,
`VSCyto2D/test/no_pertubation_Phase1e-3-9x3x3_binned.ome.zarr.zip` (53.7 MB, every member stored): a plate with
one well `0/0` and 12 fields of view, each `tczyx` (1, 4, 1, 682, 682) float32, blosc-zstd, one chunk a plane,
`/` separator, channels `Phase_Density`, `Nuclei_Density`, `Membrane_Density`, `Nuclei-Labels`. One glob over
the 12 `.zarray` members is the raw, with `channel: [Phase_Density, Nuclei_Density, Membrane_Density]`: `czyx`
(3, 12, 682, 682) float32. The same glob with `channel: Nuclei-Labels, ids: true` is the label: `zyx`
(12, 682, 682) int32, nucleus instance ids. Voxel size `None` (identity transformations only).

Tested on that binding with `harness smoke` (raw `[3, 12, 682, 682]`, label `[12, 682, 682]`, 2.0 MB fetched, 48 s),
`harness crop --n 4` (two crops of the Nuclei_Density channel of one FOV and two of the Phase_Density channel of
another, 3.0 MB; the outlines of the label lie on the nuclei in both channels) and `harness describe --binding`:
on plane 6, which is FOV 49, phase −0.0518 … 0.0487 and membrane up to 89199.13 are the record's sample values,
and the label has 28 ids, 1 … 28, each one component, as the record says of that FOV (20 to 61 ids on the other
planes measured).

Outside the binding, on other zips of the deposit: the 7 FOVs of `a549_hoechst_cellmask_test` (float64, five
channels) by one glob, raw `[Phase3D, Nucl, Mem]` `[3, 7, 2048, 2048]` and the labels `nuclei_segmentation` and
`4` (`cell_segmentation`) with `ids` as int64 `[7, 2048, 2048]`, pass smoke; FOV `0/0/0` of the neuromast test zip
(1, 3, 60, 400, 550), `channel: [0, GFP_Density3D]`, opens as `czyx` `[2, 60, 400, 550]` and reads; a glob over its
11 FOVs is refused with their shapes; the A549 timelapse without `t` raises "has 48 timepoints … set params.t
(0..47 …)"; a url that names an image group lists the zip's arrays.

Checked against arrays written by zarr-python, zipped (stored and deflated) and served by a local range server:
every `t` and every channel choice (index, name, list in another order, a list of one) against the source data,
globs and url lists as planes (also images without a z axis), `ids` on float32 and float64 and its refusal of an
image channel, `blosc`/`zlib`/`zstd`/`gzip`/uncompressed chunks, both separators, `C` and `F` order, big-endian,
integer and bool arrays, missing chunks with a non-zero `fill_value`, stepped and negative slices, a 3D array with
chunks smaller than the planes, 0.4 axes with and without units, arrays without group metadata, every error
above with its listing, and that open reads no chunk and a read only the chunks under its region.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
