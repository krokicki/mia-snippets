# tiff-zip-member-dtype-i351

Reads one TIFF (single page or multi-page) with `tifffile`, from a zip member (`<zip url>::<member>`) or a
plain URL. Exactly one URL per array, no glob. What it adds to the `tiff-zip-member` family:

- **`dtype` returns whole numbers stored in another type as unsigned integers, and adds no axis.** A file of
  float32 0.0 and 255.0 read with `dtype: uint8` is a `uint8` array of 0 and 255 with the file's own axes: a
  single-page file is `yx`. Each value is checked to be the same number after the conversion; one that is not
  raises. Nothing is rounded, clipped, wrapped or scaled.

Without `dtype` the array is the file's, as stored, the values `tiff-zip-member-4` returns for it, so the same
snippet reads an integer label next to a float one.

Why it exists: tools write masks and label ids as floating point. A label array has to be of an integer type
(the training-buffer stage refuses another: `ValueError: label dtype float32 is not an integer type`), and
`tiff-zip-member-4` returns float32 as stored. The one snippet with a converting `dtype`,
`tiff-tiles-canvas-glob`, stacks files as z planes, so a single mask comes back `zyx [1, Y, X]` and does not
pair with a `cyx` raw (`label 1 zyx [1, 2048, 2048] does not match raw 0 cyx [33, 2048, 2048] outside c`).
That is `zenodo-15547911-mibi-swog-s1616-melanoma`: each ROI has three single-page float32 masks of 0.0 and
255.0 beside a 33-channel `cyx` image.

- **The check.** A read converts what it decodes and compares it with the stored values, number by number. It
  raises a `ValueError` when any value is not whole, is negative, is NaN or infinite, or is larger than the
  type holds. The message gives the range of the values and the type to use instead:

  `<url>: page 0 has float32 values from 0.0 to 4595.0, which params.dtype uint8 would change; the smallest of
  uint8, uint16, uint32 that holds them is uint16`

  or, for values that no unsigned type holds (fractions, negative numbers, NaN), `none of uint8, uint16, uint32
  holds them; leave params.dtype out to get them as stored`, after the count of the values that are not whole
  or not finite.
- **What a read checks.** Every value it decodes: the strips that hold the rows asked for, or the whole page
  where the page is decoded whole (see Strips). A value a read returns has always been checked. A bad value in
  a part of the file that no read decodes is not seen, and `open_array` reads no pixels, so it checks nothing.
- **Any stored type.** `dtype` applies to float, signed and unsigned integer and 1-bit (bool) pages by the same
  rule: an int32 file of ids up to 300 is `uint16`, a bool page is `uint8` 0/1. A file already in the named
  type is returned as it is. Complex samples fail at open.
- **Strips.** Of a page stored in strips, only the strips that hold the rows a read asks for are fetched and
  decoded (with tifffile's own segment decoder: uncompressed, LZW, deflate, PackBits, predictors, either byte
  order); columns are cut after decoding. A tiled page, a page with separate sample planes, a JPEG page and a
  page with a missing strip are decoded whole by `tifffile` and then cut. The values are the same either way.
- **Access.** A stored zip member or a plain file on a server that honours Range is opened with `io.open`
  (`access: plane`): the header, the IFDs and the strips asked for. A deflated member (or a server without
  Range / Content-Length) raises `NeedsFetch`; the snippet then stages the whole file with `io.fetch`
  (`access: file`).
- **Axes.** tifffile's `series[0].axes` mapped to `czyx`: `Z`/`Q`/`I` → `z`, `C`/`S` → `c`, `Y`, `X`; size-1
  axes other than y/x are dropped and the file's order is kept. A single page is `yx` (`yxc` with samples), a
  multi-page file `zyx`, each page read and checked by the rule above. Any other axis fails at open with the
  file's axes, shape and dtype in the message; there is no `axes` override.
- **Voxel size.** OME `PhysicalSize{X,Y,Z}` (with units), or ImageJ `unit` + `X/YResolution` + `spacing`.
  Otherwise `None` (plain TIFF resolution tags describe print size, not voxels).

## Params

