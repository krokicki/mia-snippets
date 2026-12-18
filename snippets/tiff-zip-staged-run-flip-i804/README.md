# tiff-zip-staged-run-flip-i804

Reads a run of the numbered single-page grey TIFF members of one or several zips as one `zyx` stack, one member
per plane. Each zip is staged whole with `io.fetch(<zip url>)` and the members are read from the local file,
for a server that cannot serve a zip member by range. Two params say what no file says:

- `first` / `last` / `count` keep the members between two file numbers, for a stack that pairs with a shorter
  one;
- `flip` names the axes, of `z`, `y` and `x`, along which index `i` reads the stored `n-1-i`, for a stack stored
  mirrored against the one it pairs with.

The reader is `tiff-zip-staged-run-flip-i745`'s, unchanged (`snippet.py` differs in its docstring only). What
this directory adds is a second deposit, measured and bound: a snippet's tested bindings are part of its
directory and a merged directory does not change, so the binding of `opara-106-quartz-particles-xray-ct` and
the measurement it rests on come as the next snippet of that lineage (`supersedes`). The binding of
`opara-108-limestone-particles-xray-ct` stays with `tiff-zip-staged-run-flip-i745`, where it was tested.

## What the catalog could not bind

`opara-106-quartz-particles-xray-ct` is an X-ray CT volume of quartz particles in wax, deposited as three
zips: `Quartz_raw_Part1.zip` with the slices `Quartz_raw_Part1/BCS201_0001.tiff ... BCS201_1100.tiff`,
`Quartz_raw_Part2.zip` with `Quartz_raw_Part2/BCS201_1101.tiff ... BCS201_2243.tiff` (2243 raw slices in all),
and `Quartz_segmented.zip` with 2210 label slices `Split25/Split250000.tif ... Split25/Split252209.tif`, all
1009 x 984 uint16. The deposit has no readme, the names share no key, the raw slices carry the TIFF
Orientation tag 4 and the label slices none. So which 2210 of the 2243 raw slices the labels cover, and whether
the labels are mirrored against the raw, is stated nowhere.

`tiff-zip-staged-run-flip-i745` opens both arrays, and a run of 2210 raw members that crosses the two raw zips
opens too. It was not bound, because the numbers were missing and not the code: `harness smoke` compares
shapes only and passes every `first` from 1 to 34, and no command of the match relates a label's positions to
the raw's values. The sibling deposit `opara-108` was measured at `first: 20`; that is a precedent, not a value
for this deposit. This round made the measurement.

## What was measured

The three zips were staged whole (1,595,059,812, 1,659,621,314 and 38,722,880 bytes) and every slice was read
as stored. Quartz is bright against wax, so a mask that lies on its particles correlates with the raw grey
value and any other placement does so weakly.

**Thirteen label planes against every raw slice.** For 13 label planes spread over the stack, the Pearson
correlation of the raw grey value with the mask `label > 0` was taken over the whole plane, against **every**
one of the 2243 raw slices and for the four mirrorings of the mask (as stored, `y`, `x`, `yx`): 116,636
correlations.

| label plane k (`Split25<k>.tif`) | best raw file number | correlation there, as stored | one raw slice before / after | mask mirrored `y` / `x` / `yx` at that slice | best mirrored mask on any of the 2243 slices | mask as stored, best raw slice more than 100 away |
|---|---|---|---|---|---|---|
| 0 | **20** | **0.647** | 0.640 / 0.642 | 0.128 / 0.179 / 0.133 | 0.211 | 0.217 |
| 150 | **170** | **0.629** | 0.620 / 0.617 | 0.177 / 0.132 / 0.170 | 0.185 | 0.205 |
| 300 | **320** | **0.671** | 0.663 / 0.661 | 0.222 / 0.156 / 0.161 | 0.226 | 0.217 |
| 500 | **520** | **0.636** | 0.625 / 0.626 | 0.179 / 0.165 / 0.121 | 0.219 | 0.210 |
| 700 | **720** | **0.652** | 0.642 / 0.641 | 0.135 / 0.193 / 0.179 | 0.233 | 0.220 |
| 900 | **920** | **0.695** | 0.687 / 0.685 | 0.231 / 0.241 / 0.176 | 0.257 | 0.236 |
| 1105 | **1125** | **0.649** | 0.640 / 0.640 | 0.164 / 0.141 / 0.162 | 0.221 | 0.205 |
| 1300 | **1320** | **0.642** | 0.631 / 0.633 | 0.182 / 0.158 / 0.146 | 0.216 | 0.201 |
| 1500 | **1520** | **0.694** | 0.686 / 0.685 | 0.254 / 0.189 / 0.178 | 0.258 | 0.234 |
| 1700 | **1720** | **0.679** | 0.669 / 0.668 | 0.196 / 0.224 / 0.137 | 0.232 | 0.212 |
| 1900 | **1920** | **0.673** | 0.663 / 0.664 | 0.221 / 0.172 / 0.143 | 0.225 | 0.212 |
| 2100 | **2120** | **0.665** | 0.656 / 0.658 | 0.190 / 0.177 / 0.195 | 0.218 | 0.212 |
| 2209 | **2229** | **0.685** | 0.681 / 0.677 | 0.182 / 0.170 / 0.189 | 0.252 | 0.234 |

