# dragonfly-orsobject-roi-krokicki-337

Reads one region of interest saved by Dragonfly (Object Research Systems) as an `.ORSObject` file, over range
requests through `io.open`, as a `zyx` uint8 mask: 1 inside the ROI, 0 outside. Exactly one URL per array, a
plain file (https, `s3://`).

The format is not published. What follows was read out of the nine ROI files of figshare 24033777 (Dragonfly
2022.2.0.1399) and checked on all nine against the raw volume they were drawn on.

## The file

| bytes | content |
|---|---|
| 0–3 | `ORSD` |
| 4–11 | uint64 LE: offset of the XML document that ends the file |
| 12– | records, each a uint64 LE byte length followed by that many bytes. The XML says where each begins. The first is a UTF-16 key/value table (Dragonfly's registration steps and widget state), not read here |
| XML offset–end | `<XVision_Objects>` holding one object. For a ROI: `<CxvVolume_ROI>` |

The `<CxvVolume_ROI>` element gives everything but the voxels:

- `<orientationBox>`: per box direction 0, 1, 2 a `directionNSpacing` and a `directionNSize` in **metres** (their
  quotient is the number of voxels along it), and `<direction0>` … `<direction2>`, each direction as a unit vector
  in Dragonfly's world.
- `<RecordOffset>`: the record holding the ROI's voxels as **runs**: uint32 LE pairs (first, last), both inclusive,
  of the linear voxel index `i + n0 * (j + n1 * k)` (`i`, `j`, `k` along directions 0, 1, 2), sorted, no two
  touching.
- `<RecordOffsetLL>`, only in a file whose grid has more than 2³² voxels: a second record, the same in uint64, for
  the planes `k` whose indices do not fit 32 bits (here `k` ≥ 1342 of 1780).
- `<TSize>` (time steps; 1 here), `<title>`, `<Label>` (1 in all nine; not used).

Nothing is compressed: the files are small because a ROI is stored as runs (Nucleus: 423,318 runs for
120,919,066 voxels in 3.4 MB).

## What it returns

- **A binary mask.** A `CxvVolume_ROI` is a set of voxels and holds no ids, so the array is uint8 with values 0
  and 1: `segmentation_type: binary`. A file whose XML holds another object class (a multi-ROI, an image
  channel), none, or several, is refused with the class and title of each object it holds; those are not read by
  this snippet.
- **Axes `zyx`, laid out as the file's box says.** The stored grid is the box's own (direction 0 fastest). The
  array is put on the world axes the box directions point along: each direction's unit vector is taken for the
  axis it is nearest (it must have at least 0.9 of its length along it), and a direction that points backwards
  along its axis is reversed. An unregistered ROI has directions (1,0,0), (0,1,0), (0,0,1) and reads as stored,
  `x` = direction 0. The files of this dataset have direction 0 = (−0.0054, −1.0000, 0), direction 1 =
  (1.0000, −0.0054, 0), direction 2 = (0, 0, 1) over 1568 × 2040 × 1780 voxels: orientation `-y+x+z`, a `zyx`
  array of 1780 × 1568 × 2040 with `y = 1567 − i`, `x = j`, `z = k`. That is the grid of `8640_2.mrc` as
  `mrc-http-3` reads it (see the example).
- **Voxel size** from the box spacing, converted from metres to nm, per array axis.
- **Access `plane`.** A read finds the runs of the rows it needs by bisecting the sorted run tables (a probe is
  one 4- or 8-byte read through `io`'s 1 MiB block cache; the last 4096 pairs of a bisection are read at once)
  and fetches only those runs: from a few kB to about 100 kB for a plane of these files. A record whose index range a read does not
  touch is not looked at. `open_array` reads the 12-byte header, the XML, each record's length and its first and
  last pair (to check that the stored indices lie on the grid the box gives); no other run is read before `read`.
  The reader holds no decoded data, so a plane is cheap in memory too: one int32 per voxel of the rows read.

## Params

- `orientation` (optional). Three signed axes, one per box direction 0, 1, 2, each of `x`, `y`, `z` once: the
  axis of the returned array each box direction runs along, `-` for backwards. `+x+y+z` is the grid as stored;
  `-y+x+z` is what the files of this dataset say themselves.

  The default is the file's own statement and needs no choice. Set the param only when that does not put the
  mask on the raw: the raw was exported from Dragonfly in another orientation than the one the ROI's box records,
  or the box is oblique. How to choose it, without any other tool: open the label with a wrong value (or leave the
  param out on an oblique box) and the error gives the box's voxel counts per direction, its direction vectors and
  the orientation they stand for. The three counts must land on the raw's `z`, `y`, `x` sizes, which fixes the
  axes whenever the three sizes differ; the signs cannot be told from shapes and are decided by looking at a
  crop's overlay (a mirrored mask misses the structure it outlines). Give the evidence in the binding's `reasons`.

## Known limits

- The orientation is the file's claim about Dragonfly's world, not about another file. It was right to the voxel
  here, but a raw written out in a different orientation needs `orientation`, and nothing in the ROI file can say
  so. Shape equality with the raw is checked by the harness; a flip is not.
- The box directions of these files are rotated 0.31° off the axes (a registration the author applied in
  Dragonfly). The rotation and the box origin are not applied: the mask is returned on its own voxel grid, which
  is the raw's (below). A ROI that really was drawn on a resampled, rotated copy would be off by that rotation.
- Voxel size is what the file says. These files say 67.44 × 67.44 × 70 nm (x, y, z); the MRC header says
  6.744 × 6.744 × 70 nm and the deposit 6.7 × 6.7 × 7 nm. The label's value is not used for crops (the raw's
  is); it is reported as stored.
- One time step, one ROI per file. Multi-ROIs (`CxvLabeledMultiROI`), meshes and image channels saved as
  ORSObject are refused, not read: no such file was available to learn their layout from.
- Only the layout above. The run records are checked where they are read (sorted pairs, first ≤ last, indices on
  the grid); a file that breaks that raises rather than returning a guess.
- A read through `z` (a `z` slice) looks up each plane in turn.

## Example

`examples/figshare-24033777-anaeramoeba-flamelloides-fib-sem.yaml`: the FIB-SEM volume `8640_2.mrc`
(1780 × 1568 × 2040, `mrc-http-3`) with `Nucleus.ORSObject` as a binary nucleus mask, no params.

How the grid was established, on local copies of the raw planes z = 300, 570, 900, 1500 and all nine ROI files:

- Of the eight ways to lay the ROI's 1568 × 2040 planes on the raw's 1568 × 2040 (y, x) planes (four in-plane,
  z forwards or backwards), `y = 1567 − i, x = j, z = k` is the one that puts the outline of the whole-cell ROI
  on the cell's and the nucleus ROI on the nucleus (plane 570). It is the one the box directions give.
- The plasma membrane ROI, shifted by every offset within ±12 px in y and x, covers the darkest raw pixels at
  offset (0, 0) on z = 570, 900 and 1500 (mean grey 74.6, 73.1, 72.4; one pixel off is already brighter) and
  within 2 px on z = 300, where the minimum is flat (84.4 against 85.2 at zero). With z reversed there is no
  minimum inside the window. So the masks sit on the MRC voxel for voxel, with no residual shift or rotation.
- The snippet's output was compared with a separate whole-file decoding of the runs on 15 planes of each of the
  nine files (the planes 1341 and 1342 either side of the uint32/uint64 seam, the first and last plane, random
  boxes, steps and single rows among them): identical.
- `harness crop --n 4` with all nine files bound as labels made 4 crops with no rejection; in the overlays the
  symbiont, symbiosome membrane, dense granule and nucleus outlines follow the structures in the raw.

The nine files of the deposit, all `CxvVolume_ROI` on the same 1568 × 2040 × 1780 box (ids from the figshare
file listing; the record names a URL only for Nucleus, so only it is bound):

| file | `ndownloader.figshare.com/files/` | bytes | voxels in the ROI |
|---|---|---|---|
| 230718_Whole_cell_volume.ORSObject | 42144387 | 35,723,210 | 4,318,856,875 |
| granuels.ORSObject | 42144390 | 18,303,269 | 233,195,606 |
| hydrogenosomes_clean.ORSObject | 42144393 | 46,204,364 | 209,282,399 |
| Microtubules.ORSObject | 42144396 | 11,003,778 | 5,232,011 |
| Nucleus.ORSObject | 42144399 | 3,393,868 | 120,919,066 |
| other_prokaryotes.ORSObject | 42144402 | 8,297,098 | 52,158,991 |
| Plasma_membrane.ORSObject | 42144405 | 45,810,007 | 39,197,106 |
| Symbiont_clean.ORSObject | 42144408 | 60,908,584 | 343,509,303 |
| Symbiont_membranes.ORSObject | 42144411 | 144,431,339 | 82,871,636 |

On planes 570 and 1400 every organelle ROI lies wholly inside the whole-cell ROI, the plasma membrane ROI
straddles its edge (57% and 67% inside), and no two of the other eight share a pixel. The whole-cell ROI
therefore overlaps the rest, so each file is its own binary label, not a class of one semantic array.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
