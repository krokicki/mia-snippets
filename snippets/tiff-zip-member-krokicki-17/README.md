# tiff-zip-member-krokicki-17

Reads one TIFF (multi-page or single page) with `tifffile`, from a zip member (`<zip url>::<member>`) or a
plain URL. Exactly one URL per array. Supersedes `tiff-zip-member-4`: it takes the same params (`axes`,
`channel`, `z_first`/`z_last`, `y_first`/`y_last`), and without `dtype` it presents the same array (axes, shape,
dtype, voxel size, access, values) and raises where that snippet raises. It adds one thing a binding may ask
for:

- **`dtype: uint8 | uint16 | uint32`**, for a file that holds whole, non-negative numbers in another dtype: a
  0/255 mask or label ids saved as float32. The array has the dtype named and keeps the file's own axes. Every
  page a read decodes is converted and compared with what the file holds; a value that is not whole, is
  negative, is NaN or infinite, or does not fit raises. Nothing is rounded, clipped, scaled or renumbered, so
  no value is changed: 255.0 is returned as 255.

Why it exists: `harness stage` refuses a label array that is not an integer type (`ValueError: label dtype
float32 is not an integer type`), and `smoke` and `crop` do not look at label dtype. The three masks of each ROI
of `zenodo-15547911-mibi-swog-s1616-melanoma` (`tumor_mask.tif`, `endothelial_mask.tif`, `tissue_outline.tif`)
are single-page float32 TIFFs holding only 0.0 and 255.0, deflated members of one zip. `tiff-zip-member-4`
returns them as float32; `tiff-zip-member-class` and `image-tiles-glob-krokicki-9` refuse a float file; and
`tiff-tiles-canvas-glob`, which has this `dtype`, presents one file as `zyx [1, 2048, 2048]`, which does not
pair with the `cyx` raw.

`dtype` is a declared change of the type the same numbers are held in, not a rescaling: the snippet still
returns what the file stores (SPEC §2, pure readers). It is opt-in and meant for labels. An intensity image
whose floats happen to be whole (ion counts) is not a reason to set it; the binding's `reasons` must say why
the file is a mask or an id map.

## What it reads

- **Access.** A stored zip member or a plain file on a server that honours Range is opened with `io.open`
  (`access: plane`): the TIFF header, the IFDs tifffile needs and the requested planes are fetched. A deflated
  member (or a server without Range / Content-Length) raises `NeedsFetch`; the snippet then stages the whole
  file with `io.fetch` (`access: file`). `open_array` reads headers only, with or without `dtype`.
- **Axes.** tifffile's `series[0].axes`, mapped to `czyx`: `Z`/`Q`/`I` → `z`, `C`/`S` → `c`, `Y`, `X`.
  Size-1 axes other than y/x are dropped. The native order is kept (an RGB `YXS` file is `yxc`). Any other
  axis (`T`, …) or two letters mapping to the same axis fails with a message asking for `params.axes`. With
  `channel` the `c` is then removed. `dtype` changes no axis: a single-page mask stays `yx`.
- **dtype.** `params.dtype` when set, else the file's.
- **Voxel size.** OME `PhysicalSize{X,Y,Z}` (with units), or ImageJ `unit` + `X/YResolution` + `spacing`.
  Otherwise `None` (plain TIFF resolution tags describe print size, not voxels). A run of planes or rows does
  not change it.
- **A stack with one IFD for all its planes** (ImageJ's way past 4 GiB: one IFD for plane 0, the other planes
  directly after it, uncompressed, their number only in the ImageJ description). tifffile marks such a series
  as truncated; plane `k` is read as the `plane bytes` at `page 0's data offset + k * plane bytes`, and only
  the rows from the first to the last of the region's `y` selection are fetched. At open the snippet checks
  that the page is plain contiguous samples and that the file is long enough for every plane. Every other file
  is read page by page, `asarray(key=k)`.
- **What `dtype` checks, and when.** At `read`, not at `open` (open reads no pixels). A file read page by page
  has every page the read touches checked whole, also when the region asked for is a small box of it, so a
  crop cannot come from a page that has a fractional value elsewhere. A one-IFD stack has the rows it fetched
  checked. The error names the file and the plane, says which kind of value stands in the way (how many are not
  whole and the first of them, how many are NaN or infinite, or the range of the whole numbers) and, when the
  numbers are whole and non-negative but too large, the smallest of the three dtypes that holds them. An integer
  file may be converted too (uint16 ids no larger than 255 as `uint8`, int32 ids as `uint16`), under the same
  check. A file whose dtype is not boolean, integer or float (complex) fails at open.

## Params

All optional.

- `dtype`: set it when a **label** file stores whole numbers in a dtype the stage cannot take: the record gives
  a float dtype for an array whose `encoding` is binary, class ids or instance ids and whose `value_range` is
  whole numbers, or a stage round failed with `label dtype float32 is not an integer type`. Choose the smallest
  of `uint8`, `uint16`, `uint32` that holds the record's largest value (255 → `uint8`). No other tool is needed
  to choose it: if the choice is too small, or the file is not whole numbers after all, the read fails and its
  message says which dtype holds the page's values or that none does. `smoke` reads one patch of each label, so
  it shows that for the first page; `harness describe --binding` opens the arrays through the snippet and
  reports each label's dtype and ids. Leave it out for raw images.
- `axes`: one `czyx` letter per axis of tifffile's series after the size-1 non-y/x axes are dropped, in
  tifffile's order, including a `c` that `channel` collapses. Use it only when the file's own axes are wrong
  (a plain multi-page TIFF is `IYX`, read as `zyx`; when its pages are channels, `axes: cyx`), and give the
  reason in the binding's `reasons`. A wrong number of letters fails at open with the file's axes and shape.