**Every label plane against every run the raw stack holds.** A run of 2210 out of 2243 slices starts at one of
the file numbers 1 to 34. Each of the 2210 label planes `k` was scored, in the four mirrorings, against the 34
raw files `k + 1 ... k + 34` (300,560 correlations): as stored, the best is raw file `k + 20` at **all 2210
planes** (correlation 0.589 to 0.716, median 0.667), ahead of the next best offset (19 at 1110 planes, 21 at
1100) by 0.004 to 0.014, median 0.009. No mirrored mask reaches 0.27 at any plane and any offset.

What it says:

1. **The run.** Label plane `k` is raw file number `k + 20`, the same offset from one end of the stack to the
   other and at every plane in between; the best slice rises by one per label plane, so z is not reversed. The
   2210 label slices are the raw slices `Quartz_raw_Part1/BCS201_0020.tiff ... Quartz_raw_Part2/BCS201_2229.tiff`;
   the 19 raw slices before and the 14 after have no labels. The raw is bound as that run (`first: 20`,
   `last: 2229`, `count: 2210`), so that a raw plane without labels is not read as a plane of background. The
   run crosses the two raw zips: z 1080 is `Quartz_raw_Part1/BCS201_1100.tiff` (label `Split251080.tif`) and
   z 1081 is `Quartz_raw_Part2/BCS201_1101.tiff`.
2. **No mirroring.** As stored the labels lie on the particles (0.63 to 0.70 in the table); mirrored in `y`,
   `x` or both they reach 0.12 to 0.25 at the matching slice and at most 0.26 on any raw slice, which is what
   the mask as stored reaches on a raw slice far from its own (0.20 to 0.24): the level of two unrelated
   planes of the same sample. Neither array is bound with `flip`.
3. **How sharp it is.** The particles are some 100 µm across (about 50 pixels) and a slice is 2 µm, so the
   slices next to the best one score only 0.004 to 0.011 less. The best slice is nevertheless `k + 20` at every
   one of the 2210 planes, and the vertex of the parabola through the three scores lies within 0.11 of a slice
   of it at twelve of the thirteen planes of the table (0.17 at k = 2209). In the plane, at k = 0, 300, 700,
   1105, 1500, 1900 and 2209, no shift of the mask by up to 3 pixels in y or x scores better than none (0.647 /
   0.671 / 0.652 / 0.649 / 0.694 / 0.673 / 0.685 at no shift, at most 0.644 / 0.666 / 0.646 / 0.640 / 0.689 /
   0.664 / 0.681 off it). The raw's mean under the label is 40,300 to 42,400, against 19,300 to 20,100 in the
   sample (raw > 0) outside it. The correlations are lower than the sibling deposit's (0.83 to 0.86 there)
   and as decisive: every plane also holds the black outside of the reconstructed circle (24 % of the pixels
   are 0) and dark round voids in the wax, which a particle mask does not explain.
4. **The Orientation tag.** The raw slices state Orientation 4 (row 0 at the bottom) and the label slices none
   (row 0 at the top). The labels fit the raw's rows as stored, so the tag is not what the labels were drawn
   against: a reader that applies it to the raw mirrors the raw's rows against its labels. This snippet does
   not apply it (below).

Both deposits of this group (`opara-108` with `tiff-zip-staged-run-flip-i745`, `opara-106` here) measure label
plane `k` = raw file `k + 20`, no mirroring. Two deposits are not a rule: a third is measured.

Crops drawn through the binding (`harness crop --n 4`, `harness preview`) show the outlines on the particles.

## What it reads

- **Urls.** `<zip url>::<member or glob>`, one or several; a glob is `fnmatch` syntax over the member names,
  its `*` crossing `/` (`Quartz_raw_Part1/BCS201_*.tiff`). The snippet calls `io.fetch(<zip url>)`, once per
  zip, and expands the globs against the staged zip's own directory; it never asks `io` for a member. macOS
  sidecars (`__MACOSX/`, `._*`) are never matched by a glob; a glob that matches nothing is refused with what
  the zip holds, per folder.
- **Order.** A member's number is the last run of digits of its file name, folders left out
  (`Quartz_raw_Part1/BCS201_0020.tiff` is 20, `Split25/Split250000.tif` is 250000). The members of a zip are
  stacked in the order of their numbers; a chosen member without a number, or two with the same number, are
  refused. Several zips are concatenated in the order the urls first name them, and their numbers must go on
  rising (Part1 with 1 to 1100, then Part2 with 1101 to 2243); zips named in another order are refused.
