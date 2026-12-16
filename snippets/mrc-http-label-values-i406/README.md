# mrc-http-label-values-i406

Reads one MRC/REC volume (MRC2014) over range requests through `io.open`; works for any URL `io` can open
(https, `s3://` public buckets). Exactly one URL per array. It is `mrc-http-3` with two params added, and
supersedes it: without them it reads every file exactly as `mrc-http-3` does (`mode0` included). The two params
choose which stored values of an integer label volume make the label:

- `min_id` keeps the object ids and returns everything below them as 0;
- `mask_values` returns one class as a 0/1 mask.

## What mrc-http-3 could not read

A label volume that keeps several things in one array. `annotation/spray_ctrl_N/labels-16bit.mrc` of
`empiar-12195-cryovesnet-synaptic-vesicles` (mode 1, int16) holds, by the record and by the EMPIAR entry:

| stored value | meaning |
|---|---|
| 0 | outside the segmentation region |
| 1 | background of the segmentation region |
| 2 | active zone |
| 10 and up | synaptic vesicles, one integer each |

`mrc-http-3` returns the stored values and has no param for them, so the vesicle instance label came out with
two more objects, the background (1) and the active zone (2): `harness describe` gave `id_min` 1 on every
non-empty plane and 7.5-16.1 % of spray_ctrl_1's voxels labelled. The file is read correctly; what a label is
made of is the binding's choice, and it needs a param to make it.

## What it reads

- **Header.** The 1024-byte header is parsed by the snippet: `nx, ny, nz`, `mode`, `mx, my, mz`, cell
  dimensions, `mapc/mapr/maps`, `dmin/dmax`, `nsymbt`, `imodStamp`/`imodFlags` (bytes 152 and 156), and `MACHST`
  for byte order (`0x11` big-endian, else little). Data starts at `1024 + nsymbt`.
- **Modes.** 1 → int16, 2 → float32, 6 → uint16, 12 → float16; mode 0 follows the IMOD stamp (uint8 0..255) and
  is int8 without it, or uint8 with `mode0: uint8`, as in `mrc-http-3` (its README has the table). Anything else
  is refused.
- **Axes and access.** `zyx`, `access: chunk`. `read({"z": k, "y": slice, "x": slice})` fetches rows
  `y0..y1` of plane `k` as one byte range (whole rows, since rows are contiguous) and slices `x` locally.
  Reads go through `io`'s 1 MiB block cache. A `z` slice reads plane by plane. A selection is applied to the
  rows read; it costs no bytes.
- **Voxel size.** cell (Å) / `m` (`n` when `m` is 0), converted to nm; `None` when a cell dimension is 0.

| params | returned | dtype |
|---|---|---|
| none | the stored values | as stored |
| `min_id: N` | stored value where it is N or more, 0 elsewhere | as stored |
| `mask_values: [a, b]` | 1 where the stored value is a or b, 0 elsewhere | uint8 |

## Params

- `min_id` (optional, a whole number of at least 1). For a label whose object ids start above its other
  values. It is the smallest stored value that is an object id; a voxel holding less is returned as 0, the ids
  are not renumbered.

  How it is chosen: from the record's classes (`technical.arrays[].classes` of the label: here
  `10+: synaptic vesicle (one integer per vesicle)`, so `min_id: 10`) or the dataset's description of its
  label files. Bind it with `segmentation_type: instance`.
- `mask_values` (optional, a list of whole numbers; one value may be given without the brackets). The stored
  values that together make one binary label, e.g. `[2]` for the active zone. The array is then uint8, 1 on
  those values and 0 elsewhere; `harness smoke` notes the dtype against the record's as a warning. One label
  entry per class, each with its own `label_key` and `segmentation_type: binary`, all with the same url.

  How it is chosen: from the record's classes, as above. When the record does not give the values, bind
  `mask_values: []`: the open is refused with the file's values (below), and the value is chosen from those.
- `mode0` (optional; the only value is `uint8`): as in `mrc-http-3`. For a mode 0 file without the IMOD stamp
  whose bytes are unsigned 8-bit values; set only on the evidence that README names.

`min_id` and `mask_values` are two readings of one file and are refused together. Both compare with the values
the snippet returns without them (for mode 0, after the IMOD stamp or `mode0` has decided how the bytes read).
Each needs a reason in the binding.

### What is refused, and what the error lists

No tool has to describe the file for these params: an error states what the file offers.

- A value the file's dtype cannot hold (`min_id: 40000` on int16), an empty `mask_values`, a float mode
  (2, 12) with either param, and a selection that fits nothing in the file are refused when the array is opened.
- The error gives the header's `dmin`/`dmax` and the values counted on 5 planes spread through z (the central
  1024 rows of each, all of x): the 12 smallest values with their voxel counts, then how many more there are
  and their range. On spray_ctrl_1's label volume, bound with `min_id: 500`:

  ```
  ValueError: min_id: 500 selects nothing in this file; choose from its values. The header states dmin 0,
  dmax 232. Values on planes z = 22, 66, 110, 154, 198 of 220: 0 (1386282 voxels), 1 (158744 voxels),
  2 (1379 voxels), 3 (21516 voxels), 10 (400 voxels), 11 (510 voxels), 12 (316 voxels), 13 (201 voxels),
  14 (334 voxels), 15 (192 voxels), 16 (300 voxels), 17 (122 voxels), and 73 more values from 18 to 230
  (16164 voxels)
  ```

  That error cost 10 MiB. An open that is not refused reads the header only.
