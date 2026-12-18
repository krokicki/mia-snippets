# tiff-zip-staged-run-flip-i745

Reads a run of the numbered single-page grey TIFF members of a zip as one `zyx` stack, one member per plane.
The zip is staged whole with `io.fetch(<zip url>)` and the members are read from the local file, for a server
that cannot serve a zip member by range. Two params say what no file says:

- `first` / `last` / `count` keep the members between two file numbers, for a stack that pairs with a shorter
  one;
- `flip` names the axes, of `z`, `y` and `x`, along which index `i` reads the stored `n-1-i`, for a stack stored
  mirrored against the one it pairs with.

## What the catalog could not read

`opara-108-limestone-particles-xray-ct` is an X-ray CT volume of limestone particles in wax, deposited as two
zips: `Limestone_raw.zip` with 993 slices `TIFF/00001.tiff ... TIFF/00993.tiff` and `Limestone_segmented.zip`
with 951 label slices `Split20/Split200000.tif ... Split20/Split200950.tif`, both 1009 x 988 uint16. The deposit
has no readme, the names share no key, the raw slices carry the TIFF Orientation tag 4 and the label slices
none. So which 951 raw slices the labels cover, and whether the labels are mirrored against the raw, is stated
nowhere.

The server sends no Content-Length, so a member cannot be read by range (`io.open`, `io.fetch`, `io.list` and
`io.expand` of `<zip>::<member>` raise NeedsFetch). `tiff-zip-staged-glob-krokicki-53` stages such a zip whole
and stacks its members, and failed on the shapes (`label 0 zyx [951, 1009, 988] does not match raw 0 zyx [993,
1009, 988]`): it has no way to keep a run of the members. `tiff-series-glob-range` has `first` / `last` /
`count` and reads HTTP directory listings, not zip members. `mrc-http-flip-i693` has `flip` and reads MRC.
This snippet is the first with the other two's params.

## What was measured

Both zips were staged whole (1,397,627,399 and 21,852,696 bytes) and every slice was read as stored. For seven
label planes spread over the stack, the Pearson correlation of the raw grey value with the mask `label > 0` was
taken over the whole plane, against **every** one of the 993 raw slices and for the four mirrorings of the mask
(as stored, `y`, `x`, `yx`): 27,804 correlations. Limestone is bright against wax, so a mask that lies on its
particles correlates strongly and any other placement weakly.

| label plane k (`Split20<k>.tif`) | best raw file number | correlation there, as stored | one raw slice before / after | mask mirrored `y` / `x` / `yx` at that slice | best mirrored mask on any of the 993 slices |
|---|---|---|---|---|---|
| 0 | **20** | **0.826** | 0.818 / 0.824 | 0.236 / 0.209 / 0.175 | 0.271 |
| 60 | **80** | **0.858** | 0.853 / 0.851 | 0.215 / 0.179 / 0.138 | 0.250 |
| 250 | **270** | **0.844** | 0.834 / 0.834 | 0.178 / 0.177 / 0.138 | 0.231 |
| 475 | **495** | **0.863** | 0.852 / 0.853 | 0.197 / 0.211 / 0.161 | 0.250 |
| 700 | **720** | **0.852** | 0.844 / 0.843 | 0.212 / 0.102 / 0.127 | 0.265 |
| 890 | **910** | **0.840** | 0.834 / 0.833 | 0.252 / 0.159 / 0.102 | 0.261 |
| 950 | **970** | **0.833** | 0.828 / 0.825 | 0.218 / 0.248 / 0.123 | 0.260 |

What it says:

1. **The run.** Label plane `k` is raw file number `k + 20` at all seven planes, the same offset from one end of
   the stack to the other; the best slice rises by one per label plane, so z is not reversed. The 951 label
   slices are the raw slices `TIFF/00020.tiff ... TIFF/00970.tiff`; the 19 raw slices before and the 23 after
   have no labels. The raw is bound as that run (`first: 20`, `last: 970`, `count: 951`), so that a raw plane
   without labels is not read as a plane of background.
2. **No mirroring.** As stored the labels lie on the particles (0.83 to 0.86); mirrored in `y`, `x` or both
   they reach 0.10 to 0.25 at the matching slice and at most 0.27 on any raw slice. Neither array is bound with
   `flip`.
3. **How sharp it is.** The particles are hundreds of micrometres across and a slice is 2 µm, so the slices next
   to the best one score only 0.002 to 0.011 less. The best slice is nevertheless the same `k + 20` at every
   plane, and the vertex of the parabola through the three scores lies within 0.11 of a slice of it at six of
   the planes (0.26 at k = 0). In the plane, at k = 60, 475 and 890, no shift of the mask by up to 3 pixels in y
   or x scores better than none (0.860 / 0.865 / 0.842 at no shift, at most 0.855 / 0.857 / 0.837 one pixel
   off). The raw's mean under the label is about 45,500, against 15,600 to 16,000 in the wax (raw > 0) outside
   it.
