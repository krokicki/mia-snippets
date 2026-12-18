# mrc-priism-timepoint-zip-member-i818

Reads **one time point** of an MRC file of the **Priism/IVE dialect** that holds a time series of z-stacks, from
a member of a zip or a plain URL. One URL per array: `<zip url>::<member>`, a file's own URL (https, `s3://`
public buckets), or a glob (`<zip url>::<glob>`, `<dir url>/::<glob>`) that matches exactly one file.

It was written for `zenodo-13843673-biotisr-3d-factin-wf` (BioTISR, F-actin, 3D wide-field inputs and their
3D-SIM reconstructions), whose files the other readers of this repository refuse or present wrongly:

1. **The sections are z positions x time points.** `RawSIMData_level_01.mrc` of `Cell_001` has 100 sections,
   which are 10 time points of 10 z positions each (`Cell_050`: 110 = 10 time points of 11). Read as one `zyx`
   volume, z runs over depth and time together. This snippet returns one time point, `timepoint`, as `zyx`
   (10, 512, 512), so that z is one stack's depth. The harness has no time axis (axes are letters of `czyx`), so
   each time point is an array of its own.
2. **The pixel spacing is in micrometres.** The dialect has no cell: bytes 40-51 are the spacing along x, y and z
   in micrometres per pixel. Read as an MRC2014 cell in Angstrom, `0.06117647` becomes 0.006117647 nm; it is
   61.17647 nm (the record: 61.2). This snippet reports `voxel_size_nm` as 1000 times the three floats.
3. **`SIM_gt.mrc` has its header's int16 words swapped in pairs**, the stamp at byte 98 instead of 96 (below).
   `mrc-priism-sim-phases-zip-member-i645`, which reads the dialect, would refuse it for the stamp, as it refuses
   the raw files for their time points.

## What it reads

- **The dialect.** A file is taken for Priism/IVE by the int16 `-16224` (`0xC0A0`) at byte 96, which also gives
  the byte order (`a0 c0` little-endian, `c0 a0` big-endian). These files have no `MAP ` at byte 208 and no
  machine stamp. A file without the stamp is refused, saying what is at bytes 96-99 and whether the file is
  MRC2014 (`MAP `), whose cell is in Angstrom and which the `mrc-zip-member` readers read.
- **The header with swapped words.** Where byte 96 does not hold the stamp and byte 98 does, the header's int16
  words are taken to be swapped in pairs: each word is read from the place of the word it shares four bytes with
  (96 and 98, 180 and 182, 196 and 198, ...). The int32 and float32 fields (dimensions, pixel type, spacing,
  extended header) are where they always are. This is what the two `SIM_gt.mrc` files read have, word for word
  against the raw files of the same cell (the table below); nothing else is inferred from it.
- **Header.** Parsed by the snippet from the first 1024 bytes: `nx`, `ny`, the number of sections and the pixel
  type (bytes 0-15), the spacing (40-51), the axis order (64-75: 1 2 3, or 0 0 0 for unset), the size of the
  extended header (92), the numbers of time points (int16 at 180) and wavelengths (196), the image sequence
  (182) and the wavelengths in nm (198-207, for errors only). Data starts at `1024 +` the extended header, which
  is skipped. A file shorter than its header says is refused at open.
- **Time points.** The header's count (0 or 1 is one time point), or `timepoints`. The z positions of a stack
  are the sections divided by time points x wavelengths, which must come out whole. The array is the stack of
  `timepoint`; a file of one time point needs no param and is its sections as stored.
- **Order.** The header's image sequence says how the sections interleave, the fastest first: 0 `ZTW`, 1 `WZT`,
  2 `ZWT`. With one wavelength all three mean the same: section `t * nz + z` is z position `z` of time point
  `t`. `sequence` overrules the header. The order was also measured on the files (below).
- **Wavelengths.** A file of several wavelengths is `czyx` with the wavelengths as `c`, in the header's order.
  The files of this dataset have one, so their arrays are `zyx`.
- **Pixel types.** 0 → uint8 (unsigned in this dialect), 1 → int16, 2 → float32, 6 → uint16, returned in native
  byte order with no value changed. Others (complex 3 and 4, 5, 7) are refused with this list.
- **Voxel size.** x, y and z in nm: the header's micrometres per pixel times 1000, to the 7 significant digits a
  float32 holds (`0.06117647` → 61.17647, `0.03058824` → 30.58824, `0.135` → 135.0). The grid words `mx my mz`
  are not used (they are 1 1 1 in these files). `None` when x or y is not a positive number; z is left out when
  only z is not. The time step is not reported: the header has no field for it that these files fill.
