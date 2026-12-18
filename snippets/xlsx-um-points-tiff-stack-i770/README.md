# xlsx-um-points-tiff-stack-i770

Reads a **grey TIFF z-stack** and the **points an Excel workbook (.xlsx) lists for it in micrometres**:

- **one url, the TIFF**: the stack itself, `zyx` (a page per z plane) with the file's values and dtype;
- **two urls, the workbook and the TIFF**: the workbook's points as a label on the stack's grid, `zyx` with the
  stack's shape. A point's voxel holds the number of its row in the sheet; every other voxel is 0. It is a points
  table drawn on a grid, not a mask.

Written for IDR idr0075 (Cabirol et al., honey bee mushroom body, two-photon): `Raw Images/MicroglomeruliBee<n>.tif`
and `Processed Data/MGcoordinatesBee<n>.xlsx`, the centres of the microglomeruli (synaptic boutons) counted in
each stack. No other catalog snippet reads a workbook.

## URLs

Each is a plain URL or a zip member `<zip url>::<member>`. No globs.

- **Stack:** exactly one url. **Label:** exactly two, in either order. The files are told apart by their first
  bytes (the TIFF magic; `PK\x03\x04` for the workbook, which is a zip), never by name. Anything else is refused
  with its first bytes.
- A file that cannot be read by range (a deflated zip member, a server without Range) is staged whole with
  `io.fetch`.
- One workbook is one label. Two workbooks of one stack are two arrays.

## The stack (one url, no params)

- One series of single-sample pages, one page per z plane, read with `tifffile`: axes `ZYX`, `IYX`, `QYX` or a
  single `YX` page (a stack of one plane). Always `zyx`. Channels, RGB samples, time points, several series and
  an ImageJ stack with one IFD for all planes are refused at open with the file's axes and shape.
- **Pages stored raw in one run** (uncompressed, not tiled, strips one after another: the tested files) are read
  by range: only the rows a region covers, `access: chunk`. Any other page is decoded whole when a region of it
  is asked for, `access: plane`.
- `dtype` is the file's, in the machine's byte order; values are not changed.
- **Voxel size:** the file's ImageJ calibration when its unit is a length (`micron`, `um`, `µm`, `nm`, `mm`): y
  and x from `YResolution`/`XResolution`, z from `spacing`. Otherwise `None`; the tested files have none (no
  ImageJ metadata, no resolution tags). OME metadata is not consulted.
- **What open costs on the tested files.** Each page of `MicroglomeruliBee<n>.tif` is followed by its own IFD, so
  the 101 IFDs are spread over the file, one every 524,402 bytes. Reading the header walks them, and `io` reads in
  1 MiB blocks: opening a stack reads all of its 53 MB. The label's open reads the same header; within one job
  `io` has the blocks already.

## The table (two urls)

- **The workbook** is a zip of XML parts. It is opened with `zipfile` and parsed with `expat`, the sheet as a
  stream; no spreadsheet library. The package's `_rels/.rels` names the workbook part, whose `<sheets>` and
  relationships name the worksheets. Transitional and strict OOXML namespaces are both read. A part that declares
  a DOCTYPE is refused. At most 64 MiB of workbook.
- **The sheet** has no header row. Every filled row is one point: exactly three numbers, in columns **A, B, C =
  x, y, z in micrometres**, x along the stack's width, y down its height, z through its pages. A row without a
  filled cell is passed over. Any other filled row (text, a boolean, a date, an error, a missing cell, a filled
  cell in another column) raises at open with the row's cells, their values and types: a sheet with a header or
  with other columns is not this layout. A number written by a formula is read from its stored value.
- **Placement.** A point is in voxel `(plane, row, column) = (floor(z / dz + 0.5), floor(y / dy + 0.5),
  floor(x / dx + 0.5))`, counted from 0: a whole multiple of the voxel size is a voxel's centre, and voxel `i`
  holds `(i - 0.5)` to `(i + 0.5)` voxel sizes. The workbook does not state this; see the evidence below. On a
  one-page TIFF every point is on plane 0.
- **Ids.** The row's number in the sheet, as Excel shows it (the `r` of its `<row>`; a row without one counts on
  from the last). In the tested sheets, which start on row 1 and have no gaps, that is the 1-based position of
  the point. `uint16`; `uint32` when the last row is past 65,535.
- **Every row is checked at open.** A point outside the grid raises, with the count, the first rows, and what
  the table and the stack offer (below). A workbook of another stack, or a wrong voxel size, fails there as long
  as some point leaves the grid.
- **Rows in one voxel.** The earlier row keeps the voxel. The array has `n_points` (rows) and `n_hidden` (rows
  whose voxel an earlier row holds) after open.
- **`access: file`.** The sheet is parsed at open (a few hundred kB) and kept as voxels; `read` paints only the
  box it is asked for and costs no bytes.
- **Voxel size reported:** the TIFF's own calibration, or `None`. `params.voxel_size_nm` places the points but is
  not reported as the file's.

## Params (all for the label; refused with the stack alone)

- `voxel_size_nm` (`{x: , y: , z: }`, nanometres): the size of the stack's voxels. **Needed wherever the TIFF has
  no ImageJ calibration**, as in the tested files; set on a calibrated TIFF it is used in place of the file's.
  How it is chosen: copy the record's `imaging.voxel_size_nm`. Without it (or with anything but three positive
  numbers) open raises an error that says the TIFF states none and lists what the files offer:

  ```
  params.voxel_size_nm is needed: the table is in micrometres and the TIFF states no voxel size (it has no ImageJ
  calibration). Give {x: , y: , z: } in nanometres, the record's imaging.voxel_size_nm. The table (...,
  sheet 'Sheet1', 4280 rows) spans x 62.0937 to 131.128 um over 512 voxels (inside from 256.36 nm a voxel);
  y 73.0221 to 165.33 um over 512 voxels (inside from 323.226 nm a voxel); z 5.00107 to 45 um over 101 voxels
  (inside from 447.761 nm a voxel); the stack is ...
  ```

  A size that leaves rows outside the grid raises with the count and the first rows, and the same list. The spans
  bound the size from below only: a size that is too large still puts every point inside, nearer the origin, so
  the record (or the paper) decides it, and the pixels confirm it (below).
