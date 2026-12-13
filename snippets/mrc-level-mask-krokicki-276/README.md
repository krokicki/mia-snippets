# mrc-level-mask-krokicki-276

A label only. Reads one or more **MRC density maps** of one grid and returns the voxels **at or above a contour
level** as a `zyx` mask. Written for EMPIAR-11709, a cryo-electron tomogram of a neutrophil whose segmentation is
deposited as eleven float32 maps on the tomogram's grid, one per structure,

```
Segmentation/Neutro_tomo087/
  tomo_087_dose-filt_deconv.mrc   the tomogram, 1024 x 1440 x 450 float32 (raw, mrc-http-3)
  087_NE_erased.mrc  087_NPC_erased.mrc  087_ribo.mrc  053_IF1.mrc  053_IF2.mrc  087_glycogen.mrc
  087_vesicles_flt.mrc  087_granuale_flt.mrc  ER1_flt.mrc  ER2_flt.mrc  chromatin_flt2.mrc     the maps, same grid
  3drender.cxs                    the ChimeraX session that draws each map as a surface
```

Such a map is not a mask: `087_ribo` runs from 0 to 1.01, `ER1_flt` from -245 to 972, and most voxels of
`087_NE_erased` hold noise around 1e-16. The structure is what the depositors drew: the surface of the map at one
level. This snippet returns the voxels that surface encloses.

## Urls

One or more MRC maps with one `nx, ny, nz`. Plain URLs or zip members; no globs. Modes 1, 2, 6 and 12 (int16,
float32, uint16, float16), either byte order, an extended header skipped, axis order 1 2 3: what `mrc-http-3` reads,
without mode 0. `open_array` reads each map's 1024-byte header and no voxel. A server without Range or a deflated
zip member has the file staged whole.

## The array

