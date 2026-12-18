# mrc-http-float-ids-i778

Reads one MRC/REC volume (MRC2014) over range requests through `io.open`; works for any URL `io` can open
(https, `s3://` public buckets). Exactly one URL per array. It is `mrc-http-flip-i693` with a label volume of a
float mode added, and supersedes it: an integer-mode file, and a float file bound without the label params, are
read exactly as that snippet reads them (`mode0`, `flip`, `min_id` and `mask_values` included).

- `float_ids: int32` returns a float file's whole-number values as int32 ids;
- `min_id` and `mask_values` now take a float file too, and read it as ids themselves.

## What mrc-http-flip-i693 could not read

A label volume that stores its class ids as floats. `Voxel_segmentations/*.labels.mrc` of
`empiar-13056-membrane-cryoet-mef` are MRC mode 2 (float32) on the grid of their tomogram (512 x 720 x 250,
13.3 Å), and every voxel holds 0.0, 1.0, 2.0 or 3.0. `mrc-http-flip-i693` returns a float file as stored, which
`harness smoke` refuses as a label (`label 0: dtype float32 is not an integer type`, SPEC §2), and it refuses
`min_id` and `mask_values` on a float mode. The file is read correctly, byte for byte; that its floats are ids
is not in the header (mode 2 is also the tomogram's mode), so it is the binding's choice, and it needs a param
to make it.

## What it reads

- **Header.** The 1024-byte header is parsed by the snippet: `nx, ny, nz`, `mode`, `mx, my, mz`, cell
  dimensions, `mapc/mapr/maps`, `dmin/dmax`, `nsymbt`, `imodStamp`/`imodFlags` (bytes 152 and 156), and `MACHST`
  for byte order (`0x11` big-endian, else little). Data starts at `1024 + nsymbt`.
- **Modes.** 1 → int16, 2 → float32, 6 → uint16, 12 → float16; mode 0 follows the IMOD stamp (uint8 0..255) and
  is int8 without it, or uint8 with `mode0: uint8`. Anything else is refused.
- **Axes and access.** `zyx`, `access: chunk`. `read({"z": k, "y": slice, "x": slice})` fetches rows
  `y0..y1` of plane `k` as one byte range (whole rows, since rows are contiguous) and slices `x` locally.
  Reads go through `io`'s 1 MiB block cache. A `z` slice reads plane by plane.
- **Float ids.** When the binding reads a float file as ids (`float_ids`, `min_id` or `mask_values`), every
  value of the rows a read returns is checked, across all of x whatever the x slice: it must be a whole number
  that the float type counts exactly, within ±16777216 (2^24) for float32 and ±2048 (2^11) for float16. NaN, an
  infinity, a fraction or a larger value refuses the read. The check costs no bytes, and an open reads the
  header only, so a file that is not a label is refused at its first read, not at its open.
- **Flip.** With `flip`, the plane and the rows asked for are translated to the stored ones before anything is
  fetched, and `x` is reversed in the rows read, as in `mrc-http-flip-i693`.
- **Voxel size.** cell (Å) / `m` (`n` when `m` is 0), converted to nm; `None` when a cell dimension is 0.

| file | params | returned | dtype |
|---|---|---|---|
| any | none | the stored values | as stored |
| float | `float_ids: int32` | the stored values, checked whole | int32 |
| integer | `min_id: N` | stored value where it is N or more, 0 elsewhere | as stored |
| float | `min_id: N` | the same, checked whole | int32 |
| any | `mask_values: [a, b]` | 1 where the stored value is a or b, 0 elsewhere (a float file checked whole) | uint8 |
| any | `flip: y` with any of the above | the same, row `i` from the stored row `ny-1-i` | the same |

## Params

No param needs `harness describe`: each is chosen from the record, or from an error of this snippet that lists
what the file holds.

- `float_ids` (optional; the only value is `int32`). For a label volume of a float mode whose values are
  whole numbers. Every stored value is returned as int32: a semantic label of several classes, or instance ids.

  How it is chosen: the record describes a label array (`role: label`) of `dtype: float32` (or float16) with an
  `encoding` of ids, or `harness smoke` refused the label with `dtype float32 is not an integer type`. To see
  that the floats are ids, and which, bind `mask_values: []` once: the open is refused with the file's values
  (below), or with the statement that they are not whole numbers. Refused on an integer mode, whose values need
  no such reading. Not needed beside `min_id` or `mask_values`; given beside one of them, that selection is
  what is returned.
- `mask_values` (optional, a list of whole numbers; one value may be given without the brackets). The stored
  values that together make one binary label, e.g. `[2]`. The array is then uint8, 1 on those values and 0
  elsewhere. One label entry per class, each with its own `label_key` and `segmentation_type: binary`, all with
  the same url. From the record's classes; when the record does not give the values, bind `mask_values: []`
  and choose from the values the error lists.
- `min_id` (optional, a whole number of at least 1). For a label whose object ids start above its other
  values: the smallest stored value that is an object id; a voxel holding less is returned as 0, the ids are
  not renumbered. From the record's classes or the dataset's description of its label files. Bind it with
  `segmentation_type: instance`.
- `flip` (optional, a string of the letters `z`, `y`, `x`, each at most once). Along each named axis, index `i`
  reads the stored `n-1-i`. Set on evidence only, as in `mrc-http-flip-i693`: a finding that labels lie at the
  mirror position of their structures, or the measurement under "Example" below (the raw's local contrast under
  the label for each mirroring). These files do not need it.
- `mode0` (optional; the only value is `uint8`). For a mode 0 file without the IMOD stamp whose bytes are
  unsigned 8-bit values; set only on evidence that the int8 reading wraps.

`min_id` and `mask_values` are two readings of one file and are refused together. Each param needs a reason in
the binding.

### What is refused, and what the error lists

- An empty `mask_values`, a `min_id` or `mask_values` the file's type cannot hold (for a float mode: outside the
  whole numbers it counts exactly) and a selection that fits nothing in the file are refused when the array is
  opened. The error gives the header's `dmin`/`dmax` and the values counted on 5 planes spread through z (the
  central 1024 rows of each, all of x; planes named by their stored index). On
  `MIM019_2_lam1_ts_002_Mito_ER.labels.mrc`, bound with `mask_values: []`:

  ```
  ValueError: mask_values: [] names no value; choose from the file's values. The header states dmin 0, dmax 3.
  Values on stored planes z = 25, 75, 125, 175, 225 of 250: 0 (1804423 voxels), 1 (8899 voxels),
  2 (14792 voxels), 3 (15086 voxels)
  ```

  and on the tomogram `MIM019_2_lam1_ts_002.mrc_13.30Apx.mrc`, bound the same way:

  ```
  ValueError: mask_values: [] names no value; choose from the file's values. The header states dmin -0.322763,
  dmax 0.159684. Values on stored planes z = 25, 75, 125, 175, 225 of 250: 1820588 distinct values from
  -0.146572 to 0.129715, 1820588 of them not whole numbers (e.g. -0.146572): the file holds no label ids
  ```
