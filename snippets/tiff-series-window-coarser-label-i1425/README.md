# tiff-series-window-coarser-label-i1425

Reads a window of a volume that is kept as one single-plane grey TIFF file per z plane over HTTP, and the
coarser TIFF stack that labels that window, on the window's grid. What the urls stand for chooses the form:

- **A series, two or more files** (plain urls, or globs over an HTTP directory index, `<dir url>/::<glob>`;
  `io.expand` resolves them): the box `size_zyx` at `offset_zyx` of the volume.
- **A stack, one url** (a TIFF with a page per plane): the stack with each stored voxel repeated a whole number
  of times per axis, so that it fills `size_zyx`.

```
series:  array[z, y, x] = file[offset_z + z][offset_y + y, offset_x + x]
stack:   array[z, y, x] = stored[z // k_z, y // k_y, x // k_x]        k = size_zyx / stored shape, per axis
         with threshold:  1 where that stored value >= threshold, else 0 (uint8)
```

Bound as a raw (the series) and its label (the stack) with one `size_zyx`, the two have one shape.

Why it exists: in `empiar-10563-placenta-micro-ct-segmentation` the raw is 2120 files of 2520 x 2520 float32 and
the label a 750 x 750 x 750 stack: a segmentation of the central 1500 x 1500 x 1500 px, down-sampled by 2 (Tun et
al. 2021, PMC8169212, Methods 4.2). No snippet cut a series in y and x, and none repeated a stack onto a finer
grid along all three axes.

## The series

- **Order.** z is the place of a file in the order of the numbers in the names (the last run of digits), not
  the order of the urls or of the listing. The numbers must count up one by one: a gap or a number twice is
  refused, since a missing plane would shift every later one. `offset_zyx`'s z is counted in files from the
  first, which is the file's number where the series starts at 0, as the example's does.
- **Every file is one grey plane** (one page, tifffile axes `YX`). The first file's header is read at open and
  gives the plane's shape and dtype; each other file's header is read when a region first touches it, and a file
  of another shape or dtype is refused there.
- The array is `zyx`, of the files' dtype in native byte order, `voxel_size_nm` None (a plain TIFF's resolution
  tags describe print size).

## The stack

- A TIFF whose first series is a stack of grey planes with a page each (tifffile axes `ZYX`, `IYX` or `QYX`).
  Palette pages give their stored indices (the example's has a red lookup table, index = intensity).
- **Each stored voxel is repeated, never interpolated**: stored voxel `j` covers array voxels `j * k` to
  `j * k + k - 1` along each axis, from the array's first voxel on. The stack has no place of its own: it fills
  the window, and where the window lies is the series' `offset_zyx`.
- The axes are taken as stored. No param flips or transposes them; the example's were checked on pixels (below).
- The array is `zyx`, uint8 0/1 with `threshold`, else the stored dtype; `voxel_size_nm` None.

## Params

- **`size_zyx`** `[z, y, x]`: the window's size in voxels of the series, the same in both sources. Series: the
  size of the box, default the whole series. Stack: the size it is presented at, default its stored shape.
  **How to choose it:** from what the record's documents say of the labelled region. A size that does not fit
  is refused with what the files offer: the series' extent (`it is zyx [2120, 2520, 2520] (2120 files of 2520 x
  2520 float32)`), or the stack's stored shape and the sizes that are whole multiples of it (`stores zyx [750,
  750, 750] uint8 ... [1500, 1500, 1500] (each stored voxel 2 times along each axis); ...`).
- **`offset_zyx`** `[z, y, x]` (series): the window's first voxel. Default `(extent - size_zyx) // 2`, the
  window centred. **How to choose it:** no file states where a label's window lies, and "central" in a paper is
  a guess to a voxel or two (the example's is one plane off centre). Bind the centred default, then measure on
  the pixels as below and give the numbers as the reason. A window that leaves the series is refused with the
  range that fits: `offset_zyx may be [0, 0, 0] to [620, 1020, 1020]; [310, 510, 510] centres the window`.
  Refused on a stack.
- **`count`** (series): the number of files the urls must stand for, from a complete listing; another number
  fails at open (`the urls stand for 2120 files numbered 0 to 2119, params.count says 2000`). Refused on a stack.
- **`threshold`** (stack): 1 where the stored value is at least this, 0 elsewhere. For a mask stored with soft
  edges. **How to choose it:** from what the record says of the values (two values that hold nearly all voxels
  and rare ones between: the middle). Without it the stored values are the array's. Refused on a series.

Nothing here needs `harness describe`'s format parsers.

## How pixels are read

- **Only the planes and rows a region asks for**, each plane once, the rows at full width in one byte range
  (`io` fetches 1 MiB blocks, so cutting columns out of a row would save nothing). All planes of a box are asked
  for in one `io.read_many` call where the harness has it, one at a time where it has not. `access` is `chunk`.
- Series: a file's header is taken from its first 64 KiB (asked for with the other files' in one call), or
  through `io.open` when it is not there. A 256 x 256 patch of the example's raw costs 5 MiB a plane: the block
  with the header and the four blocks its 256 rows of 10,080 bytes lie in.