- **Run.** `first` and `last` keep the members whose numbers lie between them, ends included, in whichever
  zip they are; `count` is what the run must hold.
- **Members.** One page, grey (`YX`), any integer or float dtype tifffile decodes, either byte order,
  compressed or not; RGB, palette and multi-page members are refused. Every member's header is read at open
  (no pixels), and a run whose members differ in shape, dtype, photometric interpretation or Orientation tag is
  refused with the layouts found. One member is `yx`, more are `zyx`.
- **Pixels as stored.** A plane is the page as tifffile decodes it: row 0 of the pixel data first. The
  Orientation tag is read, so that a run of mixed orientations is refused, and it is **not applied**. Whether a
  stack's rows run against another file's is the binding's choice, made with `flip` on evidence; a tag that is
  applied silently would be a second place deciding the same thing, and for both deposits this was measured on
  the tag is not what the labels follow.
- **Flip.** Along `z`, plane `i` is the run's member `n-1-i` (of the run `first` / `last` keep); along `y` and
  `x` the decoded plane is reversed before the region is taken. Shape and dtype do not change.
- **Access.** `plane`: a read inflates and decodes the one member under it (the zip is local, so it costs no
  bytes), and the member decoded last is kept for the next box of the same plane. A z range is read member by
  member.
- **Voxel size.** None. The slice files carry no calibration (no resolution tags in the raw, ImageJ `min` /
  `max` only in the labels), and a plain TIFF's resolution tags describe print size.

## Params

All are optional. None needs `harness describe`: the snippet's own errors say what the zips offer.

- `first`, `last` (integers): the file numbers of the run's first and last member. Each must be the number of
  a member the urls choose; another value is refused with the count, the range and the gaps of the numbers on
  offer (`2243 members numbered 1 ('Quartz_raw_Part1/BCS201_0001.tiff') to 2243
  ('Quartz_raw_Part2/BCS201_2243.tiff'), every number between them present`), which is also how the numbers
  are found: bind with `first: 0`.

  How they are chosen. When two stacks differ in length, which slices they share is a fact about the deposit:
  take it from a readme or from names that share a number where there are any. Where nothing states it, it is
  measured as above, on the staged zips: score the mask of each label plane, or of a few spread over the
  stack, against the raw slices (correlation of grey value with `label > 0`, or the raw's mean under the mask
  against outside it) and bind the offset only if one slice stands out and the offset is the same at every
  plane. An offset that differs between planes, or no slice standing out, is a finding to report, not to
  average. Smoke compares shapes only and passes any run of the right length, and the match's commands measure
  each array by itself, so the measurement is the work of a snippet round and a guessed offset is never bound.
- `count` (integer): the number of members the run must have, from the record or the zip's listing. Set it
  whenever `first` or `last` is set, and on the paired array: a missing member or a changed zip then fails at
  open instead of shifting z.
- `flip` (a string of the letters `z`, `y`, `x`, each at most once: `y`, `zy`, ...). Set it on the array that
  is to follow the other one, a label for its raw as a rule, and not on both.

  How it is chosen. On evidence only: the measurement above with a mirrored mask (and, for `z`, a best raw
  slice that falls by one per label plane), or a crop finding that labels lie at the mirror position of what
  they mark, a displacement that changes from crop to crop and is zero on the middle row, column or plane. An
  Orientation tag on one of two paired stacks is a reason to measure, not a reason to flip.

## Tested on

`examples/opara-106-quartz-particles-xray-ct.yaml`: raw = files 20 to 2229 of `Quartz_raw_Part1/BCS201_*.tiff`
and `Quartz_raw_Part2/BCS201_*.tiff`, labels = all of `Split25/*.tif`, both `zyx (2210, 1009, 984)` uint16.
`harness smoke` passes with no warnings (3,293,404,006 bytes for the three zips, 0 once they are cached),
`harness crop --n 4` makes 4 crops with none rejected, and `harness describe --binding` gives 50 to 71 ids per
label plane with a median of 1 component per id. Through the loader, the planes z = 0, 1, 1079 to 1082 (both
sides of the zip boundary), 2208 and 2209 of both arrays and a z box across the boundary are equal to the
members read directly (raw file z + 20, label file z).

## Limits

- Every zip is fetched whole before anything is read (3.3 GB here); the job's byte cap must allow it.
- A read decodes a whole member, also for a small box; members of whole-slide size need another reader.
- The number is the last run of digits of the file name. A series numbered elsewhere in its names, or with two
  counters, is not ordered by this snippet.
- `first` / `last` keep one run; a stack with a gap inside it binds as one array per run.
- No channel axis and no RGB members: `tiff-zip-staged-glob-krokicki-53` reads those.
