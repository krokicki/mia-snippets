# tiff-zip-staged-run-flip-i810

Reads a run of the numbered single-page grey TIFF members of one or several zips as one `zyx` stack, one member
per plane. Each zip is staged whole with `io.fetch(<zip url>)` and the members are read from the local file,
for a server that cannot serve a zip member by range. Params say what no document of such a deposit says:

- `first` / `last` / `count` keep the members between two file numbers, for a stack that pairs with a shorter
  one;
- `flip` names the axes, of `z`, `y` and `x`, along which index `i` reads the stored `n-1-i`, for a stack stored
  mirrored against the one it pairs with;
- `slice_label_offset` checks what a stack saved by ImageJ states about itself: the slice label of every
  member, which names the file its plane was made from.

The reader is `tiff-zip-staged-run-flip-i804`'s with one addition, `slice_label_offset`. With the param absent
it is that reader, unchanged: the labels are not looked at, and the planes read are the same in either case.
This directory also carries a third deposit of the group, bound on what its files state and on a measurement
(`supersedes`; the bindings of `opara-108` and `opara-106` stay with `-i745` and `-i804`, where they were
tested).

## What the catalog could not bind

`opara-242-lithium-aluminate-slag-xct` is an X-ray CT volume of a slag particle, deposited as two zips:
`TIFF.zip` with the 995 slices `TIFF/0001.tiff ... TIFF/0995.tiff` (uint16) and `TIFF/Header.txt`, and
`TIFF_processed.zip` with 821 binary slices `TIFF_processed/0000.tif ... TIFF_processed/0820.tif` (uint8, 0 and
255: the LiAlO2 phase), all 1013 x 993. `image_processing.txt` lists the five Fiji steps that made the mask (load
the TIFFs, non-local means, unsharp mask, threshold 27756-49087, remove outliers) and no crop or substack;
`Header.txt` has the scan's geometry only. The raw slices carry the TIFF Orientation tag 4 and the label slices
none. So which 821 of the 995 raw slices the labels cover, and whether the labels are mirrored against the raw,
is in no document.

`tiff-zip-staged-run-flip-i804` opens both arrays and was not bound, because the numbers were missing and not
the code: `harness smoke` compares shapes only and passes every `first` from 1 to 175, and no command of the
match relates a label's positions to the raw's values. This round staged both zips (1,415,143,330 and
29,377,348 bytes), found the run stated in the label files themselves, and measured it independently.

## What the files state

ImageJ 1.53q saved every label member with the slice label of its plane (the property `Slice_Label` of the
`IJMetadata` tag). ImageJ sets a plane's label to the name of the file it was opened from when it loads a
folder of slices, and keeps it through a substack and through filters. All 821 members carry one, and each is
the member's own number plus 109:

| label member | its slice label |
|---|---|
| `TIFF_processed/0000.tif` | `0109.tiff` |
| `TIFF_processed/0001.tif` | `0110.tiff` |
| `TIFF_processed/0410.tif` | `0519.tiff` |
| `TIFF_processed/0819.tif` | `0928.tiff` |
| `TIFF_processed/0820.tif` | `0929.tiff` |

So label plane `k` was made from raw file `k + 109`: the labels are the raw slices `TIFF/0109.tiff ...
TIFF/0929.tiff`, a substack that `image_processing.txt` does not mention. The binding sets
`slice_label_offset: 109` on the labels, which has the snippet read all 821 labels at every open and fail on
anything else, and gives the raw that run (`first: 109`, `last: 929`, `count: 821`).

A slice label says which file a plane came from. It does not say whether the rows or columns were mirrored on
the way, and a label is only as good as the workflow that kept it. Both are what the measurement is for.

## What was measured

Every slice of both zips was read as stored, through this snippet.

**The score.** The mask is a threshold of the denoised raw at 27756-49087: a band of middle greys, with a
brighter phase above it and the darker matrix below. A mask that lies on its own raw slice therefore coincides
with that slice's own band, `27756 <= raw <= 49087`, up to what denoising and outlier removal changed. The score
is the Pearson (phi) correlation of the two binary images, `label > 0` and the raw's band, over the whole plane.

The correlation of the mask with the raw's grey value, the score the sibling deposits were measured with, was
computed alongside and does not decide here: the phase is not the brightest thing in the particle, so that
score is 0.02 to 0.54 at the right slice and its best raw slice is file `k + 109` at none of the 817 planes
that hold a mask (227 different offsets). It is reported so that the next deposit of this group is scored by
how its mask was made.