- **Transport.** `io.open` first. A stored (uncompressed) member and a plain URL are read by range requests:
  opening costs the header's block, a read the rows it asks for, and `access` is `chunk`. A deflated member
  cannot be read by range (`NeedsFetch`), nor can a file whose server ignores Range: the file is staged whole
  with `io.fetch` when the array is opened and read from the staged copy, `access: file`. Deflate has no index,
  so no part of such a member can be had for less through `io`. The members of this dataset are deflated.
- **Reads.** `read` returns the region it is asked for: for each section, rows `y0..y1` in one seek and read (one
  byte range when read by range), with `x` cut locally. Ints, slices with steps and negative steps are taken as
  numpy takes them; an axis given as an int is dropped from the result. An int outside the array is an
  `IndexError`, an axis the array does not have a `ValueError`.

## The headers of this dataset

Little-endian, no extended header, axis order 1 2 3, grid 1 1 1. The int16 words, by the byte they are at:

| member | sections | type | spacing (um) | 96 | 98 | 180 | 182 | 196 | 198 | read as |
|---|---|---|---|---|---|---|---|---|---|---|
| `Cell_001/RawSIMData_level_01.mrc` | 100 of 512 x 512 | 6 | 0.06117647, 0.06117647, 0.135 | -16224 | 10 | 10 | 0 | 1 | 525 | 10 x `zyx` (10, 512, 512) uint16 |
| `Cell_001/RawSIMData_level_02.mrc` | 100 of 512 x 512 | 6 | the same | -16224 | 10 | 10 | 0 | 1 | 525 | 10 x `zyx` (10, 512, 512) uint16 |
| `Cell_001/SIM_gt.mrc` | 100 of 1024 x 1024 | 2 | 0.03058824, 0.03058824, 0.135 | 10 | -16224 | 0 | 10 | 525 | 1 | 10 x `zyx` (10, 1024, 1024) float32 |
| `Cell_050/RawSIMData_level_01.mrc` | 110 of 512 x 512 | 6 | 0.06117647, 0.06117647, 0.135 | -16224 | 11 | 10 | 0 | 1 | 525 | 10 x `zyx` (11, 512, 512) uint16 |
| `Cell_050/SIM_gt.mrc` | 110 of 1024 x 1024 | 2 | 0.03058824, 0.03058824, 0.135 | 11 | -16224 | 0 | 10 | 525 | 1 | 10 x `zyx` (11, 1024, 1024) float32 |

In a raw file the stamp is at 96, the time points (10) at 180, the image sequence (0, `ZTW`) at 182, the
wavelengths (1) at 196 and the first wavelength (525 nm) at 198, as Priism has them. In `SIM_gt.mrc` every one
of these is at its partner's place, and so are the other int16 words that are set (the lens number 101: 162 in
the raw files, 160 in the GT; the words 5 and 3 at 164 and 166, 3 and 5 in the GT; 488 at 200, at 202 in the GT).
The word at 98 (96 in the GT) is the z positions of one stack in all five files, 10 or 11: a second witness of
the split, which the snippet names in its errors and does not rely on.

The spacing gives x = y = 61.17647 nm for the raw stacks, which is the record's 61.2 nm, and 30.58824 nm for the
reconstruction (the record: 30.6 nm, upscaling 2). z = 135 nm is what the header says in all five files; the
record has no z step (`z: null`: not stated in the dataset's documents), so nothing confirms it.

## The order, measured

The record says the z/t interleave is not documented. The header says `ZTW` (z fastest), and the files agree:

- **Runs of z, one per time point.** In `Cell_001/RawSIMData_level_01.mrc` (2 x 2 block means of each section)
  neighbouring sections correlate at 0.992 to 0.995 inside each run of 10 and at 0.955 to 0.958 across each of
  the nine boundaries (sections 9/10, 19/20, ...). A focus measure (mean absolute gradient) rises and falls once
  in every run, the same curve ten times (run 1: 7.2, 8.1, 9.0, 9.7, 10.0, 10.1, 10.0, 9.7, 9.4, 9.1), while the
  brightness falls from run to run as a bleaching sample's does (first section of runs 1 to 9: 153.7, 153.5,
  152.8, 152.3, 151.7, 151.5, 150.6, 150.2, 149.8).
