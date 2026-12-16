# tiff-zip-member-krokicki-577

Reads one TIFF (multi-page or single page) with `tifffile`, from a zip member (`<zip url>::<member>`) or a
plain URL. Exactly one URL per array. Supersedes `tiff-zip-member-krokicki-17`: it takes the same params (`axes`,
`channel`, `z_first`/`z_last`, `y_first`/`y_last`, `dtype`) and differs in one thing:

- **It follows the TIFF Orientation tag (274).** The tag says where a page's first stored row and first stored
  column lie in the picture. `tifffile` does not apply it, so `tiff-zip-member-krokicki-17` returns the rows and
  columns as they are stored, whatever the tag says. This snippet returns the picture: row 0 of the array is the
  top row and column 0 the left column.

  | tag | name | stored | what the snippet does |
  |---|---|---|---|
  | none, 1 | TOPLEFT | top row first, left column first | nothing: read as `tiff-zip-member-krokicki-17` reads it |
  | 2 | TOPRIGHT | columns right to left | reverses the columns |
  | 3 | BOTRIGHT | bottom row first, columns right to left | reverses the rows and the columns |
  | 4 | BOTLEFT | bottom row first | reverses the rows |
  | 5 to 8 | LEFTTOP, RIGHTTOP, RIGHTBOT, LEFTBOT | stored rows are the picture's columns | raises at open (see Known limits) |

  `orientation` names the order to use in place of the tag, for a file whose tag is wrong.

Why it exists: the five gold nuclei label stacks of `s-biad1026-go-nuclear-plant-nuclei-3d`
(`<stack>_n_stain_StarDist_goldGT.tif`) carry `Orientation = 4` (BOTLEFT) on every page, and their raws
(`<stack>_n_stain_TO-PRO-3.tif`, written by ImageJ) carry no Orientation tag. Read as stored, each label volume
is its raw's upside down: the shapes agree, so `smoke` passes, and the crops show nucleus outlines on background
and bright nuclei without outlines. The crop judge doubted 9 of the sample crops for that (5 bad, 4 suspect).
ImageJ did not write the label files, though their description starts `ImageJ=1.45l`: they are LZW-compressed,
state `labels=true` and carry tags ImageJ does not write (Orientation, PlanarConfiguration, SampleFormat). Which
program did was not established (the description is the one MorphoGraphX is known for); what the snippet relies
on is the tag and the measurement below.

The flip was measured as well as read from the tag. Whole stacks, binned 4x4 in y and x; the number is the
correlation of `label > 0` with the raw at zero offset:

| stack | shape (z, y, x) | as stored (`-17`) | rows reversed (this snippet) | best other flip or yx exchange, any offset |
|---|---|---|---|---|
| 1135 | 263, 1024, 1024 | 0.161 | 0.572 | 0.308 |
| 1136 | 268, 1120, 1120 | 0.256 | 0.588 | 0.300 |
| 1137 | 262, 1080, 1080 | 0.210 | 0.647 | 0.265 |
| 1139 | 280, 1120, 1120 | 0.168 | 0.675 | 0.293 |
| 1170 | 241, 753, 1672 | 0.052 | 0.695 | 0.234 |

With the rows reversed the correlation peaks at zero offset in y and x in every stack, and on each stack's middle
plane at full resolution no shift of up to 6 pixels in y or x does better than none.

## What it reads

- **Access.** A stored zip member or a plain file on a server that honours Range is opened with `io.open`
  (`access: plane`): the TIFF header, the IFDs tifffile needs and the requested planes are fetched. A deflated
  member (or a server without Range / Content-Length) raises `NeedsFetch`; the snippet then stages the whole
  file with `io.fetch` (`access: file`). `open_array` reads headers only.
- **Orientation.** The Orientation tag of the series' first page, or `params.orientation`. Rows are tifffile's
  `Y` axis of the page and columns its `X` axis, wherever they stand (`YX`, `YXS`, `SYX`), and whatever
  `params.axes` calls them. A read asks for a region of the picture; the snippet turns each selection on a
  reversed axis into the same selection on the stored one (`k` becomes `size - 1 - k`), so a region is decoded
  and returned as before, with no copy of a whole plane made to flip it. Shape, dtype, axes and voxel size do
  not change.
- **Axes.** tifffile's `series[0].axes`, mapped to `czyx`: `Z`/`Q`/`I` → `z`, `C`/`S` → `c`, `Y`, `X`.
  Size-1 axes other than y/x are dropped. The native order is kept (an RGB `YXS` file is `yxc`). Any other
  axis (`T`, …) or two letters mapping to the same axis fails with a message asking for `params.axes`. With
  `channel` the `c` is then removed.
