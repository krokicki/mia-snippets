# tiff-stack-label-on-coarser-grid-i880

Reads a TIFF stack of grey planes with `tifffile`, from a plain URL or a zip member (`<zip url>::<member>`), a
stack that ImageJ wrote behind a single IFD (its way past 4 GiB) included. It has two forms, told apart by the
number of URLs:

- **Stack form, `urls: [<tiff>]`**: the stack as it is, or one channel of an ImageJ hyperstack (`channel`).
- **Grid form, `urls: [<label tiff>, <grid tiff>]`, no params**: the first file, a stack of label ids, presented
  on the y/x grid of the second, whose pixels are a whole number `k` of the label's pixels wide.

Why it exists: in `s-bsst1175-hela-sbf-sem-lysosomes-clem` the lysosome labels were drawn on the 7 nm SBF-SEM
stack (`Labels-lyso1-4_7nm.tif`, 133 x 9845 x 10717, 14.0 GB), but the deposit holds the EM only binned, inside
composites with the registered Airyscan channels: 133 x 5 x 4923 x 5359 at 14 nm (17.5 GB) and 133 x 5 x 2461 x
2679 at 28 nm. The harness needs a label with its raw's shape. `tiff-zip-member-box-i733` reads all three files
(one-IFD ImageJ stacks, by byte offset) but presents each on its own grid, so smoke fails with `label 0 zyx [133,
9845, 10717] does not match raw 0 zyx [133, 4923, 5359] outside c`.

## Grid form

```
label[z, y, x] = stored label[z, y * k, x * k]          for every pixel (y, x) of the grid file
```

- **The order of the URLs matters**: the label first, then the file whose grid it is presented on (the raw the
  label pairs with). Of the second file only the header is read (shape and pixel size), never a pixel.
- **`k` comes from the two files' own pixel sizes**, not from the binding and not from the shapes: both must be
  ImageJ TIFFs that state a unit of length and `X/YResolution`; `k` is the grid's pixel size over the label's,
  which must lie within 1 % of one whole number, at least 1, for rows and columns alike. The example's files
  state 142.555316 and 71.277658 pixels per micron: `k` = 2.0000.
