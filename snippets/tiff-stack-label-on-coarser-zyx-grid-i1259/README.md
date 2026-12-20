# tiff-stack-label-on-coarser-zyx-grid-i1259

Reads a TIFF stack of grey planes with `tifffile`, from a plain URL or a zip member (`<zip url>::<member>`), a
stack that ImageJ wrote behind a single IFD (its way past 4 GiB) included. The number of URLs chooses the form:

- **One url, `urls: [<tiff>]`**: the stack as it is, or one channel of an ImageJ hyperstack (`channel`).
- **Two urls, `urls: [<presented tiff>, <other tiff>]`**: the first file on the voxels it shares with the
  second, where the two are one field at two voxel sizes. Bound twice, it gives a label and its raw one shape:
  - `[<label>, <raw>]`: the finer label's ids on the raw's z, y and x grid;
  - `[<raw>, <label>]` with `channel`: the raw cut to the planes its label covers.

Why it exists: in `s-bsst707-hela-fib-sem-lysosomes-clem` the lysosome label (`Labels_lysosomes_all5_10nm.tif`,
483 x 3500 x 2969 at 10 nm, 5.0 GB, one IFD) is twice as fine as the only EM the deposit holds, channel 2 of a
20 nm composite (243 x 5 x 1750 x 1485), along z as well as y and x. `tiff-stack-label-on-coarser-grid-i880`
steps over rows and columns only. And 483 label planes are 241.5 raw planes against 243: some raw plane has no
label plane, and no file says which.

## Two urls

Both files must be ImageJ TIFFs that state their voxel: a unit of length with `X/YResolution`, and `spacing` for
z. The unit may be written `micron`, `um`, `µm`, ImageJ's escaped `\u00B5m`, `nm` or `mm` (the example's label
says `micron`, its composite `\u00B5m`).

```
coarse voxel (r, y, x)  lies on  fine voxel (r * kz + z_shift, y * ky, x * kx)

label first:  array[z, y, x] = stored label[(r0 + z) * kz + z_shift, y * ky, x * kx]
raw first:    array[z, y, x] = stored raw[r0 + z, y, x]            (of the chosen channel)
```

for the coarse planes `r0 .. r1 - 1` whose fine plane exists, and every y, x of the coarse file.

- **`k` per axis comes from the two files' own voxel sizes**, never from the binding or the shapes: the coarser
  file's voxel over the finer's, within 1 % of a whole number of at least 1 along each of z, y, x, and the same
  file the finer along all of them. The example: 20 / 10 nm in y and x, 19.95868 / 9.98965 nm = 1.998 in z, so
  2, 2, 2. Which url is the finer is read from that, so the order of the urls only says which file is presented.
- **y and x** as in i880: the coarse file has between `floor(n / k)` and `ceil(n / k)` pixels for the finer's
  `n` (1750 = 3500 / 2, 1485 = ceil(2969 / 2)), and both pictures are taken to start at the same corner.
- **z**: the array holds exactly the coarse planes that have their fine plane. None is made up: a raw plane
  without a label plane is in neither array, so the label never says "background" where nothing was annotated.
  Where the plane counts cover each other at `z_shift` 0 (`floor(n / kz)` <= coarse planes <= `ceil(n / kz)`)
  that is the default, a common first plane as a common corner. Where they do not, `z_shift` is required.
- **Every value is a stored one.** A label voxel is one stored id at a place the calibrations and `z_shift`
  fix; ids are never mixed, averaged or voted on, and a raw is never stepped over: a finer first file with a
  channel axis or a float dtype is refused.
- **Refused**, with both files' axes, shapes, dtypes and voxel sizes in the message: a file without a pixel
  size; a stack against a single plane; plane counts that differ where a file states no `spacing`; a ratio
  that is not whole (1.5), or finer along one axis and coarser along another; y/x shapes that are not one
  field; a `z_shift` that leaves no plane; `z_shift` on files without z.
- The array has the first file's dtype, axes `zyx` (`yx` for single planes) and the coarse file's voxel size.
- Where both files have the same voxel size the first url counts as the finer: second-file plane `r` lies on
  first-file plane `r + z_shift`, so the two sources of such a pair take opposite signs.

## Params

