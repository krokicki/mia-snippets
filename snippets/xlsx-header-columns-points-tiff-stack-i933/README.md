# xlsx-header-columns-points-tiff-stack-i933

Reads a **grey TIFF z-stack** and the **points an Excel workbook (.xlsx) with a header row lists for it**:

- **one url, the TIFF**: the stack itself, `zyx` (a page per z plane) with the file's values and dtype, or
  `czyx` when its pages are RGB (the samples of a pixel as c);
- **two urls, the workbook and the TIFF**: the workbook's points as a label on the stack's grid, `zyx` with the
  stack's shape. A point's voxel holds its id; every other voxel is 0. It is a points table drawn on a grid, not
  a mask.

Written for Zenodo 20391579 (Kraemer et al., SLICE-2, *Tribolium castaneum* nuclei). Each
`Kraemer2026A-DS####-Segmentation.zip` holds `...DS####TP####DR(D1)CH0001PL(YD).TIF` (grey uint16) or
`...CH(TM)PL(YD).TIF` (time-merged, RGB uint8), the 3D image that was segmented, and `...DS####TP####-NucleiCoordinates.xlsx`, one row per nucleus under the header `Nucleus`,
`X`, `Y`, `Z`. Three zips (DS0003, DS0006, DS0016) also hold a `...DS####TP####DR(D1)CH0001PL(ZS)-Helper.TIF`
(grey uint8): the same embryo at the table's time point on the same grid, not masked (see *The deposit's
images* below). `xlsx-um-points-tiff-stack-i770`, the other workbook reader, takes a sheet without a header whose
columns A, B, C are x, y, z in micrometres, and refuses this one at row 1.

## URLs

Each is a plain URL or a zip member `<zip url>::<member>`. No globs.

- **Stack:** exactly one url. **Label:** exactly two, in either order. The files are told apart by their first
  bytes (the TIFF magic; `PK\x03\x04` for the workbook, which is a zip), never by name. Anything else is refused
  with its first bytes.
- A file that cannot be read by range (a deflated zip member, as every member of the tested zips is; a server
  without Range) is staged whole with `io.fetch`.
- One workbook is one label on one stack. The binding pairs them: in this deposit a table belongs to the TIFFs
  with the same `Kraemer2026A-DS####TP####` stem (a zip can hold several tables). Those are the `...PL(YD).TIF`
  it was segmented on and, in three zips, a `...PL(ZS)-Helper.TIF` on the same grid; a label on either takes
  the table and that TIFF.

## The stack (one url, no params)