4. **The Orientation tag.** The raw slices state Orientation 4 (row 0 at the bottom) and the label slices none
   (row 0 at the top). The labels fit the raw's rows as stored, so the tag is not what the labels were drawn
   against: a reader that applies it to the raw mirrors the raw's rows against its labels. This snippet does
   not apply it (below).

Crops drawn through the binding (`harness crop --n 4`, `harness preview`) show the outlines on the particles.

## What it reads

- **Urls.** `<zip url>::<member or glob>`, one or several; a glob is `fnmatch` syntax over the member names,
  its `*` crossing `/` (`TIFF/*.tiff`). The snippet calls `io.fetch(<zip url>)`, once per zip, and expands the
  globs against the staged zip's own directory; it never asks `io` for a member. macOS sidecars (`__MACOSX/`,
  `._*`) are never matched by a glob; a glob that matches nothing is refused with what the zip holds, per
  folder.
- **Order.** A member's number is the last run of digits of its file name, folders left out (`TIFF/00497.tiff`
  is 497, `Split20/Split200475.tif` is 200475). The members of a zip are stacked in the order of their numbers;
  a chosen member without a number, or two with the same number, are refused. Several zips are concatenated in
  the order the urls first name them, and their numbers must go on rising.
- **Run.** `first` and `last` keep the members whose numbers lie between them, ends included; `count` is what
  the run must hold.
- **Members.** One page, grey (`YX`), any integer or float dtype tifffile decodes, either byte order,
  compressed or not; RGB, palette and multi-page members are refused. Every member's header is read at open
  (no pixels), and a run whose members differ in shape, dtype, photometric interpretation or Orientation tag is
  refused with the layouts found. One member is `yx`, more are `zyx`.
- **Pixels as stored.** A plane is the page as tifffile decodes it: row 0 of the pixel data first. The
  Orientation tag is read, so that a run of mixed orientations is refused, and it is **not applied**. Whether a
  stack's rows run against another file's is the binding's choice, made with `flip` on evidence; a tag that is
  applied silently would be a second place deciding the same thing, and for the dataset this was written for
  the tag is not what its labels follow.
- **Flip.** Along `z`, plane `i` is the run's member `n-1-i` (of the run `first` / `last` keep); along `y` and
  `x` the decoded plane is reversed before the region is taken. Shape and dtype do not change.
- **Access.** `plane`: a read inflates and decodes the one member under it (the zip is local, so it costs no
  bytes), and the member decoded last is kept for the next box of the same plane. A z range is read member by
  member.
- **Voxel size.** None. The slice files this was written for carry no calibration (no resolution tags in the
  raw, ImageJ `min` / `max` only in the labels), and a plain TIFF's resolution tags describe print size.

## Params

All are optional. None needs `harness describe`: the snippet's own errors say what the zip offers.

- `first`, `last` (integers): the file numbers of the run's first and last member. Each must be the number of
  a member the urls choose; another value is refused with the count, the range and the gaps of the numbers on
  offer (`993 members numbered 1 ('TIFF/00001.tiff') to 993 ('TIFF/00993.tiff'), every number between them
  present`), which is also how the numbers are found: bind with `first: 0`, or read the member names with
  `harness list <zip url>` where the server lets it.

  How they are chosen. When two stacks differ in length, which slices they share is a fact about the deposit:
  take it from a readme or from names that share a number where there are any. Where nothing states it, it is
  measured as above, on the staged zips: for a few label planes spread over the stack, score the mask against
  every raw slice (correlation of grey value with `label > 0`, or the raw's mean under the mask against
  outside it) and bind the offset only if one slice stands out and the offset is the same at every plane. An
  offset that differs between planes, or no slice standing out, is a finding to report, not to average. Smoke
  compares shapes only and passes any run of the right length, so a guessed offset is never bound.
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

`examples/opara-108-limestone-particles-xray-ct.yaml`: raw = files 20 to 970 of `TIFF/*.tiff`, labels = all of
`Split20/*.tif`, both `zyx (951, 1009, 988)` uint16. `harness smoke` passes (1,419,480,095 bytes fetched for
the two zips, 0 once they are cached), `harness crop --n 4` makes 4 crops with none rejected, and
`harness describe --binding` gives 93 to 129 ids per label plane with a median of 1 component per id.

## Limits

- The whole zip is fetched before anything is read (1.4 GB for the raw here); the job's byte cap must allow it.
- A read decodes a whole member, also for a small box; members of whole-slide size need another reader.
- The number is the last run of digits of the file name. A series numbered elsewhere in its names, or with two
  counters, is not ordered by this snippet.
- `first` / `last` keep one run; a stack with a gap inside it binds as one array per run.
- No channel axis and no RGB members: `tiff-zip-staged-glob-krokicki-53` reads those.