- **`channel`** (first url an ImageJ hyperstack): 0-based index of the one channel to present. **How to choose
  it:** bind without it and run `harness smoke`; the error lists the channels with what ImageJ's metadata says
  of each. The example's:

  ```
  0: lookup table colour #00FF00, display range 0 to 255
  1: lookup table colour #0000FF, display range 0 to 255
  2: grey lookup table, display range 76 to 255
  3: lookup table colour #00FFFF, display range 0 to 255
  4: lookup table colour #FF00FF, display range 0 to 255
  ```

  Take the one the labels annotate (here the one grey channel, the EM) and check it by looking (`harness
  describe --binding` gives each raw's percentiles). Refused on a file without a channel axis.
- **`z_shift`** (two urls): the plane of the finer file that plane 0 of the coarser lies on. The same number
  goes into the label's and the raw's source. **How to choose it:** bind without it; where it is required the
  error lists every value at which one stack lies within the other, with what each keeps and drops. The
  example's (from the label's source; "first url" is the label):

  ```
  z_shift -3: the second url's planes 2..242 (241 of 243; 2 dropped at the first end, 0 at the last) lie on the first url's planes 1, 3, .. 481 of 0..482
  z_shift -2: the second url's planes 1..242 (242 of 243; 1 dropped at the first end, 0 at the last) lie on the first url's planes 0, 2, .. 482 of 0..482
  z_shift -1: the second url's planes 1..241 (241 of 243; 1 dropped at the first end, 1 at the last) lie on the first url's planes 1, 3, .. 481 of 0..482
  z_shift 0: the second url's planes 0..241 (242 of 243; 0 dropped at the first end, 1 at the last) lie on the first url's planes 0, 2, .. 482 of 0..482
  z_shift 1: the second url's planes 0..240 (241 of 243; 0 dropped at the first end, 2 at the last) lie on the first url's planes 1, 3, .. 481 of 0..482
  ```

  No file states it, so it is measured on the pixels: open raw and label with each candidate and compare (below
  is how the example's was), and write the numbers into the binding's `reasons`. Any whole number that leaves a
  plane is taken, also one outside the list (a label that sticks out of its raw at one end).

Nothing here needs `harness describe`'s format parsers.

## How pixels are read

- **Access.** A plain file on a server that honours Range, or a stored zip member, is opened with `io.open`
  (`access: plane`); a deflated member raises `NeedsFetch` and is staged whole (`access: file`). `open_array`
  reads headers only; of the second url nothing else is ever read.
- **One IFD for all planes** (the description says `images=N`, the file has one page): plane `p` lies at `page
  0's data offset + p * plane bytes`. Refused unless the page is plain contiguous samples and the file is long
  enough for every plane, or when tifffile finds another number of planes than `images=` states.
- **A page per plane**: an uncompressed page of contiguous strips is read by offset too; a compressed or tiled
  page is decoded whole by tifffile and cut. Plane `p` of a hyperstack is `z * channels + c`.
- **Only the rows asked for**, one byte range per plane at full width: stored rows `y0 * ky .. (y1 - 1) * ky`
  for a stepped label. A 256 x 256 patch of the example's label is 511 rows of 2969 bytes (1.5 MB of a 10.4 MB
  plane); of its raw channel 256 rows of 1485 bytes.
- Byte order is the file's; the array is native. Integer, stepped, reversed, empty and overlong selections on
  every axis give what numpy gives on the whole array. A box several planes deep reads each of its planes once.

## Known limits

- **Decimation, not a vote.** A coarse voxel takes one of its `kz * ky * kx` label voxels. An object thinner
  than `k` label voxels can be missed and an outline moves by up to `k - 1` label voxels (10 nm in the example).
  The example's ids keep a quarter of their pixels per plane (plane 60: 285, 894, 1399, 52, 1309 of 1153, 3573,
  5602, 197, 5212) and every second plane.
- **The y/x corner is assumed**; an offset in y or x is not a param. The example's was measured (below).
- **Whole voxels only**: `z_shift` places the stacks to one fine plane; the example's measured origin lies
  between two (below).