- "Fits nothing" is decided by the header and then checked: when `dmin <= dmax` and the selection lies outside
  that range (`min_id` above `dmax`, every one of `mask_values` outside it), the 5 planes are read, and the
  open is refused when they hold none of the selected values and nothing outside the header's range either.
  A header range the planes contradict is stale and refuses nothing.

## Known limits

- A value inside the header's range that the file does not hold is not found at open: `mask_values: [7]` on
  the file above gives an all-zero mask. It cannot be refused without reading the volume, and a class that one
  volume of a dataset lacks is a legitimate empty mask (spray_ctrl_4 has no value 3 where the other eight do).
  `harness describe --binding` shows `fraction_nonzero` 0 on every plane; the listing from `mask_values: []`
  shows what there is.
- The listing counts 5 planes, not the volume: a value that is only on other planes is missing from it (on
  spray_ctrl_1 it shows 81 of the 223 vesicle ids).
- The selections are by value only: no range with an upper end, no renumbering, no merging of ids into classes.
  `min_id` keeps every value from it up to the dtype's maximum.
- Float modes take no selection. A float volume of label ids is read as stored (floats), which the harness
  refuses as a label.
- Only `mapc/mapr/maps = 1 2 3` (x fastest); other axis orders are refused.
- The limits of `mrc-http-3` for mode 0 stand: `value - 128` storage without the IMOD stamp reads as the stored
  int8; `mode0: uint8` is the binding's claim; mode 101 and the complex modes are refused.
- Extended headers (FEI, SERI, …) are skipped, not parsed. Byte order comes only from `MACHST`.

## Example

`examples/empiar-12195-cryovesnet-synaptic-vesicles.yaml`: the nine NAD-filtered tomograms
`processed/spray_ctrl_N/spray_ctrl_N.processed.rec.nad` (MRC mode 1 despite the extension, 164-252 sections of
498-684 x 579-684, 2.13-2.25 nm), each with two labels read from `annotation/spray_ctrl_N/labels-16bit.mrc` on
the same grid: `manual_gt-vesicle-instance` with `min_id: 10` and `manual_gt-active_zone-semantic` (binary) with
`mask_values: [2]`.

What was measured:

- `harness smoke`: ok, each raw and its two labels of one shape, 18.9 MB fetched; the nine warnings are the
  uint8 dtype of the masks against the record's int16.
- `harness describe --binding`, 5 planes of each label. Vesicle label: `id_min` 10 or more and one 4-connected
  component per id on every non-empty plane of all nine volumes; on spray_ctrl_1 (z 22, 66, 110, 154, 198)
  0.2-1.8 % nonzero, 4-28 ids, against 7.5-16.1 % and `id_min` 1 when read as stored. Active zone: one component,
  0.07-0.2 % of the planes that hold it, and none on the first and last measured plane of any volume.
- On those five planes of spray_ctrl_1 the two selections equal `where(stored >= 10, stored, 0)` and
  `stored == 2` of the values `mrc-http-3` returns, voxel for voxel; without params the two snippets returned
  equal rows of spray_ctrl_1's raw and label volume and of `mrc-http-3`'s own example
  (`empiar-10070-muscle-mitochondria-fib-sem`, `mode0: uint8`).
- `harness crop --n 4`: 4 crops written (2 placed on an annotation), none rejected on content. In the overlay
  of the crop from spray_ctrl_1 (z 132) the vesicle outlines lie on the vesicles and the active zone on the
  membrane beside them, with no region outline around them.
- The stored values, counted on every 8th plane of each label volume:

  | volume | shape (z, y, x) | value 1 | value 2 | value 3 | vesicle ids |
  |---|---|---|---|---|---|
  | spray_ctrl_1 | 220, 548, 579 | 819158 | 5936 | 110749 | 223 (10..232) |
  | spray_ctrl_2 | 164, 680, 679 | 274335 | 1904 | 2694 | 105 (10..114) |
  | spray_ctrl_3 | 216, 498, 584 | 594588 | 2971 | 2075 | 128 (10..137) |
  | spray_ctrl_4 | 200, 684, 684 | 377819 | 1891 | 0 | 144 (10..153) |
  | spray_ctrl_5 | 202, 684, 684 | 647196 | 6364 | 13121 | 214 (10..223) |
  | spray_ctrl_6 | 252, 684, 684 | 490976 | 2939 | 41827 | 104 (10..113) |
  | spray_ctrl_7 | 249, 684, 684 | 594654 | 1443 | 9965 | 184 (10..193) |
  | spray_ctrl_8 | 190, 684, 684 | 411684 | 5357 | 8564 | 132 (10..141) |
  | spray_ctrl_9 | 208, 684, 684 | 420058 | 3483 | 7430 | 135 (10..144) |

  No value is negative and none lies between 4 and 9. Each header's `dmax` is the largest id counted in its
  volume.

**Value 3 is in eight of the nine volumes and is named nowhere**: not in the record's classes and not in the
EMPIAR entry, which lists 0, 1, 2 and "10-maximum". The binding binds it to nothing (`min_id: 10` returns it as
0). Should the depositors say what it is, it is one more label entry with `mask_values: [3]`.

`annotation/spray_ctrl_N/cell_outline.mod`, the IMOD model beside each label volume, is not read by this
snippet.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