- One series of pages, one page per z plane, read with `tifffile`: axes `ZYX`, `IYX`, `QYX` or a single `YX`
  page (a stack of one plane), as `zyx`. Pages with several samples a pixel (the same axes with `S`: RGB, as the
  deposit's time-merged images) are `czyx`, c being the samples in the file's order; the file does not say what
  each holds beyond its photometric tag. Channels or time points as pages, several series and an ImageJ stack
  with one IFD for all planes are refused at open with the file's axes and shape.
- **A region costs its strips.** A page stored in strips (compressed or not; the tested pages are 38
  Adobe-deflate strips of 16 rows) is read strip by strip: only those that hold the rows asked for are read and
  decoded. A page of one strip (the deposit's RGB pages), of tiles, or with its samples stored as separate
  planes is decoded whole.
- `access`: `file` when the TIFF had to be staged whole (the tested members), otherwise `chunk` for pages of
  several strips and `plane` for pages of one strip or of tiles.
- `dtype` is the file's, in the machine's byte order; values are not changed.
- **Voxel size:** the file's ImageJ calibration when its unit is a length (`micron`, `um`, `µm`, `nm`, `mm`): y
  and x from `YResolution`/`XResolution`, z from `spacing`. Otherwise `None`; the tested files have none (written
  by the Wolfram Language; resolution 72 per inch is a print size). OME metadata is not consulted.
- Open walks the file's IFDs (one per page, spread through the file), so opening a stack by range reads most of
  it; the tested members are staged whole anyway.

## The table (two urls)

- **The workbook** is a zip of XML parts. It is opened with `zipfile` and parsed with `expat`, the sheet as a
  stream; no spreadsheet library. The package's `_rels/.rels` names the workbook part, whose `<sheets>` and
  relationships name the worksheets and the shared strings. Transitional and strict OOXML namespaces are both
  read. A part that declares a DOCTYPE is refused. At most 64 MiB of workbook.
- **The header** is the first filled row of the sheet. Every filled cell of it must be text (a shared string, an
  inline string or a formula's string) and no two the same; each names its column. A first row that is not that
  (numbers: a sheet without a header) raises with its cells.
- **Every later filled row is one point.** It must hold a number in each of the columns the binding chose;
  otherwise open raises with the count and the first such rows. Cells of other columns, and of columns the
  header does not name, are not looked at. A row without a filled cell is passed over. A number written by a
  formula is read from its stored value.
- **Placement.** The binding says which column runs along which axis of the stack and in what unit. A point is
  in voxel `floor(value / voxel size + 0.5)` along each axis, counted from 0 (`voxel size` is 1 for
  `unit: voxel`): a whole number of voxels is a voxel's centre. The workbook does not state this; see the
  evidence below. On a one-page TIFF every point is on plane 0.
- **Ids.** With `id_column`, the whole number its cell gives (a number cell, or the digits a text ends with:
  `Nucleus_0012` is 12). Without, the row's number in the sheet as Excel shows it (the `r` of its `<row>`; 2 for
  the first row under a header in row 1). `uint16`; `uint32` when an id is past 65,535.
- **Every row is checked at open.** A point outside the grid raises, with the count, the first rows, and what
  the files offer (below). A workbook of another stack, a column on the wrong axis or a wrong unit fails there
  as long as some point leaves the grid.
- **Points in one voxel.** The lower id keeps the voxel. The array has `n_points` (rows) and `n_hidden` (points
  whose voxel a lower id holds) after open. None in the tested table.
- **`access: file`.** The sheet is parsed at open (some hundred kB) and kept as voxels; `read` paints only the
  box it is asked for and costs no bytes.
- **Voxel size reported:** the TIFF's own calibration, or `None`. `params.voxel_size_nm` places the points but
  is not reported as the file's.

## Params (all for the label; refused with the stack alone)

A label opened without them, or with one that does not fit, raises an error that ends with what the files
offer. On the tested pair:

```
params.x_column, params.y_column, params.z_column, params.unit must be set: ... The table (...-NucleiCoordinates.xlsx,
sheet 'Objects') has its header in row 1 and 3609 filled rows below it; its columns: A 'Nucleus': 3609 texts, the
first 'Nucleus_0001', the last 'Nucleus_3609'; B 'X': 3609 numbers, 81.1 to 516.6 (as voxel indices inside the
stack along x, y, z); C 'Y': 3609 numbers, 64.5 to 944.5 (as voxel indices inside the stack along z); D 'Z': 3609
numbers, 82.8 to 522.2 (as voxel indices inside the stack along x, y, z). The stack (...PL(YD).TIF) is 1000 pages
(z) of 600 rows (y) by 600 columns (x) and states no voxel size (no ImageJ calibration)
```

- `x_column`, `y_column`, `z_column` (str): the header name, as written in the sheet, of the column that runs
  along the stack's x (the width of a page), y (down a page) and z (through the pages). All three are needed;
  `z_column` is refused on a one-page stack. **How they are chosen:** from the error above. A column's name does
  not say its axis: here `Y` reaches 944.5, which only the 1000 pages hold, so `z_column: "Y"`. Where two
  columns fit the same axes (here `X` and `Z`, a page being square), the spans cannot tell them apart; the
  deposit's own description or its other files do (for this deposit, below), and a wrong choice that keeps every
  point inside is not refused. For every workbook of Zenodo 20391579: `x_column: "X"`, `y_column: "Z"`,
  `z_column: "Y"`.
- `unit` (str, `voxel` or `um`): what the three columns count in. `voxel`: indices of the stack's voxels from 0.
  `um`: micrometres from the stack's first voxel, divided by the voxel size. Needed; the workbook does not state
  it. **How it is chosen:** from the deposit's description, and from the error above: columns that span about
  the stack's size in voxels are voxel indices. For Zenodo 20391579: `voxel`.
- `voxel_size_nm` (`{x: , y: , z: }`, nanometres): with `unit: um` only, the size of the stack's voxels; needed
  wherever the TIFF has no ImageJ calibration, and used in place of the file's when set. Copy the record's
  `imaging.voxel_size_nm`. Refused with `unit: voxel`.
- `id_column` (str): the header name of the column that gives each point its id. Every row must give a whole
  number from 1 and no two the same; otherwise open raises with the first rows that do not. Chosen from the
  error above: the column of names or numbers (`Nucleus`). Left out, ids are the sheet's row numbers.
- `sheet` (str): the name of the worksheet with the points. Not needed for a workbook with one worksheet (the
  tested one: `Objects`). On a workbook with several, or with a name it does not have, open raises with the
  worksheets' names, which is the list to choose from.

Quote a header that YAML would read as a number or a boolean. Nothing here needs `harness describe`.

## Known limits

- *A point is one voxel.* A nucleus is some hundred voxels; the label marks its centre only. The deposit's
  outlines are in the Arivis members (below), which this snippet does not read.
- *The segmented stacks are almost empty, and the crop job's content filter drops nearly every crop of them*
  (see *The deposit's images*). The reader returns the file's values as they are. A binding that is to yield
  crops binds the helper stacks, where a zip has one; 13 of the 16 zips have none.
- *On a helper stack the label lists the serosa only.* The image shows every nucleus of the embryo; the table
  lists the about 800 that were segmented at that time point. 0 means not listed.
- *Two columns that fit the same axes are not told apart*, and a table in micrometres read as voxels (or the
  reverse) is refused only when a point leaves the grid.
- *Voxel centres at whole numbers, counted from 0.* A table that counts voxels from 1, or whose voxel `i` spans
  `i` to `i + 1`, would be marked a voxel or half a voxel off.
- With `unit: um` the origin is the stack's first voxel; a table with an offset is not handled.
- The header is one row, the first filled one; a title above it, a header of two rows, merged cells, hidden
  rows, several tables on one sheet and dates are not interpreted. Chart sheets are not listed among the
  worksheets. `.xls` (not a zip) and password-protected workbooks are refused as not a zip.
- The stack form reads one series of grey or RGB pages; no channels as pages, OME voxel sizes or one-IFD
  ImageJ stacks. A label on an RGB stack is `zyx`, the stack's shape without c.
- Not exercised on real files, on synthetic ones only (through the harness loader and `io` over its range
  server): `unit: um` with `voxel_size_nm` and with an ImageJ calibration, uncompressed, tiled, big-endian,
  BigTIFF and one-page TIFFs, RGB pages in several strips, in tiles or with separate sample planes, strips read by range and stored zip members, inline and rich-text strings, sheets
  without cell references or with the header below row 1, `sheet` on a workbook with several worksheets, ids
  past 65,535, two points in one voxel, and the refusals.

## The deposit's images: masked stacks and helper stacks

- **`...PL(YD).TIF`, the stack that was segmented, is masked to the nuclei.** 0.7% of DS0015's voxels are
  nonzero (1.2% of DS0001's; 0.8% of DS0016TP0022's and 4.3% of DS0006TP0036's in each of their two filled
  samples), at most 1.25% of any plane of DS0015. Of 4000 random 256 x 256 plane boxes of DS0015, 0.4% hold more
  than 5% nonzero and none more than 6.4%. `harness crop` accepts a crop only when no one value
  holds more than 95% of it, so a crop job on the DS0015 pair alone made 2 crops of 8 asked for (78 of 80
  candidates dropped for content; 1 crop in the worker's job), although `harness smoke` passes. That is the
  data; a reader does not change it.
- **The name does not say the pixel type.** `Kraemer2026A-DS0006TP0036DR(D1)CH0001PL(YD).TIF` is `IYXS`
  (1000, 600, 600, 3) uint8 like the `CH(TM)` stacks, its third sample all zero. The stack form reads what the
  file holds.
- **`...PL(ZS)-Helper.TIF` is the image a crop can be made of.** `IYX` (1000, 600, 600) uint8, Adobe-deflate
  strips of 16 rows, no calibration, 178 to 197 MB; at least 99.3% of its voxels are nonzero (median 10 to 12,
  99th percentile 79 to 84). It is the embryo at the table's time point, unmasked, on the grid of the `PL(YD)`
  stack of the same stem: the second sample of that stack correlates with the helper at 0.56 to 0.66 over all
  voxels and 0.64 to 0.91 where it is not masked (its first sample at 0.08 to 0.15), and the table's points
  lie on the helper's nuclei with the same columns:

  | helper | rows | helper at the marked voxels | above the stack's p99 there | `X` and `Z` exchanged | moved 3 voxels along z / y / x | stack mean |
  |---|---|---|---|---|---|---|
  | DS0006TP0036 | 794 | mean 181 | 98.6% | mean 29, 5.3% | mean 139 to 149 | 17 |
  | DS0016TP0022 | 826 | mean 167 | 99.8% | mean 28, 6.3% | mean 112 to 153 | 16 |
  | DS0003TP0021 | 784 | mean 138 | 78.7% | mean 30, 4.2% | mean 118 to 123 | 17 |

  The deposit's description calls them "helper" images and names no table for them; the pairing above is from
  the pixels. In DS0003TP0021's table four pairs of rows lie within a voxel of each other (`Nucleus_0021` and
  `_0764`, `_0102` and `_0103`, `_0112` and `_0652`, `_0147` and `_0148`): 780 marked voxels, `n_hidden` 4.

## Example

`examples/zenodo-20391579-slice2-tribolium-nuclei-segmentation.yaml` binds three raws, each with its table as a
label under the same params (`x_column: "X"`, `y_column: "Z"`, `z_column: "Y"`, `unit: voxel`,
`id_column: Nucleus`):

- **raw 0, the DS0015 pair**, the deposit's smallest zip and the record's sample.
  `Kraemer2026A-DS0015TP0009DR(D1)CH0001PL(YD).TIF` (a deflated member, 8.2 MB; `IYX` (1000, 600, 600) uint16,
  Adobe deflate, strips of 16 rows, no calibration; masked, 0.7% of its voxels nonzero) and
  `Kraemer2026A-DS0015TP0009-NucleiCoordinates.xlsx` (10 parts, one worksheet `Objects`, A1:D3610, names as
  shared strings, coordinates with one decimal): 3609 blastoderm nuclei.
- **raw 1 and raw 2, two helper stacks**: `Kraemer2026A-DS0006TP0036DR(D1)CH0001PL(ZS)-Helper.TIF` (183 MB) with
  `Kraemer2026A-DS0006TP0036-NucleiCoordinates.xlsx` (794 rows) and
  `Kraemer2026A-DS0016TP0022DR(D1)CH0001PL(ZS)-Helper.TIF` (197 MB) with
  `Kraemer2026A-DS0016TP0022-NucleiCoordinates.xlsx` (826 rows). They are what the crop job's crops come from:
  with the DS0015 pair alone it made 1 crop. `harness crop` on this binding made every crop asked for: 4 of 4,
  8 of 8 and 16 of 16, over two or three seeds each (0 to 17 candidates dropped for content, all on raw 0; 62
  of the 64 crops on raw 1 or 2, 2 on raw 0), and `harness verify` passed all 8 of a run (made with a licence added to
  the record copy; the issue's Record block carries none). The sampler draws a
  raw for every 8 candidates, so about a third of the candidates fall on raw 0 and nearly all of those are
  dropped. Replaying the sampler on these files over 1500 seeds, a job asking for 8 or 16 crops made them all
  every time (with one helper stack bound in place of two, 99.2% of the time for 8). The binding fetches 390 MB.

Checked on raw 0's files, through the harness loader and `io`:

- the stack form equals `tifffile.imread` voxel for voxel, whole and on 50 regions (ints, slices, steps,
  reversed, boxes several planes deep);
- the label equals an independent parse of the sheet (regular expressions over the XML; the voxel of
  `Nucleus_<n>` holds `n`), whole and on the same regions: 3609 rows, 3609 marked voxels, ids 1 to 3609, every
  one inside the grid and in a voxel of its own;
- **the unit and the frame**, which the workbook does not state and the record left unchecked. The zip's Arivis
  members are SQLite files. The `.sis` header gives `PixelSize width="1" height="1" depth="1"`: Arivis had no
  calibration and measured in voxels. The `.objects` file lists each `Nucleus_####` (its `Id` the number in the
  name) with its voxels, plane by plane as runs along x. Against the centroids of those voxels (3602 objects
  stored as runs), the workbook's `X` is Arivis x, its `Z` Arivis y and its `Y` Arivis z (the plane), with mean
  differences of -0.007, -0.006 and +0.016 voxels (std 0.13, 0.12, 0.17; the deposit says the table is the
  intensity-weighted centre of mass). So the table is in voxel indices with a whole number at a voxel's centre.
  Drawn at their stored indices, the objects' 1,470,126 voxels lie on nonzero raw at 99.999% and fall off evenly
  one voxel either way (95% along x and y, 92% along z), so Arivis's indices are the TIFF's column, row and
  page from 0;
- the same on the pixels, at the voxels the label marks:

  | reading | rows inside | raw nonzero there | mean of raw |
  |---|---|---|---|
  | as bound (`X` -> x, `Z` -> y, `Y` -> z, nearest voxel from 0) | 3609 | 99.94% | 51209 |
  | floor in place of nearest | 3609 | 99.86% | 50893 |
  | counted from 1 | 3609 | 99.67% | 49401 |
  | moved 3 voxels along z / y / x | 3609 | 96.1 to 99.0% | 40879 to 43448 |
  | `X` and `Z` exchanged | 3609 | 11.3% | 3130 |
  | as named (`X` -> x, `Y` -> y, `Z` -> z) | 2337 (refused) | 3.5% | 1254 |
  | `unit: um` at the record's 645 nm | 1093 (refused) | 0.8% | 190 |
  | all voxels of the stack | | 0.7% | |

- **a second pair, not in the example binding**: DS0001, `Kraemer2026A-DS0001TP0028DR(D1)CH(TM)PL(YD).TIF`
  (`IYXS` (1000, 600, 600, 3) uint8, RGB, Adobe deflate, one strip a page; the third sample is all zero) and its
  table of 1094 nuclei (same sheet and header). The stack form, `czyx` (3, 1000, 600, 600), equals
  `tifffile.imread` whole and on regions. With the same params all 1094 rows are inside and the raw is nonzero
  in its second sample at 100% of the marked voxels (84% in the first; 1.2% of the stack is nonzero), against
  13% in any sample with `X` and `Z` exchanged; as named, 364 rows leave the grid. Two nuclei there share a
  voxel (1093 marked, `n_hidden` 1);
- **the helper pairs of the example binding** (raw 1 and 2), through the harness loader and `io`: the stack form
  equals `tifffile.imread` voxel for voxel, whole and on 40 regions each; the labels equal an independent parse
  of the sheets (794 and 826 rows, as many marked voxels, ids 1 to 794 and 1 to 826, every row inside and in a
  voxel of its own); the raw at the marked voxels is in the table above;
- `harness smoke` and `harness crop` on the example binding: see the pull request.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