- `dtype` (optional; `uint8`, `uint16` or `uint32`): the unsigned integer type of the array, for a file that
  holds whole, non-negative numbers in another type. Leave it out for a file that is to be read as stored (a
  raw image, an integer label).

  How to choose, with no other tool: take the smallest of the three that holds the largest value the record
  states for the file (`value_range`; 255 → `uint8`, 4595 → `uint16`). If the record is wrong or silent, bind
  `uint8` and run `harness smoke`: a read whose values do not fit fails with their range and the type that
  holds them, as quoted above. `harness describe --binding` then shows the ids and `fraction_nonzero` of the
  converted array. Give the reason in the binding's `reasons` (what the file stores, and why a label of that
  type is needed).

  A value that is not one of the three fails at open and says what the file has:
  `params.dtype 'int8' is not one of uint8, uint16, uint32; the file has tifffile axes 'YX' (2048, 2048),
  float32. Leave params.dtype out to get the values as stored`.

## Known limits

- `dtype` only relabels the type of numbers that are already unsigned whole numbers. It does not threshold,
  scale (0.0-1.0 to 0-255), round or map values: a mask of 0.0 and 1.0 is `uint8` 0 and 1, a mask of 0.0 and
  0.5 raises.
- The check covers what a read decodes, not the whole file: a file with a few fractional values reads until a
  read decodes them, and then raises. `harness smoke` reads one patch; it does not prove the whole file fits.
- Signed and 64-bit targets are not offered: negative ids, or ids past 4,294,967,295, are read as stored
  (no `dtype`).
- No `axes`, `channel`, plane or row-run params, and no one-IFD ImageJ stack over 4 GB (fails at open with a
  pointer): for those `tiff-zip-member-4`, which has no `dtype`.
- Only `series[0]`; other series and pyramid levels are ignored. A generic multi-page TIFF makes tifffile read
  every IFD at open.
- A strip is the smallest unit decoded: a page saved as one strip is decoded whole.
- A deflated zip member is staged whole, however large.
- `voxel_size_nm` units other than nm/µm/mm are treated as unknown.

## Example

`examples/zenodo-15547911-mibi-swog-s1616-melanoma.yaml`: one ROI (`PT0542_ONTX2_MIBI_ROI2`) of
`MIBI_dataset.zip` on Zenodo, whose members are deflated (`access: file`; 13.6 MB fetched for the five files).

| array | file | snippet, params | stored | array |
|---|---|---|---|---|
| raw | `expression.tiff` | `tiff-zip-member-4`, `axes: cyx` | 33 pages float32 | `cyx [33, 2048, 2048]` float32 |
| label 0 | `segments.tif` | this, none | uint16, 1 strip | `yx [2048, 2048]` uint16, ids 0-4595 |
| label 1 | `tumor_mask.tif` | this, `dtype: uint8` | float32, 2048 strips of 1 row | `yx [2048, 2048]` uint8, 0 and 255 |
| label 2 | `endothelial_mask.tif` | this, `dtype: uint8` | float32, 2048 strips of 1 row | `yx [2048, 2048]` uint8, 0 and 255 |
| label 3 | `tissue_outline.tif` | this, `dtype: uint8` | float32, 2048 strips of 1 row | `yx [2048, 2048]` uint8, 0 and 255 |

The raw stays with `tiff-zip-member-4`: tifffile reports `IYX` for its 33 pages and it needs `axes: cyx`,
which this snippet does not have.

Checked on these files through this snippet, read whole, `segments.tif` first and the masks after it: every
array equals what `tiff-zip-member-4` returns for the same file, number by number (the masks compared as
uint8 against float32). `segments.tif` has 4,596 distinct values, 0-4595. Each mask holds exactly the two
values 0 and 255; nonzero over the whole image 0.710, 0.023 and 0.869 (tumor, endothelial, tissue outline),
and over the central 1024x1024 that `harness describe --binding` measures 0.975, 0.023 and 0.998. A patch read
on its own equals the same box of the whole read. `segments.tif` with `dtype: uint8` raises `uint16 values from
0 to 4595 ... the smallest of uint8, uint16, uint32 that holds them is uint16`. `harness smoke` passes, with the
expected warning that uint8 is not the record's float32; `harness crop --n 4` writes four crops with all four
labels, and their overlays lie on the cells of the raw.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