- Stack: the page offsets are read once at open (the example: 750 pages, 3.0 MB fetched to open raw and label).
  A 256 x 256 patch of the example's label is 128 stored rows of 750 bytes, one or two blocks.
- A compressed or tiled page is decoded whole by tifffile and cut (`access: plane`); a file whose server does
  not serve ranges (`NeedsFetch`) is staged whole (`plane` for a series, `file` for a stack).
- Integer, stepped, reversed, empty and overlong selections on every axis give what numpy gives.

## Known limits

- **Whole voxels, one corner.** The stack's first voxel is taken to start at the window's first voxel, and the
  factor is a whole number. A label on a window shifted by part of a stored voxel is placed to the nearest raw
  voxel that `offset_zyx` can name.
- **Repeating is not the label at the raw's resolution**: an outline is as coarse as the stored voxel (2 raw
  voxels in the example).
- No voxel size is read from either file. No flip or transpose of the stack. Plain HTTP files only, no archive
  members. Grey planes only: no RGB, no channels, no time.
- A stack that ImageJ wrote behind one IFD (over 4 GiB) is not read: a page per plane is required.

## Example

`examples/empiar-10563-placenta-micro-ct-segmentation.yaml`, both on `ftp.ebi.ac.uk`, read by range.

| file | TIFF | array |
|---|---|---|
| `raw_tomogram_data/tomo_120077_00000.tiff` .. `02119.tiff` (25,401,968 B each) | tifffile, little-endian, one uncompressed float32 page of 2520 x 2520, data from byte 368; resolution 1/1, no unit | `offset_zyx: [309, 510, 510]`, `size_zyx: [1500, 1500, 1500]`, `count: 2120` → `zyx` (1500, 1500, 1500) float32: files 309 .. 1808, rows and columns 510 .. 2009 |
| `segmented_data/sample_120077_segmented_data.tif` (421,980,091 B) | ImageJ 1.52p, big-endian, 750 uncompressed uint8 palette pages of 750 x 750, page `p` at byte 1729 + 562,500 `p`; no calibration | `size_zyx: [1500, 1500, 1500]`, `threshold: 128` → `zyx` (1500, 1500, 1500) uint8, 1 = fetal villous tissue, 0 = intervillous space |

Stored values: 64.1 % are 255, 34.5 % are 0 and 1.5 % lie between (every 7th page counted).

### Where the window lies and how the label is turned (measured; no source states either)

Read whole for this: the label, and raw files 306-315, 696-705, 1056-1064, 1396-1405 and 1798-1809.

**Orientation.** A texture map of a raw file (log of the local energy of the high-passed plane, at a quarter of
the scale) was correlated with every plane of the label along each of its three axes, in each of the 8 in-plane
orientations, at every shift of the window in steps of 4 px. Best of all 24 orientations x 750 planes:

| raw file | best | NCC | best other orientation |
|---|---|---|---|
| 700 | stored order, no flip, page 195, corner (512, 508) | 0.20 | 0.16 |
| 1060 | stored order, no flip, page 374, corner (512, 508) | 0.22 | 0.21 |
| 1400 | stored order, no flip, page 546, corner (512, 508) | 0.28 | 0.18 |
| 1700 | stored order, no flip, page 696, corner (512, 512) | 0.39 | 0.20 |