- **The run is the z count, not the time count.** `Cell_050/RawSIMData_level_01.mrc` has 110 sections, and its
  boundaries come every 11 (0.996 to 0.998 inside a run, 0.987 to 0.988 across sections 10/11, 21/22, ...): ten
  runs of 11 z positions. Time fastest would put them every 10. Its header word at 98 is 11.
- **The reconstruction has the same order.** In `Cell_001/SIM_gt.mrc` neighbouring sections correlate at 0.72
  to 0.88 inside a run of 10 and at 0.34 to 0.57 across the boundaries; section `k` and `k + 10`, the same z
  position one time point on, at 0.90 to 0.97.
- **Time point `t` of the inputs is time point `t` of the reconstruction.** The cell moves a little from one
  time point to the next. What each time point's z-mean differs by from the mean over time, correlated between a
  raw file and its GT, is largest on the diagonal: 0.62 for `level_01` and 0.72 for `level_02` of `Cell_001`,
  0.40 for `Cell_050` (off the diagonal -0.04 to -0.07 on average), and for `level_02` every raw time point's
  best match is the GT time point of the same number.
- **No flip.** The same section of raw and GT (block means on one 128 x 128 grid) correlates at 0.45; with the GT
  flipped along y -0.06, along x 0.10, transposed 0.00, with z reversed inside each stack 0.38 and with the GT
  read time fastest 0.40. A wide-field image blurs over more depth than these 10 planes cover, so the z order of
  raw against GT is the weakest of these measurements.

The first time point of the raw stacks is brighter than the rest (`Cell_001` `level_01`: mean 178.7, then 160.7
falling to 156.2; `Cell_050`: 184.9, then 160.2), and its focus curve peaks one or two planes earlier. The files
do not say why. It is time point 0 as stored, and returned as such.

## Params

All optional by the schema; `timepoint` is needed for every file of this dataset. None needs `harness describe`:
each is chosen from the error the snippet raises, or from the record.

- `timepoint` (a whole number from 0). The time point returned, in stored order. Needed when the file holds
  more than one. Open the file without it and the error lists them:

  `this file's 100 sections of 512 x 512 are 10 time points, each a stack of 10 z positions, and no timepoint is
  set: timepoint can be 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, each one array (zyx); its header names 10 time points
  (int16 at byte 180), 1 wavelength (at 196), the image sequence 0 = ZTW, z positions fastest (at 182) and 10 at
  byte 98 (...)`

  Bind each time point wanted as an array of its own, the same URL with another `timepoint`; the file is staged
  once. The time points of one file show the same cell a moment apart (neighbouring ones correlate at 0.99 in
  the raw stacks), so a binding that wants independent images takes one per file, and one that wants the series
  takes all. A time point the file does not have is refused with the same list; on a file of one time point only
  0 or absent is taken.

- `timepoints` (a whole number ≥ 1). How many time points the sections hold, for a file whose header does not
  say (0 or 1 at byte 180) and whose record does (`100 sections = 10 z x 10 time points`). Absent: the header's
  count. A count that does not divide the sections is refused with what the header says and the counts that do
  (`timepoints 3 x 1 wavelength do not divide this file's 20 sections ...; The counts of time points that divide
  them: 1, 2, 4, 5, 10, 20`). Not needed for this dataset.

- `sequence` (`ztw`, `zwt`, `wzt`, `tzw`, `twz` or `wtz`). The order in which z positions, time points and
  wavelengths interleave, the fastest first; the first three are the ones a Priism header can name. Absent: the
  header's image sequence. A header with another value there and more than one time point or wavelength is
  refused with these choices. Set it only where the header does not say or a measurement like the one above
  contradicts it: the sign of a wrong order is a stack whose neighbouring planes do not follow one another in
  depth (with time fastest read as z fastest, the "stack" is one plane ten times). Not needed for this dataset.

Any other value of a param is refused.

## Errors that list the choices

- No `timepoint` on a file of several, or one outside them: `ValueError` with the time points, as quoted above
  (each one up to 100 time points, `0 .. n - 1` beyond).
- `timepoints` that does not divide the sections, or a header whose own count does not: `ValueError` with the
  counts that do.
- A header that does not name the order (image sequence not 0, 1 or 2): `ValueError` with the six orders.
- A member that is not in the zip: `KeyError` naming the zip's members that end in `.mrc`, `.mrcs`, `.dv`,
  `.rec` or `.st`, the first 100 and their count.