**Every label plane against every raw slice.** Each of the 821 label planes `k` was scored against each of
the 995 raw slices, in the four mirrorings of the mask (as stored, `y`, `x`, `yx`): 3,267,580 correlations.
Label planes 0, 1, 2 and 820 hold no mask (raw files 109, 110, 111 and 929 hold next to nothing of the band:
0 to 0.02 % of their pixels, against 0.15 % at file 112 and 26 % in the middle of the particle) and cannot be
scored; the other 817 can.

- As stored, the best raw slice is file `k + 109` at **all 817 planes**: correlation 0.685 to 0.898, median
  0.760. The lowest is k = 819, whose mask is 61 pixels; the next lowest is 0.737.
- It is ahead of the better of its two neighbouring slices by 0.023 to 0.374, median 0.031, and the vertex of
  the parabola through the three scores lies within 0.26 of a slice of it at every plane (median 0.001).
- The best slice rises by one per label plane, so z is not reversed.
- A raw slice more than 20 away from `k + 109` reaches at most 0.472 (median of the best such slice 0.442).
- No mirrored mask comes near: at the matching slice, mirrored in `y`, `x` and `yx`, it scores -0.004 to
  0.370, -0.049 to 0.345 and -0.107 to 0.333 (medians 0.256, 0.248, 0.244), and on **any** of the 995 raw
  slices at most 0.370, 0.358 and 0.498. At every plane the mask as stored on file `k + 109` is at least 0.355
  ahead of the best mirrored mask on any slice (median 0.450).

Twelve of the planes:

| label plane k | best raw file | correlation there, as stored | one raw slice before / after | mask mirrored `y` / `x` / `yx` at that slice | best mirrored mask on any of the 995 slices | mask as stored, best raw slice more than 20 away | mask pixels inside the raw's band | raw mean under the mask |
|---|---|---|---|---|---|---|---|---|
| 4 | **113** | **0.898** | 0.636 / 0.663 | -0.003 / -0.003 / -0.003 | 0.333 | 0.091 | 96.3 % | 34,803 |
| 50 | **159** | **0.856** | 0.788 / 0.794 | 0.193 / -0.013 / -0.058 | 0.383 | 0.367 | 95.4 % | 43,252 |
| 100 | **209** | **0.832** | 0.791 / 0.797 | 0.321 / 0.291 / 0.253 | 0.385 | 0.446 | 96.7 % | 42,502 |
| 200 | **309** | **0.755** | 0.726 / 0.723 | 0.198 / 0.262 / 0.189 | 0.290 | 0.445 | 96.9 % | 42,810 |
| 300 | **409** | **0.749** | 0.711 / 0.709 | 0.249 / 0.256 / 0.305 | 0.314 | 0.411 | 96.1 % | 43,262 |
| 410 | **519** | **0.742** | 0.706 / 0.709 | 0.258 / 0.247 / 0.282 | 0.306 | 0.405 | 96.1 % | 43,230 |
| 500 | **609** | **0.745** | 0.713 / 0.715 | 0.252 / 0.228 / 0.233 | 0.279 | 0.457 | 94.9 % | 43,668 |
| 600 | **709** | **0.764** | 0.733 / 0.735 | 0.289 / 0.263 / 0.241 | 0.296 | 0.451 | 94.9 % | 43,610 |
| 700 | **809** | **0.775** | 0.749 / 0.750 | 0.293 / 0.269 / 0.328 | 0.339 | 0.445 | 94.0 % | 43,902 |
| 770 | **879** | **0.849** | 0.813 / 0.820 | 0.310 / 0.002 / -0.091 | 0.399 | 0.443 | 92.7 % | 43,833 |
| 800 | **909** | **0.849** | 0.785 / 0.786 | 0.172 / -0.016 / -0.016 | 0.461 | 0.262 | 93.3 % | 41,665 |
| 816 | **925** | **0.840** | 0.669 / 0.555 | 0.209 / -0.002 / -0.002 | 0.310 | 0.080 | 96.6 % | 35,873 |

**In the plane.** At the twelve planes of the table no shift of the mask by up to 3 pixels in y or x scores
better than none (0.740 to 0.898 at no shift, 0.004 to 0.040 less at the best shifted position, which is
one pixel away).

What it says:

1. **The run.** Label plane `k` is raw file number `k + 109`, the same offset from one end of the stack to the
   other and at every plane in between, which is what the slice labels state. The raw is bound as that run, so
   that the 108 raw slices before it and the 66 after, which have no labels, are not read as planes of
   background.