(File 310 lies at the label's first pages, which are not its own, see below; the map found nothing there.) The
texture map is a blunt measure, so the place was then measured on the outline.

**The measure.** Phase contrast draws each villus surface as a dark and a bright line. The measure is the mean
of the high-passed raw (the plane less its Gaussian blur of sigma 4 px, in units of its standard deviation) on
the boundary pixels of the label (>= 128, repeated 2 x 2; 16 px at the borders and at the seams left out), for
one raw file against one label page, at every corner (y, x) the window can have. Where the outline fits it lies
on the dark line and the measure is strongly negative; 5 px to any side it is positive.

**y, x.** For every page away from the label's faces (below) against a file it lies on, the lowest of all
1021 x 1021 corners is at (510, 510), -0.24 to -0.30, and nothing more than 12 px away is below -0.04. The mean
over the 23 pairs read of a page (2 to 747) with a file it lies on, around that corner:

| y \ x | 508 | 509 | 510 | 511 | 512 |
|---|---|---|---|---|---|
| 508 | -0.048 | -0.074 | -0.073 | -0.040 | 0.013 |
| 509 | -0.116 | -0.164 | -0.171 | -0.129 | -0.051 |
| 510 | -0.144 | -0.208 | **-0.223** | -0.181 | -0.091 |
| 511 | -0.121 | -0.189 | -0.210 | -0.172 | -0.087 |
| 512 | -0.056 | -0.115 | -0.136 | -0.108 | -0.042 |

A parabola through it has its lowest point at (510.3, 509.8): the centred corner, (2520 - 1500) / 2.

**z**, at corner (510, 510), a page against ten files:

| page 195, file | 696 | 697 | 698 | 699 | 700 | 701 | 702 | 703 | 704 | 705 |
|---|---|---|---|---|---|---|---|---|---|---|
| | -0.070 | -0.145 | -0.205 | **-0.2365** | **-0.2363** | -0.208 | -0.153 | -0.084 | -0.023 | 0.013 |

| page 545, file | 1396 | 1397 | 1398 | 1399 | 1400 | 1401 | 1402 | 1403 | 1404 | 1405 |
|---|---|---|---|---|---|---|---|---|---|---|
| | -0.084 | -0.150 | -0.208 | **-0.2375** | **-0.2391** | -0.208 | -0.147 | -0.071 | -0.020 | 0.001 |

Both are even about the middle of two files, 699.5 and 1399.5: page `p` lies on files `309 + 2p` and
`310 + 2p`, which is `offset_zyx` z = 309 (ImageJ's slices 310 .. 1809, counted from 1). Centred, 310, would
put the middles at 700.5 and 1400.5, one file on. The middle of the profile (a parabola through its lowest
three values) for the other pages read, against `309.5 + 2p`:

| page | 2 | 194 | 196 | 197 | 377 | 544 | 546 | 547 | 745 | 746 | 747 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| measured | 313.5 | 697.3 | 701.3 | 703.4 | 1063.2 | 1397.4 | 1401.2 | 1403.3 | 1799.5 | 1801.3 | 1803.1 |
| 309.5 + 2p | 313.5 | 697.5 | 701.5 | 703.5 | 1063.5 | 1397.5 | 1401.5 | 1403.5 | 1799.5 | 1801.5 | 1803.5 |

So the factor is 2 over the whole depth, and the window is files 309 .. 1808.

**The label's own faces.** The paper says the crop was segmented as eight subvolumes (375 pages each way). On
the two pages next to each z face of a subvolume the label repeats a page further in:

| page | 0 | 1 | 374 | 375 | 376 | 748 | 749 |
|---|---|---|---|---|---|---|---|
| measured | 312.1 | 312.3 | 1056 or lower | 1062.1 | 1062.3 | 1804.2 | 1804.5 |
| 309.5 + 2p | 309.5 | 311.5 | 1057.5 | 1059.5 | 1061.5 | 1805.5 | 1807.5 |

There the outline is up to 3 raw planes (2.4 µm) off in z, and raw files 1058 and 1059 fit no page. That is in
the label as deposited, not in where the window lies: from the third page on it fits. The same may hold at the
y and x faces (rows and columns 0, 750, 1500 of the array); it was not measured. Seams at array z, y, x = 750
are to be expected.

### What else was checked on the real files, through the harness's loader and `io`

- **`harness smoke` of the example binding**: ok, raw `[1500, 1500, 1500]`, label `[1500, 1500, 1500]`, no
  warnings, no errors, 8,268,252 B fetched.
- **The reads are the files' bytes**, against the files downloaded whole: array plane 0, 256 x 256 at the
  corner, is `tomo_120077_00309[510:766, 510:766]` and page 0 at >= 128, each voxel 2 x 2 (values 0 and 1); plane
  391 whole is file 700 `[510:2010, 510:2010]` and page 195 (62.0 % tissue); a 256 x 256 box 5 planes deep
  (array z 1089 .. 1093) is files 1398 .. 1402 and pages 544 .. 546; a reversed, stepped region with one column
  equals the same cut; without `threshold` the label is the stored values.
- **`harness crop --n 4 --seed 0`**: 4 crops (array planes 202, 446, 525, 714), 25,618,363 B fetched, none
  rejected, no warnings or errors. In `harness preview` the label's outline runs along the villus surfaces.
  `harness verify` finds one thing on each crop, `crop.json has no licence`: the issue's record block carries
  none, which is not this snippet's to give.
- **Refusals**: an `offset_zyx` that leaves the series, a wrong `count`, a `size_zyx` that is no multiple of the
  stack, `offset_zyx` on the stack and `threshold` on the series, each with the message quoted above.

Not from real data, on files written for the purpose and served by the harness's range server (14 tests, kept
out of the repository because a snippet's pull request adds its directory only): series written little- and
big-endian, in several strips and zlib-compressed, as a glob over an index listed in reverse and as plain urls
out of order, starting at a number other than 0; stacks as ImageJ writes them (uint8, palette, big-endian,
zlib), at k of 1, 2 and 3 on one axis; 48 regions each (ints, negative ints, stepped, reversed, empty and
overlong slices, 40 at random) equal the same cut of the arrays written; a 64-row box of a 2 MiB plane fetching
at most two blocks a plane and no file past the box; a file of another shape inside a series, a gap in the
numbers, a single plane or an RGB file as a stack, and each refusal above with its message.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