- A glob that matches nothing: `ValueError` with the same list (of the zip, or of the directory index). A glob
  that matches several files: `ValueError` naming the matches.
- A file that is not of the dialect, or has a pixel type or an axis order this snippet does not read:
  `ValueError` with the header values it found and what is supported.

## Known limits

- Every deflated member bound is downloaded whole when its array is opened, before any read: 22 and 38 MB for
  the two raw stacks of `Cell_001` (52 MB inflated each) and 388 MB for its GT (419 MB inflated). Zenodo limits
  the request rate. Later arrays of the same file cost no bytes, but each open checks the staged copy's CRC, so
  the 30 arrays of the example take 20 s to open from a warm cache.
- No time axis. A time point is one array, and nothing in the array says which time point it is but the
  binding's param. The time step is not read.
- The swapped header is recognised by the stamp at byte 98 and read on the one assumption that all its int16
  words are swapped alike, which holds for every word that is set in the two GT files read. A file that swaps
  some words and not others would be read with a wrong count, and refused where that does not divide its
  sections.
- Several wavelengths (`c`), the image sequences 1 and 2, the orders with time before z, `timepoints` on a header
  that names none, big-endian files, pixel types 0 and 1, stored members, globs and an extended header were
  tested on synthetic files only: every file of this dataset read has one wavelength, sequence 0 and 10 time
  points.
- The header words 164 and 166 (5 and 3: the phases and orientations of the 3D-SIM acquisition, it seems) are
  not read. The sections of these files are not raw SIM frames: the record says the 15 frames of a plane were
  averaged into its wide-field image. A file whose sections are also split by illumination phase is
  `mrc-priism-sim-phases-zip-member-i645`'s, which in turn takes no time points.
- z is the header's 0.135 um, which the record does not confirm.
- The raw stacks (512 x 512 pixels of 61.18 nm) and the reconstruction (1024 x 1024 of 30.59 nm) cover the same
  field on different grids; the snippet resamples nothing, so they are separate arrays, not a raw and its label.
- One file per array; a glob must match one file. Axis orders other than 1 2 3 and the unset 0 0 0 are refused.
  The extended header is skipped, not parsed.
- Of the zip's 150 members, five were read: the three of `Cell_001`, and `RawSIMData_level_01.mrc` and
  `SIM_gt.mrc` of `Cell_050`. The others were listed by the record, not opened.

## Example

`examples/zenodo-13843673-biotisr-3d-factin-wf.yaml`: the three members of `Cell_001` in
`BioTISR_F-actin_3D.zip`, each time point of each as an array: 30 raw arrays (`SIM_gt.mrc` 0..9, then
`RawSIMData_level_01.mrc` 0..9, then `RawSIMData_level_02.mrc` 0..9), no labels.

`harness smoke`:

```
ok: true
shapes.raw: [[10, 1024, 1024]] x 10, [[10, 512, 512]] x 20
shapes.labels: []
warnings: ["raw 0: dtype float32 is not the record's ['uint16']", ... the same for raw 1 to raw 9]
errors: []
bytes_fetched: 448273212
```

The warnings are the ten arrays of `SIM_gt.mrc`, the record's `target` array (float32), listed among the raws.
That run was on a cold cache: 448,273,212 bytes in 2 min 27 s for the three members (staged: 419,431,424,
52,429,824 and 52,429,824 bytes). From the cache it costs no bytes and takes 20 s.

Read whole through the snippet and compared with the staged files read with numpy (`Cell_001`'s three members,
and `RawSIMData_level_01.mrc` and `SIM_gt.mrc` of `Cell_050`): time point `t` equals sections `t * nz` to
`(t + 1) * nz - 1` for every `t` of 0..9 in all five files (`nz` 10, and 11 in `Cell_050`), and a 256 x 256
region of one plane equals the same region of the file. Values in `Cell_001`: `level_01` 93..510 (camera counts
on an offset of about 100), `level_02` 110..7481, `SIM_gt.mrc` -63775.7..137072.1 (its header states -62701.8
and 131402.9, which are time point 0's; the raw headers state none).

`harness crop --n 4` made four crops, all from `SIM_gt.mrc` time point 6 (z 1, 1, 6, 1), each 7.8 um across,
showing actin filaments. `harness verify` reported only `crop.json has no licence` for each, because the record
block of the issue carries no licence; it found nothing else.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