2. **No mirroring.** As stored the mask lies on the raw's band; mirrored in `y`, `x` or both it scores what two
   unrelated planes of the same particle score. Neither array is bound with `flip`.
3. **The Orientation tag.** The raw slices state Orientation 4 (row 0 at the bottom) and the label slices none
   (row 0 at the top). The labels fit the raw's rows as stored: ImageJ, which made them, does not apply the
   tag, and neither does this snippet (below). A reader that applies it to the raw alone mirrors the raw's
   rows against its labels.
4. **Two sources, one answer.** The files' own statement and the measurement were made independently and
   agree at every plane. The sibling deposits `opara-108` and `opara-106` measured an offset of 20; this one
   is 109. An offset is a fact of one deposit.

Crops drawn through the binding (`harness crop --n 4`, `harness preview`) show the outlines on the lamellae of
the phase inside the particle.

## What it reads

- **Urls.** `<zip url>::<member or glob>`, one or several; a glob is `fnmatch` syntax over the member names,
  its `*` crossing `/` (`TIFF/*.tiff`). The snippet calls `io.fetch(<zip url>)`, once per zip, and expands the
  globs against the staged zip's own directory; it never asks `io` for a member. macOS sidecars (`__MACOSX/`,
  `._*`) are never matched by a glob; a glob that matches nothing is refused with what the zip holds, per
  folder.
- **Order.** A member's number is the last run of digits of its file name, folders left out (`TIFF/0109.tiff`
  is 109, `Split25/Split250000.tif` is 250000). The members of a zip are stacked in the order of their numbers;
  a chosen member without a number, or two with the same number, are refused. Several zips are concatenated in
  the order the urls first name them, and their numbers must go on rising; zips named in another order are
  refused.
- **Run.** `first` and `last` keep the members whose numbers lie between them, ends included, in whichever
  zip they are; `count` is what the run must hold.
- **Members.** One page, grey (`YX`), any integer or float dtype tifffile decodes, either byte order,
  compressed or not; RGB, palette and multi-page members are refused. Every member's header is read at open
  (no pixels), and a run whose members differ in shape, dtype, photometric interpretation or Orientation tag is
  refused with the layouts found. One member is `yx`, more are `zyx`.
- **Slice labels.** Only with `slice_label_offset`: the ImageJ slice label of each member of the run, read
  from the header at open (`IJMetadata`: the property `Slice_Label`, which ImageJ writes for a single image,
  or the one entry of `Labels`). The number of a label is the last run of digits of its file name, as for a
  member. The check passes when every member of the run has a label whose number is the member's number plus
  the param; it changes nothing about what is read.
- **Pixels as stored.** A plane is the page as tifffile decodes it: row 0 of the pixel data first. The
  Orientation tag is read, so that a run of mixed orientations is refused, and it is **not applied**. Whether a
  stack's rows run against another file's is the binding's choice, made with `flip` on evidence; a tag that is
  applied silently would be a second place deciding the same thing, and for all three deposits this was
  measured on the tag is not what the labels follow.
- **Flip.** Along `z`, plane `i` is the run's member `n-1-i` (of the run `first` / `last` keep); along `y` and
  `x` the decoded plane is reversed before the region is taken. Shape and dtype do not change.
- **Access.** `plane`: a read inflates and decodes the one member under it (the zip is local, so it costs no
  bytes), and the member decoded last is kept for the next box of the same plane. A z range is read member by
  member.