- **Axes** `zyx`, shape `(nz, ny, nx)`, the shape `mrc-http-3` gives the same file. `uint8`.
- **Values.** 0 where no map reaches its level; `k` where map `k` (1-based, in the urls' order) has
  `value >= levels[k-1]`. A voxel that several maps claim takes the first. NaN is background.
  One url gives a 0/1 mask. Several urls are for one structure stored in several files: bound as `binary` the
  harness writes their union, bound as `semantic` the ids say which file.
- **Access** `chunk`: `read` fetches, per map and section, one range holding the rows it is asked for (every
  column of them), compares and returns. A 256 x 256 box of a 1024-column float32 map is 1 MiB a map. Nothing is
  kept between reads.
- **Voxel size**: the first map's header (cell / m, Å to nm), as `mrc-http-3` reports it; `None` when the cell is
  0. The tested maps state cell = n, i.e. 1 Å, the value of a header nobody set.

## Params, and how each is chosen

`levels` (required): one finite number per url, in the urls' order. None needs `harness describe`.

**The MRC does not state a level, and a level is not to be guessed from the histogram**: on the tested maps half
the level or twice the level still gives a plausible mask of another size (table below). Take it from what the
depositor drew or wrote:

- a **ChimeraX session** (`.cxs`) beside the maps. The file is an LZ4 frame; inflated it starts
  `# ChimeraX Session version 3` and continues as a msgpack stream of object states. Each map has a state with
  `model state.name` = the file name and, after it, a state named `surface` whose `level` is the contour level
  (extension type 12 wraps numpy values and tuples). The session is read outside the harness: neither `lz4` nor
  `msgpack` is on the allowlist, and a level is copied into the binding with its source in `reasons`;
- a level given in the paper's methods or the deposit's notes.

What the files themselves offer comes from the snippet: a `levels` of the wrong length (`levels: []`) is refused
with every map's shape, dtype and header minimum, maximum and mean, so the match sees the range a level must lie
in. A level outside the range a map's header states (`min < level <= max`) is refused the same way: it would
label no voxel or every voxel, which is what two levels in the wrong order do when the maps differ in scale.

## Refused, at open

- `levels` that is not a list of one finite number per url; a level outside a map's stated range. Both list the
  maps.
- Maps of different grids (the error lists each grid); no url, or more than 255.
- A file that is not an MRC of mode 1, 2, 6 or 12 with axis order 1 2 3, or is shorter than its header says.
  Mode 0 is refused by name: its bytes are signed or unsigned by the writer (`mrc-http-3`'s `mode0`), which a
  level cannot be compared across.

## Binding it

One label per structure, `pairs_with` the tomogram's raw (`mrc-http-3`), `segmentation_type: binary`. Two files of
one structure are one label with two urls: two labels with one `label_key` are refused by the binding. `reasons`
names the source of every level.

## Known limits

- **The level is the depositor's display choice**, not a measured boundary, and the mask moves with it. A
  filtered-density map cut at a level is also not smooth: `chromatin_flt2` at its level is 45,933 pixels in 1,753
  pieces on section 225, the dense grains of the chromatin, not an outline of the nucleus. `087_granuale_flt`
  fills its granules with grains the same way.
- The header's minimum and maximum are trusted for the range check when the header gives them (max > min); a
  writer that left stale values there makes a good level refused, and there is no param to pass it.
- Structures are separate labels and may overlap: on section 225, 161 pixels are both nuclear envelope and pore
  complex. Within one label the first map wins.
- No instances: touching objects of a map are one foreground. No smoothing, no size filter, no hole filling.
- `read` takes whole rows, so a narrow box of a very wide map fetches more than it returns.
- Only MRC, axis order 1 2 3, no mode 0. A level per map for the whole volume.
- Not a reader of the deposit's STAR tables (`fiber_coord/*.star`, `ribo_coord/run_data.star`); see below for
  what was measured about them.

## Tested on

`examples/empiar-11709-neutrophil-nuclear-concave-tomogram.yaml`: the tomogram and nine labels from the eleven
maps (`053_IF1` + `053_IF2` as filament, `ER1_flt` + `ER2_flt` as endoplasmic reticulum).

**Levels.** `3drender.cxs` (21,770 B, 208,326 B inflated, written by ChimeraX 1.4 on Windows) holds 13 volumes:
the eleven maps, each displayed with one surface; the tomogram, hidden and set to the single section 340; and
`chromatin_flt.mrc`, hidden and not in the deposit. `087_granuale_flt` is drawn at step 4, every other map at
step 1. The surface levels, and what they give on section 225 (1440 x 1024, fetched by range; the lamella does not
reach section 340, where every map is empty):

| map | header min .. max | level | pixels >= level | at level / 2 | at 2 x level | pieces | raw under the mask |
|---|---|---|---|---|---|---|---|
| `087_NE_erased` | -0.143 .. 2.16 | 0.11659740259810247 | 1.903 % | 2.123 % | 1.610 % | 5 | -0.87 |
| `087_NPC_erased` | 0 .. 2.45 | 0.9969259108143103 | 0.101 % | 0.176 % | 0.003 % | 8 | -0.63 |
| `087_ribo` | 0 .. 1.01 | 0.4038296598569692 | 0.210 % | 0.381 % | 0.020 % | 45 | -1.10 |
| `053_IF1` | 0 .. 0.187 | 0.10101802874712063 | 0.157 % | 0.199 % | 0 | 39 | -1.03 |
| `053_IF2` | 0 .. 0.183 | 0.09817885709508249 | 0.146 % | 0.181 % | 0 | 20 | -0.76 |
| `087_glycogen` | 0 .. 0.601 | 0.3602962827866889 | 0.072 % | 0.125 % | 0 | 6 | -0.64 |
| `087_vesicles_flt` | -1e-12 .. 1059 | 53.9341519668316 | 0.332 % | 0.400 % | 0.237 % | 4 | -1.09 |
| `087_granuale_flt` | -564 .. 838 | 127.48573381457211 | 2.234 % | 2.658 % | 0.980 % | 17 | -0.89 |
| `ER1_flt` | -245 .. 972 | 37.92833076668049 | 0 (empty section) | 0 | 0 | 0 | |
| `ER2_flt` | -367 .. 1029 | 19.26267070529252 | 0.024 % | 0.029 % | 0.020 % | 3 | -0.82 |
| `chromatin_flt2` | -791 .. 765 | 260.5735696827127 | 3.115 % | 12.770 % | 0.036 % | 1753 | -1.60 |

"Pieces" are 4-connected components. "Raw under the mask" is the tomogram's mean there minus the section's mean,
in standard deviations of the section (311): density is dark in this tomogram and every mask sits on it.

**Grid: no mirror.** The same figure with the mask mirrored, on section 225:

| map | as stored | y mirrored | x mirrored | both |
|---|---|---|---|---|
| `087_NE_erased` | -0.87 | -0.02 | +0.03 | +0.03 |
| `087_NPC_erased` | -0.63 | -0.21 | -0.04 | +0.15 |
| `087_ribo` | -1.10 | +0.03 | +0.05 | +0.19 |
| `053_IF1` | -1.03 | +0.05 | +0.08 | +0.01 |
| `053_IF2` | -0.76 | -0.06 | +0.05 | -0.01 |
| `087_glycogen` | -0.64 | -0.04 | +0.23 | -0.11 |
| `087_vesicles_flt` | -1.09 | -0.14 | +0.21 | +0.14 |
| `087_granuale_flt` | -0.89 | -0.14 | +0.25 | +0.24 |
| `ER2_flt` (350 pixels) | -0.82 | -0.46 | -0.42 | -0.11 |
| `chromatin_flt2` | -1.60 | +0.03 | +0.06 | +0.01 |

Only two sections were looked at (225 and 340), so nothing here says how the masks behave towards the lamella's
faces, and `ER1_flt` was seen only where it is empty.

**The STAR tables are the same structures.** Not read by this snippet, but measured against the masks on section
225, for whoever binds them later:

- `fiber_coord/087_interpo1.star` (1701 rows, 39 `_rlnHelicalTubeID`) is `053_IF1`: all 29 of its points within
  one section lie within 2 pixels of the `053_IF1` mask and none of them near `053_IF2`.
  `087_interpo2.star` (1332 rows, 22 tubes) is `053_IF2` the same way: 27 of 27, and none near `053_IF1`. Their
  coordinates are voxels of the tomogram, y from the first stored row.
- `ribo_coord/run_data.star` (159 rows, X 1500..4044, Y 1362..5304, Z 612..1182, steps of 6) is in unbinned
  pixels: at coordinate / 4 all 7 ribosomes within 3 sections lie in the `087_ribo` mask (mean map value 0.85),
  and none with y mirrored. Subtracting `_rlnOriginX/Y/Z` first gives the same 7 of 7 (0.83): the section does not
  decide whether the origins apply. Section 225 is the middle one (449 - 225 = 224), so it does not decide the
  direction of z either.

The example binding leaves the tables out: they would label the same filaments and ribosomes a second time.

**Harness.** `smoke` on the example binding: ok, nine labels of 450 x 1440 x 1024 on the raw's grid, 25,165,824
bytes fetched (two 1 MiB blocks of each of the twelve files: the header, and the first 256 rows of section 0); the
warnings are the label dtype, which the record gives as float32 (the stored densities) or unknown. `crop --n 4`
(seed 1) made 4 crops and fetched 285,212,672 bytes, 7 candidates skipped for holding no label. The two crops
placed on an annotation hold labels (section 257: chromatin; section 200: endoplasmic reticulum, filament,
glycogen, granule and ribosome in one box) and the two placed at random hold none (sections 94 and 72). In the
overlay of the section 200 crop the endoplasmic reticulum, glycogen and filament masks follow the dark membranes
and particles of the raw, and the granule mask is grains inside its granule, as the chromatin mask is of the
nucleus. `verify` reports only `crop.json has no licence` on each crop: the Record block of the issue has no
licence field. Section 225 of the filament label, read whole through the snippet (two maps, 16 MiB fetched),
equals the comparison made in numpy on the two planes fetched separately by range: 2,322 voxels with id 1
(`053_IF1`), 2,160 with id 2 (`053_IF2`), and a 256 x 256 box of it equals the same box of that plane.

**Synthetic files** over the harness's local range server (11 tests, not part of this directory since a snippet PR
adds nothing outside it): the whole array and regions (ints, slices, steps, reversed, empty, negative) against the
comparison done in numpy, for float32, int16, uint16 and float16 in both byte orders with and without an extended
header; three maps with shared voxels (the first wins, ids follow the urls' order, nonzero is the union); a level
that equals a value, the float32 values on either side of it and NaN; a 2048 x 1024 map of which a 256-row box
fetches under 3 MiB; a server without Range; stored and deflated zip members; and every error named above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