- "Fits nothing" is decided by the header and then checked, as before: when `dmin <= dmax` and the selection
  lies outside that range, the 5 planes are read, and the open is refused when they hold none of the selected
  values and nothing outside the header's range either (`mask_values: [7]` on the label above is refused with
  the same listing).
- A float file read as ids that holds anything but whole numbers is refused by the read that meets one. The
  tomogram above bound with `float_ids: int32`, at smoke's first patch:

  ```
  ValueError: float_ids reads this MRC mode 2 (float32) file as whole-number label ids, but it holds values
  that are not: 0.000790825 at stored plane z = 125, row 300, column 0, and 131072 of the 131072 values of
  this read in all (a whole number within +-16777216 is an id). A file of measured values is not a label: read
  it without float_ids, min_id and mask_values, and its floats are returned as stored
  ```
- `float_ids` on an integer mode, a `float_ids` other than `int32`, a `flip` that is not letters of `zyx`, and
  `mode0` on a file it does not fit are refused at the open with what is allowed.

## Known limits

- The whole-number check covers what is read, not the file. A float file whose values are whole on every row
  read and fractional elsewhere is not found out; no open can tell without reading the volume.
- A float file of whole numbers is not thereby a label: a tomogram scaled to whole counts and stored as floats
  passes the check. That the array is a label is the binding's claim, made from the record.