- **Voxel size.** None is reported: these are plain slice files, whose resolution tags are a print size as a
  rule, and none states a slice spacing. In this deposit the tags do agree with the record's 5885 nm: the raw
  has `XResolution` = `YResolution` = 4294967295/2527597 pixels per cm and the labels 1699.229463 per cm (with
  ImageJ's `unit=cm`), both 5885.02 nm per pixel, as `TIFF/Header.txt` says (`Pixel Size = 5.885021`).

## Params

All are optional. None needs `harness describe`: the snippet's own errors say what the zips and the members
offer.

- `first`, `last` (integers): the file numbers of the run's first and last member. Each must be the number of
  a member the urls choose; another value is refused with the count, the range and the gaps of the numbers on
  offer (`995 members numbered 1 ('TIFF/0001.tiff') to 995 ('TIFF/0995.tiff'), every number between them
  present`), which is also how the numbers are found: bind with `first: 0`.

  How they are chosen. When two stacks differ in length, which slices they share is a fact about the deposit.
  Take it, in this order, from: a readme; names that share a number; the slice labels of a stack that ImageJ
  saved (`slice_label_offset`, next). Where nothing states it, it is measured as above, on the staged zips:
  score the mask of each label plane against the raw slices, with a score that follows how the mask was made
  (for a threshold band, the mask against the raw's own band; for a bright phase, the correlation with the grey
  value), and bind the offset only if one slice stands out and the offset is the same at every plane. An offset
  that differs between planes, or no slice standing out, is a finding to report, not to average. Smoke compares
  shapes only and passes any run of the right length, and the match's commands measure each array by itself,
  so a measurement is the work of a snippet round and a guessed offset is never bound.
- `count` (integer): the number of members the run must have, from the record or the zip's listing. Set it
  whenever `first` or `last` is set, and on the paired array: a missing member or a changed zip then fails at
  open instead of shifting z.
- `slice_label_offset` (integer): what the ImageJ slice labels of the run's members say, as label number
  minus member number (109 for `TIFF_processed/0000.tif` labelled `0109.tiff`). Open fails unless every member
  of the run carries a label with exactly this offset.

  How it is chosen. Bind the ImageJ-saved array (the labels, as a rule) with `slice_label_offset: 0`. The
  error says what the members state: `821 with label number = member number + 109 ('TIFF_processed/0000.tif'
  is labelled '0109.tiff', ..., 'TIFF_processed/0820.tif' is labelled '0929.tiff'); that one offset is the
  value the param takes`, or several offsets with their counts and examples, or members without a label, or
  that none of the members carries a slice label, in which case the param is dropped. With one offset `d` for
  all members, the paired array's run is `first` = this array's first number + `d`, `last` = its last number +
  `d`, with the same `count`; check that the labels' file names are names of the paired array's members
  (`0109.tiff` is `TIFF/0109.tiff`). The labels settle which slices are shared; they say nothing about
  mirroring, which `flip` covers.
- `flip` (a string of the letters `z`, `y`, `x`, each at most once: `y`, `zy`, ...). Set it on the array that
  is to follow the other one, a label for its raw as a rule, and not on both.

  How it is chosen. On evidence only: the measurement above with a mirrored mask (and, for `z`, a best raw
  slice that falls by one per label plane), or a crop finding that labels lie at the mirror position of what
  they mark, a displacement that changes from crop to crop and is zero on the middle row, column or plane. An
  Orientation tag on one of two paired stacks is a reason to measure, not a reason to flip.

## Tested on

`examples/opara-242-lithium-aluminate-slag-xct.yaml`: raw = files 109 to 929 of `TIFF/*.tiff` (uint16), labels
= all of `TIFF_processed/*.tif` with `slice_label_offset: 109` (uint8), both `zyx (821, 1013, 993)`.

- `harness smoke` passes with no warnings (1,444,520,678 bytes for the two zips, 0 once they are cached).
- `harness crop --n 4` makes 4 crops with none rejected, and `harness describe --binding` gives one id (255)
  per label plane with 152 to 740 components, 8.5 to 17.3 % of the plane.
- Through the loader with the bound params, the planes z = 0, 1, 2, 3, 410, 818, 819 and 820 of both arrays,
  a 256 x 256 box of each, and z boxes (one with a step) are equal to the members read directly (raw file
  z + 109, label file z).
- With `slice_label_offset: 0` on the labels, open fails with the offset the members state (the error quoted
  under Params); with the param on the raw, whose members carry no ImageJ metadata, it fails saying so.
- On synthetic zips through the loader: the right offset opens and reads the planes that the same zip reads
  without the param (labels in `Properties` and in `Labels`, a negative offset, a run kept by `first` /
  `last` with `flip`); members of two offsets, members without a label, a label without a number, a zip without
  labels and a non-integer value are each refused with what the members say; the refusals of `first`, `count`
  and `flip` are those of the reader before.

## Limits

- Every zip is fetched whole before anything is read (1.4 GB here); the job's byte cap must allow it.
- A read decodes a whole member, also for a small box; members of whole-slide size need another reader.
- The number is the last run of digits of the file name. A series numbered elsewhere in its names, or with two
  counters, is not ordered by this snippet.
- `first` / `last` keep one run; a stack with a gap inside it binds as one array per run.
- `slice_label_offset` compares numbers. It does not open the paired array, so that the labels name members
  of that array (and not of some other folder with the same numbering) is for the binding's author to check.
- No channel axis and no RGB members: `tiff-zip-staged-glob-krokicki-53` reads those.