- `radius_um` (number, micrometres, default 0): `0` marks exactly the voxel that holds a point. With `r > 0`
  every voxel whose centre is within `r` micrometres of the centre of the point's voxel is marked too: a ball in
  space, so with these voxels (0.3438 x 0.3438 x 0.5 um) fewer voxels deep than wide. A voxel in reach of several
  points takes the nearest, the lower row of two equally near. Cut at the stack's faces; at most 64 voxels of the
  finest axis. The table gives positions and no sizes, so a ball is the binding's choice of mark, not the
  bouton's extent. Chosen without looking at the file: leave it out unless the consumer needs marks larger than
  a voxel, and say why in `reasons`.
- `sheet` (str): the name of the worksheet with the points. Not needed for a workbook with one worksheet (the
  tested ones: `Sheet1`). On a workbook with several, or with a name it does not have, open raises with **the
  worksheets' names** (`params.sheet is not set and the workbook has 2 worksheet(s), named ['Notes', 'MG
  centres']`), which is the list to choose from.

Nothing here needs `harness describe`.

## Known limits

- *The unit is micrometres and the layout is fixed*: three columns x, y, z, no header. A table in pixels, in
  another column order, with a header row or with further columns needs another snippet; the last two are
  refused at open, the first two cannot be told from the file.
- *Voxel centres at whole multiples of the voxel size.* A table written with voxel `i` spanning `i` to `i + 1`
  voxel sizes would be marked half a voxel off.
- *A point is one voxel.* A bouton is a few voxels across; the label marks its centre only (or a ball of the
  binding's choosing).
- The origin of the micrometre frame is taken as the stack's first voxel; a table with an offset is not handled.
- Shared strings, styles, dates, merged cells, hidden rows and several tables on one sheet are not interpreted;
  chart sheets are not listed among the worksheets. `.xls` (not a zip) and password-protected workbooks are
  refused as not a zip.
- The stack form reads one series of grey pages; no channels, RGB, OME voxel sizes or one-IFD ImageJ stacks
  (`tiff-zip-member-4` reads those). A compressed page is decoded whole for any region of it.
- Not exercised on real files, on synthetic ones only: a calibrated (ImageJ) TIFF, compressed, tiled, big-endian
  and one-page TIFFs, zip members, `sheet` on a workbook with several worksheets, `radius_um` beyond one stack,
  rows past 65,535, sheets with gaps or without cell references.

## Example

`examples/idr0075-honeybee-mushroom-body-boutons.yaml`: the ten stacks `MicroglomeruliBee1..10.tif` (plain TIFF,
`IYX` (101, 512, 512) uint16, uncompressed, a 524,288-byte strip per page, no calibration) as raws and the ten
workbooks `MGcoordinatesBee1..10.xlsx` (9 parts, one worksheet `Sheet1`, no shared strings, cells A..C of rows
1..N all plain numbers) as labels, each with `voxel_size_nm: {x: 343.8, y: 343.8, z: 500}` from the record.

Checked on these files (all ten workbooks, the stacks of bee 1 and bee 10; sha1 as in the deposit's `SHASUMS`),
through the harness loader and `io`:

- the stack form equals `tifffile.imread` voxel for voxel, whole and on regions (ints, slices, steps, reversed);
- each label equals an independent parse of its sheet (`ElementTree`; the voxel of row `n` holds `n`), whole and
  on random 256 x 256 boxes and a box several planes deep with a z step; a ball of 1 um equals a brute-force
  painter on a block of bee 1;
- 44,625 rows in all (4,280, 4,708, 5,565, 3,695, 4,936, 4,813, 4,255, 3,993, 4,914, 3,466), every one inside
  its grid: x and y over 29 to 481 of 512 voxels, z over planes 10 to 90 of 101 (bee 4: 20 to 80). 31 rows fall
  in the voxel of an earlier row of their sheet (0 to 5 a sheet) and mark nothing new, so 44,594 voxels are
  marked;
- the frame, which the workbook does not state. (1) The record's check: row 1 of bee 1 (76.54, 125.38, 5.03 um)
  is voxel (plane 10, row 365, column 223), the first Point ROI IDR shows on that image (TheZ 10, X 223, Y 365);
  floor would give 364 and 222. (2) On the pixels, the mean of the raw at the marked voxels:

  | placement | bee 1 | bee 10 |
  |---|---|---|
  | as read (nearest voxel) | 5504 | 4049 |
  | floor in x and y | 5364 | 3939 |
  | moved 1 voxel in x or y | 5222 to 5265 | 3852 to 3923 |
  | moved 3 voxels in x or y | 4259 to 4314 | 3321 to 3368 |
  | moved 1 plane / 2 planes in z | 5459 to 5471 / 5386 | 4031 to 4039 / 3981 to 4009 |
  | x and y exchanged | 3243 | 2728 |
  | z reversed | 3974 | 3242 |
  | x mirrored / y mirrored | 3305 / 5079 | 3113 / 1913 |
  | all voxels of the stack | 2556 | 1765 |

  The points sit on bright synapsin signal, the raw falls off evenly on both sides of the marked voxel along
  every axis (which floor would skew), and every other frame tried is darker;
- `harness smoke` on the example binding: see the pull request.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