- Ids are returned as int32 whatever their range, and only within what the float type counts exactly.
- A value inside the header's range that the file does not hold is not found at open (`mask_values: [7]` where
  `dmax` is 9 gives an all-zero mask), and the listing counts 5 planes, not the volume.
- The selections are by value only: no range with an upper end, no renumbering, no merging of ids into classes,
  and no merging of two files into one label (the `Mito1_ER` and `Mito2_ER` files of one tomogram are two label
  arrays).
- `flip` reverses axes; it does not shift, transpose or rescale. Only `mapc/mapr/maps = 1 2 3` (x fastest).
- Mode 0 stored as `value - 128` without the IMOD stamp reads as the stored int8; `mode0: uint8` is the
  binding's claim; mode 101 and the complex modes are refused.
- Extended headers (FEI, SERI, …) are skipped, not parsed. Byte order comes only from `MACHST`.

## Example

`examples/empiar-13056-membrane-cryoet-mef.yaml`: the 12 bin8 tomograms of mouse embryonic fibroblast lamellae
(`Tomogram_bin8/<tomo>.mrc_13.30Apx.mrc`, float32, 250 x 720 x 512 at 1.33 nm), read as stored, and the 24
files of `Voxel_segmentations/`, each a semantic label with `float_ids: int32` on its tomogram: `_Mito_ER` (or
`_Mito1_ER` and `_Mito2_ER` where two mitochondria were segmented apart) and, for 9 of the 12, `_otherOrg`.

What was measured:

- `harness smoke`: ok, the 12 raws and 24 labels all 250 x 720 x 512, 37.7 MB fetched, no errors. The 24
  warnings are the labels' dtype against the record's (`label 0: dtype int32 is not the record's ['float32']`).
- On `MIM019_2_lam1_ts_002` and its `_Mito_ER` volume, through the harness's loader (planes z = 75, 100, 125,
  150, 175 whole, a 256 px box and a box of two planes with stepped and reversed slices; 1916508 voxels):
  without params this snippet and `mrc-http-flip-i693` return equal float32 arrays of the tomogram and of the label;
  `float_ids: int32` returns int32 equal to the stored floats, and equal again when cast back to float32;
  `mask_values: [1]`, `[2]`, `[3]` and `[1, 2]` equal `stored == 1`, `== 2`, `== 3` and their union, uint8;
  `min_id: 2` equals `where(stored >= 2, stored, 0)`; `flip: y` returns the rows reversed. The five planes
  hold 0 (1794462 voxels), 1 (7495), 2 (14130) and 3 (27113); `_otherOrg` holds 0, 1 (3632) and 2 (22232)
  there.
- The labels lie on the tomogram as stored, so no `flip`. The tomogram's local contrast under the label (mean
  over 3 px minus mean over 21 px, in standard deviations of the five planes; a membrane is dark) is -0.48 for
  `_Mito_ER` as stored (-0.54, -0.48, -0.45 for values 1, 2, 3) and between -0.01 and +0.00 with y, x or both
  reversed; -0.46 for `_otherOrg` as stored, between -0.02 and +0.01 reversed. Of the shifts of up to 4 px in y
  and x, none does better than no shift by more than 0.003. The label headers carry the IMOD text label
  `clip: flipx`, a mirroring made before deposition; the deposited volumes are on the tomogram's grid. (The
  membrane masks of `mrc-http-flip-i693`'s dataset, of the same kind of sample, needed `flip: y`; these do
  not.) This was measured on one tomogram; the four crops below come from three others.