- `channel`: 0-based index on the channel axis (tifffile `C`, or `S` for RGB samples). Fails at open, naming
  the number of channels, when the file has no channel axis or the index is out of range.
- `z_first`, `z_last`: the run of file planes that forms the array. Fail at open, naming the number of planes,
  when the file has no z axis or `0 <= z_first <= z_last < planes` does not hold. **Give a raw and its label
  the same values**: the harness compares their shapes, not their offsets. A crop's `plane.z` in `crop.json`
  counts from the run's start: file plane = `plane.z + z_first`.
- `y_first`, `y_last`: the run of page rows that forms the array (a data bar above or below the image is left
  out). Fail at open when `0 <= y_first <= y_last < rows` does not hold. A crop's `box.y` counts from the
  run's start: page row = `box.y + y_first`.

## Known limits

- `dtype` is checked on what a read decodes, not on the whole file at open: a value that does not fit on a page
  no read touches is never seen, and one on a later page raises at the read of that page, after `smoke` (plane
  0 of each label) has passed.
- `dtype` names unsigned types only. Negative ids, or ids above 4,294,967,295, have no dtype here; the message
  says so and the file is read without the param.
- `smoke` warns that an array with `dtype` does not have the record's dtype (`label 1: dtype uint8 is not the
  record's [...]`). That is the declared conversion; the record states the stored dtype.
- Only `series[0]`; other series and pyramid levels are ignored.
- Files read page by page have each page decoded whole, even for a small region, and with `dtype` compared
  whole on every read (about 2 ms for a 2048x2048 float32 page). A generic multi-page TIFF (not
  ImageJ/OME/shaped) makes tifffile read every IFD at open. Only rows can be cut, not columns.
- The offset path trusts the layout tifffile reports for a one-IFD stack: a file whose ImageJ description
  states the wrong channel or slice count is read with the wrong shape, as ImageJ itself would read it. A
  one-IFD stack that is cut short opens as a 2D image of page 0 alone, and a single compressed page whose
  description states several images fails with an `IndexError` past plane 0, both as in `tiff-zip-member-4`.
- `voxel_size_nm` units other than nm/µm/mm are treated as unknown.
- No one-hot collapse of channels to class ids (`tiff-zip-member-channel` does that), and no choice of one
  class of a class-id map (`tiff-zip-member-class`).
- A deflated zip member is staged whole, however large.

## Example

`examples/zenodo-15547911-mibi-swog-s1616-melanoma.yaml`: one ROI (`PT0542_ONTX2_MIBI_ROI2`) of the MIBI
deposit, five deflated members of `MIBI_dataset.zip`, each staged whole (`access: file`).

| member | TIFF | stored | params | array |
|---|---|---|---|---|
| `expression.tiff` | 33 pages, `IYX`, deflate, 13,037,878 B | float32 | `axes: cyx` | `cyx [33, 2048, 2048]` float32 |
| `segments.tif` | 1 page, `YX`, uncompressed, 8,388,864 B | uint16, ids 0-4595 | none | `yx [2048, 2048]` uint16 |
| `tumor_mask.tif` | 1 page, `YX`, uncompressed, 16,789,790 B | float32, 0.0 / 255.0 | `dtype: uint8` | `yx [2048, 2048]` uint8 |
| `endothelial_mask.tif` | as above | float32, 0.0 / 255.0 | `dtype: uint8` | `yx [2048, 2048]` uint8 |
| `tissue_outline.tif` | as above | float32, 0.0 / 255.0 | `dtype: uint8` | `yx [2048, 2048]` uint8 |

Checked through this snippet and the harness's loader and `io`, in this order: `segments.tif` without `dtype`
(uint16, 4,596 distinct values 0-4595, equal to what `tiff-zip-member-4` returns), then `tumor_mask.tif`,
`endothelial_mask.tif` and `tissue_outline.tif` with `dtype: uint8`. Each mask, read whole, is uint8 `yx
[2048, 2048]` with the values 0 and 255 only and equals, pixel for pixel, the float32 array the same snippet
returns without `dtype` (and `tiff-zip-member-4` returns); a 256x256 box equals the same box of the whole read.
The fraction of non-zero pixels over the whole plane is 0.7102 (tumor), 0.0227 (endothelial) and 0.8692 (tissue
outline). `dtype: uint8` on `segments.tif` raises `plane 0: its uint16 values are whole numbers from 0 to 4595,
which params.dtype uint8 (0 to 255) does not hold; of uint8, uint16, uint32, uint16 is the smallest that holds
them`.

`harness smoke` passes with no errors and the three dtype warnings named under Known limits (13,648,101 B
fetched). `harness describe --binding` shows every label with an integer dtype and `yx [2048, 2048]` against the
raw's `cyx [33, 2048, 2048]`: uint16 for `segments.tif` and uint8 with the single non-zero id 255 for the three
masks (fraction non-zero on its central 1024x1024 pixels 0.975, 0.023 and 0.998).

Not from real data, on files written for the purpose and served by the harness's range server: a mask as a
stored and as a deflated member; values that must raise (0.5, NaN, ±inf, -1, 256 for `uint8`, 65536 for
`uint16`, 2^32 and 1e30 for `uint32`) and the largest that must pass (255, 65535, 4294967295); integer files;
`dtype` together with `axes`, `channel`, `z_first`/`z_last` and `y_first`/`y_last`; a one-IFD float32 stack;
and, without `dtype`, the same arrays and errors as `tiff-zip-member-4` on ten file and param combinations.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