- **dtype.** `params.dtype` when set, else the file's.
- **Voxel size.** OME `PhysicalSize{X,Y,Z}` (with units), or ImageJ `unit` + `X/YResolution` + `spacing`.
  Otherwise `None` (plain TIFF resolution tags describe print size, not voxels). A run of planes or rows does
  not change it.
- **A stack with one IFD for all its planes** (ImageJ's way past 4 GiB: one IFD for plane 0, the other planes
  directly after it, uncompressed, their number only in the ImageJ description). tifffile marks such a series
  as truncated; plane `k` is read as the `plane bytes` at `page 0's data offset + k * plane bytes`, and only
  the stored rows from the first to the last of the region's `y` selection are fetched, also when the rows are
  reversed. At open the snippet checks that the page is plain contiguous samples and that the file is long
  enough for every plane. Every other file is read page by page, `asarray(key=k)`.
- **What `dtype` checks, and when.** As in `tiff-zip-member-krokicki-17`: at `read`, on every page the read
  decodes (whole) or on the rows fetched of a one-IFD stack. A value that is not whole, is negative, NaN or
  infinite, or does not fit raises, naming the smallest of `uint8`, `uint16`, `uint32` that holds the page's
  values.

## Params

All optional. The example binding sets none.

- `orientation`: `topleft`, `topright`, `botright` or `botleft`, used **in place of** the file's tag. Leave it
  out: the tag is then followed, and a file without one is read as stored. Set it only when the crops show that
  the tag is wrong, and say in the binding's `reasons` what showed it:
  - a label that lies on its raw only when mirrored, and neither file has a tag that says so (`botleft` on the
    one stored bottom-up, or `topright` on one stored right to left);
  - a raw and a label that were both written in the same order but only one of them carries a tag (`topleft`
    on the tagged one reads it as stored);
  - a page with a tag of 5 to 8, which this snippet refuses (`topleft` reads it as stored).

  No other tool is needed to see what the file says: any value that is not one of the four raises an error that
  lists the four and names the file's tag (`the file's Orientation tag is 4 (botleft)`, or `the file has no
  Orientation tag, which means topleft`).
- `dtype`: set it when a **label** file stores whole numbers in a dtype the stage cannot take (float32 0/255
  masks or ids). Choose the smallest of `uint8`, `uint16`, `uint32` that holds the record's largest value; a
  choice that does not fit raises at read and names the one that does. Leave it out for raw images.
- `axes`: one `czyx` letter per axis of tifffile's series after the size-1 non-y/x axes are dropped, in
  tifffile's order, including a `c` that `channel` collapses. Use it only when the file's own axes are wrong
  (a plain multi-page TIFF is `IYX`, read as `zyx`; when its pages are channels, `axes: cyx`). A wrong number
  of letters fails at open with the file's axes and shape.
- `channel`: 0-based index on the channel axis (tifffile `C`, or `S` for RGB samples). Fails at open, naming
  the number of channels, when the file has no channel axis or the index is out of range.
- `z_first`, `z_last`: the run of file planes that forms the array. Fail at open, naming the number of planes,
  when the file has no z axis or `0 <= z_first <= z_last < planes` does not hold. **Give a raw and its label
  the same values**: the harness compares their shapes, not their offsets. A crop's `plane.z` in `crop.json`
  counts from the run's start: file plane = `plane.z + z_first`.
- `y_first`, `y_last`: the run of rows that forms the array (a data bar above or below the image is left out),
  **counted on the picture, from its top row**, that is after the orientation is applied. For a file without a
  tag these are the page's stored rows, as in `tiff-zip-member-krokicki-17`. Fail at open when
  `0 <= y_first <= y_last < rows` does not hold.

## Known limits

- **Tags 5 to 8 are refused.** They exchange rows and columns, which changes the array's shape and cannot be
  read by region without decoding whole pages; no file met so far has one. The error names the tag and says
  that `orientation: topleft` reads the page as stored.
- **The tag of the first page stands for every page**, as tifffile takes the first page's shape, dtype and
  compression for every page of a series. A file whose pages carry different Orientation tags is read with the
  first one. (In the five label files of the example, pages 0, 1 and the last carry the same tag, and the
  measurement above is over all pages.)
- **A tag can be wrong.** A writer that sets BOTLEFT and stores top-down, or that stores bottom-up without a
  tag, is read wrongly by default; the crops show it, and `orientation` is the remedy. A raw and a label that
  carry the same tag are reversed alike and stay on each other either way.
- A crop made by `tiff-zip-member-krokicki-17` from a file with a tag of 2, 3 or 4 is not at the same `box` here:
  the box counts rows and columns of the picture.
- `dtype` is checked on what a read decodes, not on the whole file at open; it names unsigned types only; and
  `smoke` warns that an array with `dtype` does not have the record's dtype. All as in
  `tiff-zip-member-krokicki-17`.
- Only `series[0]`; other series and pyramid levels are ignored.
- Files read page by page have each page decoded whole, even for a small region. A generic multi-page TIFF (not
  ImageJ/OME/shaped) makes tifffile read every IFD at open. Only rows can be cut, not columns.
- The offset path trusts the layout tifffile reports for a one-IFD stack: a file whose ImageJ description
  states the wrong channel or slice count is read with the wrong shape, as ImageJ itself would read it.
- `voxel_size_nm` units other than nm/µm/mm are treated as unknown.
- A deflated zip member is staged whole, however large.

## Example

`examples/s-biad1026-go-nuclear-plant-nuclei-3d.yaml`: the five stacks of `Training image dataset_Tiff
Files.zip` (BioStudies S-BIAD1026), each a TO-PRO-3 raw and its gold nuclei GT, ten deflated members staged whole
(`access: file`, 1,201,775,355 B fetched). No params.

| stack | raw (ImageJ 1.52p, uncompressed, no Orientation tag) | label (LZW, `Orientation = 4`, uint16 ids) | ids |
|---|---|---|---|
| 1135 | `zyx [263, 1024, 1024]` uint8 | `zyx [263, 1024, 1024]` | 1172 |
| 1136 | `zyx [268, 1120, 1120]` uint8 | `zyx [268, 1120, 1120]` | 1479 |
| 1137 | `zyx [262, 1080, 1080]` uint16 | `zyx [262, 1080, 1080]` | 1649 |
| 1139 | `zyx [280, 1120, 1120]` uint16 | `zyx [280, 1120, 1120]` | 1589 |
| 1170 | `zyx [241, 753, 1672]` uint16 | `zyx [241, 753, 1672]` | 3546 |

Checked through this snippet and the harness's loader and `io`, every stack read whole:

- each raw equals what `tiff-zip-member-krokicki-17` returns (planes 0, middle and last), and each label equals
  what that snippet returns with its rows reversed, and differs from it as stored; a 256x256 box of the middle
  plane equals the same box of the whole read, for raw and label;
- the mean raw value inside the labels against outside them is 51.0 / 7.9, 58.3 / 8.7, 16828 / 1985,
  14243 / 1391 and 16068 / 2822 (stacks in the table's order); with `-17` it was 21.0 / 9.1, 31.0 / 9.8,
  7157 / 2462, 4893 / 1773 and 4878 / 3916;
- 99.9 %, 100 %, 99.9 %, 100 % and 99.9 % of the nucleus ids have a mean raw value above twice the mean outside
  the labels; with `-17` it was 52.0 %, 72.3 %, 60.4 %, 57.0 % and 27.1 %;
- `harness smoke` passes with no errors, and with three warnings that are the record's and not the reader's
  (`raw 2/3/4: dtype uint16 is not the record's ['uint8']`: the record sampled stack 1135 only);
- `harness crop --n 8` made 8 crops (4 placed on an annotation, 4 random), and in the overlays of
  `harness preview` the outlines enclose the bright nuclei; the two crops that hold only background (both
  random) have no outline.

Not from real data, on files written for the purpose and served by the harness's range server (69 cases): pages
with no tag and with tags 1 to 4, as a plain file, a stored member, a deflated member and LZW-compressed, each
against numpy's flip over ten regions (integers, negative indices, steps, reversed and empty slices) and up to
200 random ones per tag; tags 5 to 8 and 9 raising, and read as stored with `orientation: topleft`; `orientation`
in place of every tag; a value that is not an orientation naming the four and the tag; `y_first`/`y_last` and
`z_first`/`z_last` on mirrored pages; RGB (`YXS`), planar RGB (`SYX`), ImageJ `ZCYX` and `axes: cyx` files with
`channel`; `dtype` on a mirrored float mask; a one-IFD stack mirrored by offset, fetching only the rows asked
for; and, for files with no tag or TOPLEFT, the same arrays as `tiff-zip-member-krokicki-17` on seven file and
param combinations.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