- **Both files must be ImageJ TIFFs with a voxel size** for two urls; OME or plain TIFF calibration is not read.
- Grey pages only: no RGB, no time axis, no Orientation tag, `series[0]` only. A palette page gives its stored
  indices (the example's EM channel has a grey lookup table).
- Rows are read at full width, the skipped ones included (`io` fetches 1 MiB blocks).
- A deflated zip member is staged whole, however large.

## Example

`examples/s-bsst707-hela-fib-sem-lysosomes-clem.yaml`, all plain URLs on `ftp.ebi.ac.uk`, read by range.

| file | TIFF | array |
|---|---|---|
| `EM04468_2_63x_pos8T_LM_AFFINE_4_EM_FOV_20nm-composite_new.tif` (3,157,698,388 B), label as second url | ImageJ 1.53f, big-endian, uncompressed uint8 palette pages, **1215 pages**, `ZCYX` (243, 5, 1750, 1485); 50 px/`\u00B5m`, spacing 0.019958677685950412 | `channel: 2`, `z_shift: 0` → `zyx` (242, 1750, 1485) uint8, raw planes 0..241, voxel 20 / 20 / 19.9587 nm (x / y / z) |
| `Labels_lysosomes_all5_10nm.tif` (5,019,102,268 B), composite as second url | ImageJ 1.53f, big-endian, uncompressed uint8, **one IFD** for `images=483`, `ZYX` (483, 3500, 2969), data from byte 7768; 100 px/`micron`, spacing 0.009989648033126294 | `z_shift: 0` → `zyx` (242, 1750, 1485) uint8, stored planes 0, 2, .. 482, same voxel |

Raw plane 242, the last, is in neither array: its label plane would be stored plane 484 of 0..482.

### Where the label lies in the raw (measured; no file states it)

The headers hint at it: 243 x 19.9587 nm = 4.850 µm of raw against 483 x 9.98965 nm = 4.825 µm of label, 25 nm
less, as if both were scaled from a finer stack of which the label lacks a few planes. Which end lacks them was
measured on the pixels. All of stored label planes 0..209 were read, with EM channel 2 of raw planes 0..111 over
the same field. Ids lie on stored planes 57..187 only (id 1: 57..137, id 2: 59..144, id 3: 67..139, id 4:
76..122, id 5: 61..187; planes 0..56, 188..209 and 482 are empty; 210..481 were not
read here, the record and the issue's report found the ones they read empty), raw planes 28..93. (The issue's report gave
107..201; the planes say otherwise.) The lysosomes are dark in the EM, so the measure is the mean of channel 2
inside an id minus the mean in a ring 4 raw pixels wide around it, pooled over the planes; more negative is a
better fit. The label is taken at `[::2, ::2]`, as the snippet presents it.

**z**: raw plane `r` against stored label plane `2r + t` (what `z_shift: t` presents), 156,000 label pixels
on 65 or 66 planes for each `t`:

| t | -6 | -4 | -3 | -2 | -1 | **0** | +1 | +2 | +3 | +4 | +6 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| all ids | -35.98 | -41.91 | -44.99 | -48.11 | -50.30 | **-50.88** | -50.02 | -47.29 | -44.52 | -40.97 | -35.26 |
| id 1 | -36.55 | -43.00 | -46.57 | -50.46 | -53.42 | **-54.64** | -54.44 | -51.49 | -48.93 | -44.83 | -38.41 |
| id 2 | -40.68 | -45.62 | -48.25 | -50.55 | -52.30 | **-52.63** | -51.88 | -49.63 | -47.57 | -44.56 | -39.99 |
| id 3 | -34.75 | -40.86 | -43.86 | -47.03 | -49.10 | **-49.54** | -48.55 | -45.73 | -42.60 | -38.92 | -32.57 |
| id 4 | -11.90 | -15.71 | -17.65 | -19.81 | -21.17 | **-21.76** | -21.32 | -19.89 | -18.62 | -16.68 | -13.95 |
| id 5 | -35.70 | -42.12 | -45.51 | -48.72 | -51.02 | **-51.48** | -50.35 | -47.41 | -44.30 | -40.67 | -34.88 |

All five ids are darkest at `t` = 0 and fall off to both sides. One raw plane off (`t` -2 or +2, which is
`z_shift` -2 with raw planes 1..242, or the label a plane late) is 2.8 and 3.6 worse over all ids and worse for
each id: the measurement tells origins one raw plane apart. One label plane off (`t` -1, +1) is 0.6 and 0.9
worse, and worse for each id by 0.2 to 1.2: the same sign five times, but small, so half a raw plane is at the
edge of what this resolves. A parabola through -1, 0, +1 has its lowest point at `t` = -0.1. Using every stored
plane instead (plane `s` against raw plane `floor((s + d) / 2)`) gives -48.66, -50.45, -50.59, -49.21 for `d` =
-1, 0, 1, 2, lowest near 0.6: the label's first plane starts about half a label plane (some 6 nm) after the
raw's first, so stored plane `2r` is the label plane nearest the middle of raw plane `r`. Hence `z_shift: 0`:
raw planes 0..241 take stored planes 0, 2, .. 482, and nearly all of the 25 nm the label lacks are at the last end,
where raw plane 242 is dropped.

**y/x** at `z_shift` 0, the label moved by whole raw pixels (rows `dy`, columns `dx`), all ids:

| dy \ dx | -2 | -1 | 0 | +1 | +2 |
|---|---|---|---|---|---|
| -2 | -35.48 | -40.13 | -42.38 | -40.63 | -36.10 |
| -1 | -39.26 | -45.77 | -48.99 | -46.28 | -39.86 |
| 0 | -40.35 | -47.43 | **-50.88** | -47.74 | -40.67 |
| +1 | -37.81 | -43.52 | -46.13 | -43.60 | -37.78 |
| +2 | -33.17 | -36.84 | -38.39 | -36.74 | -32.87 |

No shift is best by 1.9 to 4.8 against one raw pixel off; ids 1, 2, 3 and 5 are each best at (0, 0), id 4, the
smallest, at one column on by 0.07 (-21.83 against -21.76). The two pictures share their corner to within a raw
pixel; which of the 2 x 2 label pixels a raw pixel takes is below what was measured.

### What else was checked on the real files, through the harness's loader and `io`

- **`harness smoke` of the example binding**: ok, raw `[242, 1750, 1485]`, label `[242, 1750, 1485]`, no
  warnings, no errors, 5,678,932 B fetched.
- **The reads are the files' bytes.** Array planes 58, 60, 62 and 241 read whole through both arrays: the label
  equals `stored[::2, ::2]` of the 3500 x 2969 plane read directly at byte `7768 + 2z * 3500 * 2969`, the raw the
  1750 x 1485 bytes at the data offset of page `5z + 2`. Planes 58, 60 and 62 hold ids 1 to 5 (62: no id 4), 241
  none. A 256 x 256 box four planes deep and reversed, stepped regions of both arrays equal the same cuts.
- **`harness crop --n 4 --seed 0`**: 4 crops on array plane 58, 110,536,532 B fetched, 28 draws rejected as
  unlabelled, no warnings or errors. Crops 0 and 2 hold ids 4 (80 pixels) and 2 (821 pixels); in `harness
  preview` the outline of id 2 runs round a dark body of the EM, cut by the box's edge. Crops 1 and 3 hold no
  label. `harness verify` finds one thing on each crop, `crop.json has no licence`: the issue's record block
  carries none, which is not this snippet's to give.
- **The other composite and the other shifts**, headers only: the label on the THINPLATE composite opens alike
  (242 x 1750 x 1485); `z_shift` -3 to 1 give the planes the list above states, raw and label of one shape each.
- **Refusals**: without `z_shift` (the list above, from either source), without `channel` and with `channel: 9`
  (the channel list), `z_shift: 500` (leaves no plane), `channel` on the label, `z_shift` with one url.

Not from real data, on files written for the purpose and served by the harness's range server (29 tests, kept
out of the repository because a snippet's pull request adds its directory only): one-IFD stacks and hyperstacks
written as ImageJ does (big- and little-endian, uint8 and uint16, units `micron` and `\u00B5m`), stacks with a
page per plane (one strip, several strips, LZW), stored and deflated zip members. The example's case in small
(13 label planes under 8 raw planes at k 2) for `z_shift` -9 to 4: label and raw have one shape, label voxel
(z, y, x) is stored voxel ((r0 + z) * 2 + z_shift, 2y, 2x) row by row, and 31 regions each (ints, negative
ints, stepped, reversed, empty and overlong slices, 20 at random) equal the same cut of the arrays written.
Also: plane counts that divide, round up and round down with the default shift, k of 1 to 4, the
same voxel in both files, single planes, a 64 x 64 patch of a 4 MiB label plane fetching at most two 1 MiB
blocks, and each refusal above with its message.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
