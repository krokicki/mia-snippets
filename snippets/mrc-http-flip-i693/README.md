# mrc-http-flip-i693

Reads one MRC/REC volume (MRC2014) over range requests through `io.open`; works for any URL `io` can open
(https, `s3://` public buckets). Exactly one URL per array. It is `mrc-http-label-values-i406` with one param
added, and supersedes it: without `flip` it reads every file exactly as that snippet does (`mode0`, `min_id` and
`mask_values` included).

- `flip` names the axes, of `z`, `y` and `x`, along which index `i` reads the stored `n-1-i`.

## What mrc-http-label-values-i406 could not read

A volume that is stored mirrored against the volume it is paired with, where both headers state the same grid.

The CZ cryoET Data Portal's dataset 10010 (`czcdp-10010-mef-organellar-membranes-cryoet`) has one tomogram per
run and up to three membrane masks on the tomogram's grid. For run TF5 the four headers agree in everything
that places a voxel: 960 x 928 x 120, cell 12864 x 12435.2 x 1608 Å, `nxstart/nystart/nzstart` 0, origin 0,
`mapc/mapr/maps` 1 2 3. The masks' rows are nevertheless in the opposite order to the tomogram's: row `y` of a
mask belongs on row `927 - y` of the tomogram. Read as stored, each label lay at the mirror row of its membrane.
The crop judge saw this as membranes without a label and arcs of the same curvature drawn where the raw shows
nothing, "shifted or flipped downward" by an amount that differs from crop to crop (the displacement is
`927 - 2y`, zero on the middle row only).

The file is read correctly, byte for byte; which way a volume's rows run against another file is not in the
file, so it is the binding's choice, and it needs a param to make it.

What was measured (whole volumes, downloaded once for this):

| run | mask | as stored | `flip: y` | best other mirroring |
|---|---|---|---|---|
| TF5 (13.4 Å, 120 x 928 x 960) | outer membrane | -0.03 | **-2.10** | -0.40 (z and y) |
| TF5 | inner membrane | -0.12 | **-1.94** | -0.33 (z and y) |
| TF5 | ER membrane | +0.01 | **-2.04** | -0.17 (z and y) |
| UF5 (28.4 Å, 250 x 464 x 480) | outer membrane | +0.02 | **-1.72** | -0.01 (y and x) |
| UF5 | inner membrane | -0.03 | **-1.50** | -0.04 (z and y) |

The number is the tomogram's local contrast under the mask, in standard deviations of the whole volume: the
mean over a small window minus the mean over a large one (5 and 41 px for TF5, 3 and 21 px for UF5), averaged
over the mask's voxels. The other mirrorings are the six of z, y and x for TF5, and x, z, y with x and z
with y for UF5. A membrane is darker than its surroundings in these tomograms, so a mask that lies on
its membranes scores well below zero and a mask that lies anywhere else scores about zero. With `y` reversed, no
further shift of up to 3 planes or 4 pixels scores better than none on TF5 (-2.012 at no shift, -1.97 one plane
off, -1.92 one row off), so it is a pure reversal of the rows. Both runs that were looked at need it, and they
differ in voxel size and shape, so it is taken to be the dataset's convention; the binding binds TF5 only.

The portal's OME-Zarr copies hold the same voxels in the same order as the MRC files (chunk `0/0/1/1` of
`TF5.zarr` and of the outer membrane mask's zarr equal the MRC rows as stored), so the reversal is in the
deposited data, not in how MRC is read.

## What it reads

- **Header.** The 1024-byte header is parsed by the snippet: `nx, ny, nz`, `mode`, `mx, my, mz`, cell
  dimensions, `mapc/mapr/maps`, `dmin/dmax`, `nsymbt`, `imodStamp`/`imodFlags` (bytes 152 and 156), and `MACHST`
  for byte order (`0x11` big-endian, else little). Data starts at `1024 + nsymbt`.