- `harness crop --n 4 --seed 7`: 4 crops written (2 placed on an annotation), none rejected on content, 8 draws
  without a label, 79.7 MB fetched. `harness preview`: in the crop of MIM019_2_lam6_ts_003 (z 82, y 81, x 150)
  the outlines follow the long paired membrane lines that cross the crop and two round profiles; in the crop
  of MIM019_2_lam4_ts_003 (z 63, y 460, x 201) they follow the stacked membranes at the crop's upper edge and
  one round profile, and the granular cytoplasm and the smooth area beside it carry none.
- `harness verify` on those crops reports one error per crop, `crop.json has no licence`: the record block the
  issue carries has no licence field. It reports nothing else.
- Synthetic files over the harness's range server (47 cases, not part of this directory): for modes 0, 1, 2, 6
  and 12 in both byte orders, with and without `flip`, `min_id`, `mask_values` and `mode0`, and with the IMOD
  stamp, the arrays equal those of `mrc-http-flip-i693` wherever that snippet reads the file; float32 and
  float16 label volumes equal numpy for `float_ids`, `mask_values`, `min_id` and `flip` over seven regions
  (negative indices, steps, reversed and empty slices); a 256 px patch of a float label is one range request
  and an open none beyond the header's; 0.5, NaN, both infinities, 2^24 + 2, -1e30 and 1.0000001 in one voxel
  are each refused by the read whose rows hold the voxel, with its stored plane, row and column, and not by
  reads of other rows.

### What the values are

No input names the classes (the record's `classes` is null and `readme.txt` lists tomograms only), so the
binding keeps the draft's placeholder keys and binds every file as one semantic label. What the files say:

- **`_Mito_ER`: 1 is the outer mitochondrial membrane, 2 the inner, 3 the ER.** The EMDB-SFF file beside each
  volume (`Triangulated_surface_mesh/<tomo>_mito1_ER.labels.hff`, HDF5) names three segments
  (`/segment_list/<n>/biological_annotation/name`): `…_IMM`, `…_OMM` and `…_ER`, described as inner and outer
  mitochondrial membrane and endoplasmic reticulum. Its segment numbers are not the stored values (IMM is
  segment 1 there). In the volume of MIM019_2_lam1_ts_002, on planes z = 75, 100, 125, 150, 175: 41 % of the
  voxels holding 2 have a voxel holding 1 on both sides of them along their row or their column, and no voxel
  holding 1 has a 2 on both sides, so 1 encloses 2; value 2 has about twice the voxels of value 1 (14130
  against 7495), as an inner membrane with cristae has. Value 3 is enclosed by neither and is the one name
  left. This was measured on one tomogram of twelve.
- **`_otherOrg`: 1 and 2 divide the ER.** On the same planes 25006 of its 25864 labelled voxels lie on voxels
  that `_Mito_ER` gives 3, and none on a 1 or a 2. The SFF files name `…_Smooth_ER` and `…_Ribo_ER` (rough ER).
  Which of 1 and 2 is which was not established: in MIM019_2_lam1_ts_002 value 2 has six times the voxels of
  value 1 and that tomogram's SFF file names `Ribo_ER` alone, which suggests 2 is the rough ER and no more.

A binding that wants one binary label per class binds the same url once per class, e.g. the outer membrane as
`params: {mask_values: [1]}` with `segmentation_type: binary`. Where a tomogram has `_Mito1_ER` and
`_Mito2_ER`, the two files give two arrays per class, which need two label keys.

The yeast label volumes (`data/yeast/Voxel_segmentations/`, 11 files) are not bound: the record's arrays
describe the MEF bin8 pairs, and ten of the yeast tomograms are in EMPIAR-12534 (`yeast_README.txt`).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