- **The shapes are checked against `k`**: on y and on x the grid has between `floor(n / k)` and `ceil(n / k)`
  pixels for the label's `n`, so that every grid pixel has its label pixel and less than one grid pixel of the
  label is left over (4923 = ceil(9845 / 2); the 28 nm composite's 2461 = floor(9845 / 4)). The grid file's z
  planes, when it has a z axis, are the label's in number and, where both state it, in spacing: only rows and
  columns are stepped over.
- **Anything else is refused** with both files' axes, shapes, dtypes and pixel sizes in the message: a label with
  a channel axis or of a float dtype, a file without a pixel size, a ratio that is not whole (1.5) or below 1 (the
  URLs the wrong way round, or a label coarser than its raw), shapes that are not one field. There is no param to
  override the checks: a label that fails them is not known to lie on that grid.
- The array has the label's axes (`zyx`, or `yx`) and dtype, the grid's y and x extent, and `voxel_size_nm` of
  the grid's pixel size in y and x and the label's own spacing in z.

**Why this is in a reader.** A snippet must not resample (SPEC §2). This form makes no value: every pixel it
returns is one stored id of the label file, at a place the two files' calibrations fix, and no two ids are ever
mixed, averaged or voted on. The other honest choice, repeating each raw pixel `k` x `k` times onto the label's
grid, would present raw pixels the microscope pipeline never made and claim a 7 nm voxel for a 14 nm picture.
What the choice costs is said under Known limits.

**A common corner is assumed.** ImageJ TIFFs carry no origin, so the snippet takes pixel (0, 0) of both pictures
to start at the same place: grid pixel (y, x) covers label pixels `y*k .. y*k + k - 1`, and takes the first of
them. The shapes agree with that only to within a pixel, and the record did not check it. A binding that uses
this form says in its `reasons` what it measured (the example: below).

## Stack form

- **Axes.** tifffile's `series[0]`: the pages must be grey planes (`YX`); the axes before them map `Z`/`Q`/`I`
  → `z` and `C` → `c`, size-1 axes dropped. An ImageJ hyperstack `ZCYX` is read with `channel` as `zyx`; a
  plain multi-page TIFF is `zyx`, a single page `yx`. A file with a time axis or RGB pages is refused.
- **`channel`** is required for a file with a channel axis, because the channels of a composite are not
  interchangeable under one label (here: one EM channel and four fluorescence channels). Without it, or with
  an index the file lacks, the error lists the channels with what ImageJ's metadata says of each:

  ```
  ... tifffile axes 'ZCYX' (133, 5, 4923, 5359) uint8 has 5 channels and params.channel is not set. Set it to
  the one the labels annotate (0-based; the array then has no c axis):
    0: lookup table colour #00FF00, display range 0 to 255
    1: lookup table colour #0000FF, display range 0 to 255
    2: grey lookup table, display range 155 to 240, first plane labelled '4:  z=0.15000000000000002 micron (21.3832 px) [layer]'
    3: lookup table colour #00FFFF, display range 0 to 255
    4: lookup table colour #FF00FF, display range 0 to 255
  ```

  A file whose metadata says nothing of its channels lists their indices.
- **Voxel size.** ImageJ `unit` (nm, micron, mm) with `X/YResolution` and `spacing`; otherwise `None` (a plain
  TIFF's resolution tags describe print size).

## How pixels are read (both forms)

- **Access.** A stored zip member or a plain file on a server that honours Range is opened with `io.open`
  (`access: plane`); a deflated member raises `NeedsFetch` and is staged whole with `io.fetch` (`access: file`).
  `open_array` reads headers only: smoke of the example, three headers and one patch of raw and label, fetched
  9.4 MB.
- **A stack with one IFD for all its planes** (the description says `images=N`, the file has one page and the
  planes follow page 0's data) is read by byte offset: plane `p` lies at `page 0's data offset + p * plane
  bytes`, and plane `p` of a hyperstack is `z * channels + c`. The open refuses such a file unless the page is
  plain contiguous samples and the file is long enough for every plane, and refuses an ImageJ file in which
  tifffile finds another number of planes than `images=` states (a file cut short is otherwise read as one
  plane).
- **Only the rows asked for.** A read takes, per plane, one byte range: the stored rows from the first to the
  last the region needs, at full width. In grid form those are rows `y0 * k .. (y1 - 1) * k`; every `k`-th row
  and column of them is kept. A 256 x 256 patch of the example's label is 511 rows of 10717 bytes, 5.5 MB of a
  105.5 MB plane; a patch of one raw channel 256 rows of 5359 bytes, 1.4 MB of 26.4 MB.
- **A page per plane** (any TIFF under 4 GiB): an uncompressed page of contiguous strips is read the same way,
  by offset; a compressed or tiled page is decoded whole by tifffile and cut.
- Byte order is the file's (the example's files are big-endian); the array is native. Integer, stepped,
  reversed, empty and overlong selections on every axis give what numpy gives on the whole array.

## Params

- `channel` (stack form only): 0-based index on the channel axis. **How to choose it:** bind without it and
  run `harness smoke`; the error lists the channels (above). Take the one the labels annotate, here the one
  grey channel among colour lookup tables, and say in `reasons` which line was chosen. Check the choice by
  looking: `harness describe --binding` gives each raw's percentiles. It fails, naming the file's axes, on a
  file without a channel axis, and is refused with two URLs.

The grid form takes no params: `k` is read from the files. Nothing here needs `harness describe`'s format
parsers.

## Known limits

- **Decimation, not a vote.** A grid pixel takes its top-left label pixel of `k` x `k`. An object narrower than
  `k` label pixels can be missed and an outline moves by up to `k - 1` label pixels (one 7 nm pixel in the
  example, half a raw pixel). For the example's lysosomes, hundreds of nm across, plane 40 keeps 2202 of id 1's
  8782 pixels and 471 of id 2's 1911, a quarter of each to within 2 %.
- **The corner is assumed**, as said above; an offset between the two pictures is not a param. A dataset that
  states one needs a snippet that takes it.
- **Both files must be ImageJ TIFFs with a pixel size** for the grid form; an OME-TIFF's or a plain TIFF's
  calibration is not read.
- Grey pages only: no RGB, no time axis, no Orientation tag (the pages are read as stored), `series[0]` only.
- Rows are read at full width, in the grid form from the first to the last needed, the skipped ones included:
  `io` fetches 1 MiB blocks, which a narrower read of 10 KB rows would not save. A whole label plane of the
  example is 105.5 MB fetched for 26.4 MB returned.
- The offset path trusts the layout tifffile reports from ImageJ's description (`images`, `channels`,
  `slices`), as ImageJ itself does.
- A deflated zip member is staged whole, however large.

## Example

`examples/s-bsst1175-hela-sbf-sem-lysosomes-clem.yaml`: channel 2 of the 14 nm composite as raw, and the 7 nm
label on that composite's grid. All plain URLs on `ftp.ebi.ac.uk`, read by range.

| file | TIFF | array |
|---|---|---|
| `EM04534_04_dU_14nm_Affine_COMPOSITE.tif` (17,544,288,628 B) | ImageJ 1.54f, big-endian, uncompressed uint8, **one IFD** for `images=665`, series `ZCYX` (133, 5, 4923, 5359), data from byte 21223; 71.277658 px/micron, spacing 0.05 | `channel: 2` → `zyx` (133, 4923, 5359) uint8, `access: plane`, voxel 14.0296 / 14.0296 / 50 nm (x / y / z) |
| `Labels-lyso1-4_7nm.tif` (14,032,684,530 B) with the file above as grid | ImageJ 1.54f, big-endian, uncompressed uint8, **one IFD** for `images=133`, series `ZYX` (133, 9845, 10717), data from byte 5485; 142.555316 px/micron, spacing 0.05 | `k` 2 → `zyx` (133, 4923, 5359) uint8, `access: plane`, voxel 14.0296 / 14.0296 / 50 nm |

What was checked on the real files, through this snippet and the harness's loader and `io`:

- **`harness smoke` of the example binding**: ok, raw `[133, 4923, 5359]`, label `[133, 4923, 5359]`, no
  warnings, no errors, 9,437,184 B fetched.
- **A plane that holds labels.** The mask is sparse (4 lysosomes in 133 planes; the match agent found planes 13,
  39, 66, 93 and 119 empty). Plane 40 read whole through both arrays: the label holds ids 1 (2202 pixels, rows
  4203..4259, columns 1724..1778) and 2 (471 pixels, rows 2385..2413, columns 1265..1285), as the record says of
  that plane; the raw runs from 0 to 220, mean 93.5.
- **The reads are the files' bytes.** The label plane equals `stored[::2, ::2]` of the 9845 x 10717 plane read
  directly at byte `5485 + 40 * 9845 * 10717` (which holds 8782 and 1911 pixels of the two ids), and the raw
  plane equals the 4923 x 5359 bytes at `21223 + (40 * 5 + 2) * 4923 * 5359`. A 256 x 256 patch and a reversed,
  stepped region of both arrays equal the same cuts of those planes.
- **Where the label lies on the raw.** On plane 40 both ids outline a dark, membrane-bound body of channel 2
  (looked at with the outline drawn on the EM, three times enlarged: the outline follows the body's edge all
  round for id 1, and encloses the two dark lobes of id 2). Measured: the mean of channel 2 inside an id minus
  the mean in a ring 4 pixels wide around it, with the label moved a raw pixel at a time:

  | id | no shift | best | 2 px | 4 px | 6 px |
  |---|---|---|---|---|---|
  | 1 (2202 px) | -9.0 | -9.5 at one column on | -7.0 to -9.1 | -6.5 to -7.1 | -5.5 to -7.6 |
  | 2 (471 px) | -13.3 | -13.6 at one row on | -10.3 to -13.1 | -4.8 to -11.0 | -2.6 to -8.3 |

  (ranges over the four directions). Both are darkest within one raw pixel of no shift and the two ids disagree
  on the direction, so the pictures share their corner to within a raw pixel, which is as far as two objects on
  one plane can tell. Half a raw pixel, the choice among the 2 x 2 label pixels, is below what this resolves.
- **`harness crop --n 4 --seed 0`** of the example binding: 4 crops, 1,227,882,496 B fetched, 35 draws rejected
  as unlabelled and 1 for overlap, no warnings or errors. Crops 0 and 2 (plane 84, boxes at y 2816, x 2868 and
  y 2608, x 2919) hold id 4, 2315 and 2712 pixels: in `harness preview` its outline runs round one dark, round
  lysosome of channel 2, cut by the box's edge in the first. Crops 1 and 3 (planes 84 and 75) hold no label and
  no lysosome; the harness passes every second crop without one. `harness verify` finds one thing on each
  crop, `crop.json has no licence`: the record block of the issue carries no licence, which is not this
  snippet's to give. The mask is sparse, so a crop job spends most of its bytes on label planes that turn out
  empty, 105.5 MB each.
- **The other grid.** The label opened on the 28 nm composite: `k` 4, `zyx` (133, 2461, 2679), voxel 28.0593 nm.
  Header only; not bound, since the 14 nm composite holds the same picture at twice the resolution.
- **Refusals on the real files**: the composite without `channel` and with `channel: 7` (the list above), the
  two URLs the wrong way round (`the first url is the label and has a channel axis (5 channels)`, with both
  files' shapes and pixel sizes), `channel` on the label file.

Not from real data, on files written for the purpose and served by the harness's range server (25 tests, kept
out of the repository because a snippet's pull request adds its directory only): one-IFD stacks written as
ImageJ does (big- and little-endian, uint8 and uint16), one-IFD hyperstacks, stacks with a page per plane
(uncompressed in one strip and in several, LZW), a plain multi-page TIFF, a single page, stored and deflated zip
members. For each, every one of 38 regions (ints, negative ints, stepped, reversed, empty and overlong slices
on each axis, 25 drawn at random) equals the same cut of the array the writer was given: of the stack, of each
channel, and in grid form of `label[:, ::k, ::k]` cut to the grid, for `k` 1, 2, 3 and 4 with shapes that
divide, round up and round down. Also: grid pixel (y, x) is label pixel (y * k, x * k) row by row; a 64 x 64
patch of a 4 MiB label plane fetches at most two 1 MiB blocks; the channel list states lookup tables, display
ranges and plane labels as written; and each refusal above, a time axis, RGB pages, a stack cut short, three
URLs and an undeclared param are refused with the messages described.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