- **Modes.** 1 → int16, 2 → float32, 6 → uint16, 12 → float16; mode 0 follows the IMOD stamp (uint8 0..255) and
  is int8 without it, or uint8 with `mode0: uint8`. Anything else is refused.
- **Axes and access.** `zyx`, `access: chunk`. `read({"z": k, "y": slice, "x": slice})` fetches rows
  `y0..y1` of plane `k` as one byte range (whole rows, since rows are contiguous) and slices `x` locally.
  Reads go through `io`'s 1 MiB block cache. A `z` slice reads plane by plane.
- **Flip.** With `flip`, the plane and the rows asked for are translated to the stored ones before anything is
  fetched (`k → nz-1-k`, rows `y0..y1 → ny-y1..ny-y0`), and `x` is reversed in the rows read. A flipped read
  costs the bytes of the mirrored box of the stored file, no more. `shape`, `dtype` and `voxel_size_nm` do not
  change.
- **Voxel size.** cell (Å) / `m` (`n` when `m` is 0), converted to nm; `None` when a cell dimension is 0.

| params | returned | dtype |
|---|---|---|
| none | the stored values | as stored |
| `flip: y` | the stored values, row `i` from the stored row `ny-1-i` | as stored |
| `min_id: N` | stored value where it is N or more, 0 elsewhere | as stored |
| `mask_values: [a, b]` | 1 where the stored value is a or b, 0 elsewhere | uint8 |

`flip` combines with the other three params; it moves voxels and they choose values.

## Params

- `flip` (optional, a string of the letters `z`, `y`, `x`, each at most once: `y`, `zy`, …). Along each named
  axis, index `i` reads the stored `n-1-i`. Set it on the array that is to follow the other one, a label for
  its raw as a rule, and not on both.

  How it is chosen. No header states it and no tool reads it from the file, so it is set on evidence only:

  1. A finding about crops made without it: labels with the shape of the structures in the raw but not on
     them, displaced along one axis by an amount that changes from crop to crop. A mirrored label is displaced
     by `n - 1 - 2i` at index `i`: nothing on the volume's middle row, the most at its edges, and to opposite
     sides in the two halves. A constant displacement is a shift, which this param does not make.
  2. The measurement above, made on what the two arrays return: read a few planes of the raw and of the label
     as stored, and compare the raw's values under the label for the label as it is and reversed along each
     axis. One reading stands out when the label marks structures that are darker or brighter than their
     surroundings (here -2.0 against -0.1 or less for the other seven).
  3. The overlays of `harness crop` and `harness preview` with the chosen value: the outlines lie on the
     structures.

  Any other value is refused when the array is opened, with the axes the array has:

  ```
  ValueError: flip must name axes of the array, letters of 'zyx' with each at most once ('y', 'zy', ...: along
  each, index i reads the stored n-1-i), or be absent for the stored order; got 'c'
  ```
- `min_id` (optional, a whole number of at least 1). For a label whose object ids start above its other
  values: the smallest stored value that is an object id; a voxel holding less is returned as 0, the ids are
  not renumbered. From the record's classes (`technical.arrays[].classes`) or the dataset's description of its
  label files. Bind it with `segmentation_type: instance`.
- `mask_values` (optional, a list of whole numbers; one value may be given without the brackets). The stored
  values that together make one binary label. The array is then uint8, 1 on those values and 0 elsewhere. From
  the record's classes; when the record does not give the values, bind `mask_values: []`: the open is refused
  with the file's values, and the value is chosen from those.
- `mode0` (optional; the only value is `uint8`). For a mode 0 file without the IMOD stamp whose bytes are
  unsigned 8-bit values; set only on evidence that the int8 reading wraps (the record's dtype uint8 with a value
  range above 127, or a histogram that is continuous across 127/128 as unsigned and split as signed).

`min_id` and `mask_values` are two readings of one file and are refused together. Each param needs a reason in
the binding.

### What is refused, and what the error lists

No tool has to describe the file for these params: an error states what the file offers.

- A `flip` that is not letters of `zyx`, each at most once (an empty string included): refused with the axes.
- A `min_id` or `mask_values` the file's dtype cannot hold, an empty `mask_values`, a float mode (2, 12) with
  either, and a selection that fits nothing in the file are refused when the array is opened. The error gives
  the header's `dmin`/`dmax` and the values counted on 5 planes spread through z (the central 1024 rows of each,
  all of x; the planes are named by their stored index, whatever `flip` says). On TF5's inner membrane mask,
  bound with `mask_values: []`:

  ```
  ValueError: mask_values: [] names no value; choose from the file's values. The header states dmin 0, dmax 1.
  Values on stored planes z = 12, 36, 60, 84, 108 of 120: 0 (4436146 voxels), 1 (18254 voxels)
  ```
- "Fits nothing" is decided by the header and then checked: when `dmin <= dmax` and the selection lies outside
  that range, the 5 planes are read, and the open is refused when they hold none of the selected values and
  nothing outside the header's range either. A header range the planes contradict is stale and refuses nothing.

## Known limits

- `flip` reverses axes; it does not shift, transpose or rescale. A label on another grid, or one that is offset
  by a constant, needs another snippet.
- The snippet cannot tell that a file needs `flip`: it opens one file and has nothing to compare it with. A
  binding without it reads the stored order, as every MRC snippet before this one does.
- For this dataset the flip was measured on runs TF5 and UF5 of 32. A run whose masks were stored the other
  way would show the finding above again; nothing in the files says which way a run's are.
- A value inside the header's range that the file does not hold is not found at open (`mask_values: [7]` gives
  an all-zero mask), and the listing counts 5 planes, not the volume.
- The selections are by value only: no range with an upper end, no renumbering, no merging of ids into classes.
- Float modes take no selection. A float volume of label ids is read as stored (floats), which the harness
  refuses as a label.
- Only `mapc/mapr/maps = 1 2 3` (x fastest); other axis orders are refused.
- Mode 0 stored as `value - 128` without the IMOD stamp reads as the stored int8; `mode0: uint8` is the
  binding's claim; mode 101 and the complex modes are refused.
- Extended headers (FEI, SERI, …) are skipped, not parsed. Byte order comes only from `MACHST`.

## Example

`examples/czcdp-10010-mef-organellar-membranes-cryoet.yaml`: run TF5's tomogram
(`Tomograms/100/TF5.mrc`, float32, 120 x 928 x 960 at 1.34 nm) read as stored, with its three membrane masks
(`Annotations/100`, `101`, `102`, int8 0/1 on the same grid), each with `flip: y`, as binary labels.

What was measured:

- `harness smoke`: ok, raw and the three labels 120 x 928 x 960, no warnings, 4.2 MB fetched.
- The reads against numpy on local copies of TF5's tomogram and inner membrane mask, loaded through the
  harness's loader: 256 regions (boxes at the volume's corners, whole planes, single rows and columns, negative
  indices, z ranges, stepped and reversed slices, an empty slice, random 64 px boxes) for no flip and for
  `y`, `x`, `z`, `zy`, `yx`, `xz`, `zyx`, each equal to the same region of the stored array reversed along the
  named axes; without `flip`, equal to what `mrc-http-label-values-i406` returns. `flip: y` with
  `mask_values: [1]` and `flip: zx` with `min_id: 1` equal the selection of the reversed array.
- `harness crop --n 6 --seed 7` with this binding and with the rejected one (the same six boxes), then `harness preview`. With `flip: y` the outlines lie on the membranes: on the crop at
  z 41, y 163, x 628 the ER outlines follow the round vesicle profiles and the outer and inner membrane a
  mitochondrion's double line; at z 57, y 254, x 403 the outer and inner membrane outlines run together along
  the mitochondrion's edge with the cristae outlined inside it. With the rejected binding the same crops show
  those membranes bare and outlines over areas without any.
- `harness verify` on those crops reports one error per crop, `crop.json has no licence`: the record block the
  issue carries has no licence field. It reports nothing else.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
