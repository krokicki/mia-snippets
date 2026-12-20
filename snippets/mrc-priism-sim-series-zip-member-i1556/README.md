# mrc-priism-sim-series-zip-member-i1556

Reads **a time series of z-stacks held in one MRC file of the Priism/IVE dialect** as **one array with a `t`
axis**, and where the file is a **raw structured-illumination (SIM) stack**, with several sections at every z
position, **those pattern frames as `c`**. From a member of a zip or a plain URL. One URL per array:
`<zip url>::<member>`, a file's own URL (https, `s3://` public buckets), or a glob (`<zip url>::<glob>`,
`<dir url>/::<glob>`) that matches exactly one file.

It was written for `zenodo-13994464-biotisr-3d-factin-sim` (BioTISR, F-actin, raw 3D-SIM time-lapses and their
reconstructions), whose raw files no reader presented rightly:

- `RawSIMData_level_0N.mrc` of `Cell_004` has 1200 sections = 10 time points x 8 z positions x 15 raw SIM frames
  (5 phases x 3 orientations of the illumination pattern). This snippet reads it as `tczyx`
  (10, 15, 8, 512, 512). `mrc-priism-series-zip-member-i1277` reads the same file as `tzyx` (10, 120, 512, 512),
  z mixing depth and pattern; `mrc-priism-timepoint-zip-member-i818` as one time point of it;
  `mrc-priism-sim-phases-zip-member-i645`, which knows pattern frames, refuses a file of several time points.
- `SIM_gt.mrc`, the reconstruction, has 80 sections = 10 time points x 8 z positions: `tzyx` (10, 8, 1024, 1024).

It is i1277 with the pattern frames added: the transport, the header, `timepoints` and `sequence` are i1277's,
and a file without pattern frames opens as it does there. So it supersedes i1277, and with it i818 and i812,
which i1277 superseded.

## What it reads

- **The dialect.** A file is taken for Priism/IVE by the int16 `-16224` (`0xC0A0`) at byte 96, which also gives
  the byte order. A file without the stamp is refused, saying what is at bytes 96-99 and whether the file is
  MRC2014 (`MAP ` at 208), which the `mrc-zip-member` readers read. Where byte 96 does not hold the stamp and
  byte 98 does, the header's int16 words are swapped in pairs (every `SIM_gt.mrc` here) and each is read from
  its partner's place (96 and 98, 164 and 166, 180 and 182, 196 and 198).
- **Header.** Parsed by the snippet from the first 1024 bytes: `nx`, `ny`, the number of sections and the pixel
  type (bytes 0-15), the spacing (40-51), the axis order (64-75: 1 2 3, or 0 0 0 for unset), the size of the
  extended header (92, skipped), the z positions of one stack (int16 at 98), the phases and orientations (164,
  166), the time points (180), the image sequence (182), the wavelengths (196) and their values in nm (198-207).
- **Time: an index in the file.** The header names the time points and the image sequence (0 `ZTW`, 1 `WZT`,
  2 `ZWT`, the fastest first), which place every section. Frame `t` of the array is time point `t` as stored,
  the order of acquisition; nothing is read from a name. Both files of a cell name 10 time points and `ZTW`, so
  frame `t` of the raw array is frame `t` of the reconstruction.
- **Pattern frames.** Priism has no word for them. The writer of these files puts the z positions of one stack
  at byte 98 (Priism's own word there counts blank bytes and is 0) and the phases and orientations at 164 and
  166. The snippet counts the sections of one stack (sections / time points / wavelengths) and divides them by
  the word at 98:
  - one section per z position: no pattern frames, the array has no `c` for them (`SIM_gt.mrc`: 8 = 8 x 1,
    though its header also carries 5 and 3);
  - the count the words at 164 and 166 name (their product, 15, or the first alone, as in the BioSR LLS-SIM
    files with 3 phases): that many pattern frames, `c`;
  - a count those words do not name: refused with the two choices (`patterns`);
  - a word at 98 that is below 1 or does not divide the stack: every section is a z position, as in a
    DeltaVision file.
- **The order of pattern frames and z is not in the header; it was measured** (below): the 15 frames of a z
  position follow one another, then the next z position. Section `p + 15 * (z + nz * t)` is pattern frame `p` of
  z position `z` of time point `t`. `pattern_order: zp` reads the other order.
- **Axes.** `tczyx`, without the axes the file has one of: `t` the time points; `c` the pattern frames of one
  z position in stored order (here `c = 5 * orientation + phase`), or the wavelengths in the header's order in
  a file without pattern frames; `z` the positions of one stack. A file with both several wavelengths and
  pattern frames is refused: there is one `c`. The array also carries `pattern_frames` (the count, 1 without)
  and `wavelengths_nm` (not part of the harness API).
- **Pixel types.** 0 → uint8, 1 → int16, 2 → float32, 6 → uint16, in native byte order with no value changed.
- **Voxel size.** x, y and z in nm: the header's micrometres per pixel times 1000, to the 7 significant digits a
  float32 holds (`0.06117647` → 61.17647, `0.03058824` → 30.58824, `0.135` → 135.0). `None` when x or y is
  not a positive number; z is left out when it is not, and where the array has no z.
- **Reads.** `read` returns the region it is asked for (`t` an index, as the harness asks; a slice works too).
  For each section it reads rows `y0..y1` and cuts `x` locally; sections whose rows follow one another in the
  file within 1 MiB are one read of at most 64 MiB, in file order. Ints, slices with steps and negative steps
  are taken as numpy takes them; an int outside the array is an `IndexError`, an axis the array does not have a
  `ValueError`.

## Transport

As in i1277, whose code this is:

- **A plain URL or a stored member** is read by range requests (`io.open`), `access: chunk`.
- **A deflated member is read in place, never fetched whole.** The snippet opens the zip by range, finds the
  member's packed bytes and inflates them forwards with `zlib`, taking them in runs that end on `io`'s 1 MiB
  blocks (up to 1 MiB where a pass starts, then 8 MiB, one request each). A copy of the inflater's state is kept
  every 4 MiB of inflated bytes, so a read behind the cursor starts from the kept state before its bytes. The
  first pass to reach the member's end checks its length and CRC-32 against the zip's directory. `access: file`:
  a read costs the packed bytes from the last kept state up to its last section; in a new job, the member from
  its start. Frame 0 of the raw sample costs 29 MB, frame 9 the member's 311 MB. Opening costs the header's run.
- **A host that refuses requests** (429, 403) is asked again after 20, 40, 80, 160, 300 and 300 s, after `io`'s
  own waits; what was read and inflated is kept. Zenodo answered 429 to 20 of 23 requests a minute during some
  of the reads below (`io` waited as each answer said), and none outlasted `io`'s patience.
- **A server that does not serve ranges**: the file is staged whole with `io.fetch`, `access: file`.

## The files of this dataset

`BioTISR_F-actin_3D_1-20.zip` (26.2 GB, 60 deflated `.mrc` members). Little-endian, no extended header, axis
order 1 2 3. The int16 words, by the byte they are at:

| member of `Cell_004` | sections | type | spacing (um) | 96 | 98 | 164 | 166 | 180 | 182 | 196 | read as |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `RawSIMData_level_01.mrc` | 1200 of 512 x 512 | 6 | 0.06117647, 0.06117647, 0.135 | -16224 | 8 | 5 | 3 | 10 | 0 | 1 | `tczyx` (10, 15, 8, 512, 512) uint16 |
| `RawSIMData_level_02.mrc` | 1200 of 512 x 512 | 6 | the same | -16224 | 8 | 5 | 3 | 10 | 0 | 1 | `tczyx` (10, 15, 8, 512, 512) uint16 |
| `SIM_gt.mrc` | 80 of 1024 x 1024 | 2 | 0.03058824, 0.03058824, 0.135 | 8 | -16224 | 3 | 5 | 0 | 10 | 525 | `tzyx` (10, 8, 1024, 1024) float32 |

`Cell_001` opens as `tczyx` (10, 15, 10, 512, 512) and `tzyx` (10, 10, 1024, 1024): its header names 10 z
positions, and the counts come from each header. Voxel size 61.17647 nm (raw) and 30.58824 nm (reconstruction)
in x and y, 135 nm in z, as i818 reports it for the wide-field files of the same microscope. The record leaves
`voxel_size_nm` null (no unit stated in the header); the paper's pixel size is not in the record.

## The order, measured

The record says the frame order is not documented. Measured on the first two time points (240 sections each) of
both raw files of `Cell_004` and the first three of `SIM_gt.mrc`, read in stored order:

- **Groups of 5 sections share a pattern direction, and a run of 15 holds three directions.** In
  `RawSIMData_level_02.mrc` the strongest peak of a section's spectrum away from the centre (Hann window, 512 x
  512) is at (ky, kx) = (-18, 79) in sections 15k .. 15k+4, at (-77, 23) in 15k+5 .. 15k+9 and at (59, 55) in
  15k+10 .. 15k+14, for every k where the pattern's peak is the strongest (91 of the 120 sections of time point
  0; in the others, at the ends of the stack, a peak of the sample wins). The three vectors are 81 cycles long
  (a period of 387 nm, the first order of a 3D-SIM pattern) and 60 degrees apart (-13, -73 and 47 degrees):
  three orientations.
- **Within a group the phase steps by a fifth of a turn.** The peak's phase in sections 30..34 is -46, -120,
  168, 99, 28 degrees (steps of -74, -72, -69, -71), in 20..24 -167, 118, 48, -20, -95 (-75, -70, -68, -75), in
  25..29 -136, -65, 10, 80, 151 (+71, +75, +70, +71): five phases 72 degrees apart, the phase fastest.
- **The orientation changes every 5 sections, not every 40.** The mean of a section differs by orientation and
  repeats every 15: in sections 60..74 of `level_02`, 1422 1407 1394 1389 1390 | 1641 1633 1636 1637 1633 |
  1566 1569 1568 1563 1565. So the order is not the one of an OMX file either (phase, then z, then orientation).
- **A run of 15 is one z position.** 16 x 16 block means of neighbouring sections of `level_01` correlate at
  0.997 to 0.998 inside a group of 5, 0.985 to 0.991 where the orientation changes and 0.990 to 0.993 from one
  run of 15 to the next. Sections 15 apart (the same pattern frame, the next run) correlate at 0.997 on average,
  sections 5, 8 or 40 apart at 0.988: the content moves on slowly from run to run, as depth does, and nothing
  repeats every 8.
- **The runs are the reconstruction's z planes, in its order.** The mean of the 15 sections of a run is the
  wide-field image of its z position. Band-passed and correlated with the planes of `SIM_gt.mrc` at the same
  time point (binned 2 x 2), run k matches plane 3, 3, 3, 3, 4, 4, 6, 6 best for k = 0..7 (`level_02`, both time
  points; 0.58 to 0.69): the best plane moves with the run. Read z fastest (section `8 * p + z`), every "z
  position" matches plane 4 best. A wide-field image blurs over more depth than the 8 planes cover (1.1 um), so
  this places z by its direction only, and is the weakest of these measurements.
- **No flip.** The part of a run that the pattern modulates (the first harmonic over the 5 phases of each
  orientation, summed), correlated with the reconstruction's plane of the same number: 0.55 as stored, 0.24 with
  the reconstruction flipped along y, 0.24 along x, 0.00 transposed.
- **Time.** The time points are the header's in both files (10, `ZTW`), so frame `t` of one is frame `t` of the
  other by the files' own index. Each time point of a raw file is the same sequence of 120 again (the first z
  position brighter than the rest in `level_02`: 2026, 1545, 1459, ... then 1696, 1445, 1399, ...). The cell
  hardly moves from one time point to the next, so a measurement tells neighbours apart only barely: the raw
  time point matches the reconstruction's time point of the same number at 0.573 and 0.564, the neighbouring
  one at 0.558 and 0.562.

Read through the snippet and compared with the sections in stored order: frames 0 and 1 of `level_01` and frame
0 of `level_02` equal sections `p + 15 * (z + 8 * t)` voxel for voxel, a 256 x 256 box of three z positions of
one `c` read afterwards (behind the inflater's cursor) equals the same box, and frames 0 to 2 of `SIM_gt.mrc`
equal sections `z + 8 * t`.

## Params

All optional, and none is needed for this dataset. None needs `harness describe`: each is chosen from the error
the snippet raises, from the record, or from a measurement like the one above.

- `patterns` (a whole number ≥ 1). The sections each z position has. Absent: the header decides, as above. Set
  it for a raw SIM stack whose header does not say and whose record does, or to 1 to have every section as a z
  position (the raw file then opens as i1277 opens it, `tzyx` (10, 120, 512, 512)). A count that does not divide
  a stack is refused with what the header says and the counts that do.
- `pattern_order` (`pz` or `zp`). `pz`: the pattern frames of a z position follow one another (section
  `p + patterns * z` of a stack). `zp`: the z positions follow one another, one stack per pattern frame (section
  `z + nz * p`). Absent: `pz`, the order measured here and the one the BioSR raw stacks have (i645). No header
  word says it, so `zp` is set only on a measurement. The sign of a wrong order: the `c` of one z position show
  different structure, and neighbouring z of one `c` do not follow one another in depth. Refused on a file that
  has one section per z position.
- `timepoints` (a whole number ≥ 1). The time points, for a file whose header does not say (0 or 1 at byte 180)
  and whose record does. A count that does not divide the sections is refused with the counts that do.
- `sequence` (`ztw`, `zwt`, `wzt`, `tzw`, `twz` or `wtz`). The order in which z positions, time points and
  wavelengths interleave, the fastest first. Absent: the header's image sequence. The pattern frames go where z
  is in it. Set it only where the header does not say or a measurement contradicts it.

## Errors that list the choices

- A header that names z positions and not the pattern frames: `ValueError`, `Set patterns to 1 (z = 120) or 15
  (c = 15, z = 8)`.
- `patterns` or `timepoints` that do not divide: `ValueError` with the counts that do and what the header names
  (`patterns 7 does not divide the 120 sections of one stack ...; its header names 10 time points (int16 at byte
  180), 1 wavelength (at 196), the image sequence 0 = ZTW, z positions fastest (at 182), 8 at byte 98 (the z
  positions of a stack, in a raw SIM file), and 5 and 3 at bytes 164 and 166 (its phases and orientations). The
  counts that divide them: 1, 2, 3, 4, 5, 6, 8, 10, 12, 15, 20, 24, ... (patterns)`).
- `pattern_order` or `sequence` with another value: `ValueError` with the values and what each means.
- A header that does not name the order of z, t and w: `ValueError` with the six orders.
- A member that is not in the zip: `KeyError` naming the zip's members that end in `.dv`, `.mrc`, `.mrcs`,
  `.rec` or `.st`. A glob that matches nothing or several files: `ValueError` with the same list or the matches.
- A file that is not of the dialect, or has a pixel type or an axis order this snippet does not read:
  `ValueError` with the header values it found and what is supported.

## Known limits

- **`c` is 15 raw frames, not colours.** Each is a striped image of the sample; their mean is the wide-field
  image. The snippet returns them as stored and combines nothing.
- **A deflated member costs its packed bytes up to the frame read, in every job**: 311 MB for the last frame of
  a raw file of this cell, 287 MB for the reconstruction's, and Zenodo limits the requests of an address (a
  request for every 8 MiB). Members of other cells are up to 944 MB inflated.
- The pattern order `pz` is a default that no header word confirms. It was measured on the three files of
  `Cell_004` only; `Cell_001` was opened, not measured. The order of the reconstruction's z against the raw's
  rests on the weak measurement above, and the pairing of time points on the headers.
- A file with several wavelengths and pattern frames is refused. `patterns` with wavelengths, `zp`, `timepoints`,
  the sequences other than `ZTW`, big-endian files, pixel types 0 and 1, stored members, plain URLs, globs, an
  extended header, a wrong CRC and the header forms above were tested on synthetic files only (9 tests over the
  harness's range server, not part of the pull request, which may add nothing outside this directory).
- The raw stacks (512 x 512 pixels of 61.18 nm) and the reconstruction (1024 x 1024 of 30.59 nm) cover the same
  field on different grids; the snippet resamples nothing, so they are separate arrays, not a raw and its label.
- The swapped header is recognised by the stamp at byte 98 and read on the one assumption that all its int16
  words are swapped alike. The extended header is skipped: the time step is not reported.
- i1277's own dataset (a DeltaVision `.dv` on DataverseNO) was not read again with this snippet. Its code path
  is unchanged where the header's word at 98 does not divide a stack; a `.dv` whose word there happens to
  divide it into a count the words at 164 and 166 do not name is refused with `patterns` 1 as a choice.
- One file per array; a glob must match one file. Axis orders other than 1 2 3 and the unset 0 0 0 are refused.

## Example

`examples/zenodo-13994464-biotisr-3d-factin-sim.yaml`: `RawSIMData_level_01.mrc` and `SIM_gt.mrc` of `Cell_004`
(the record's sample), each one raw array, no params, no labels.

`harness smoke`:

```
ok: true
shapes.raw: [[10, 15, 8, 512, 512], [10, 8, 1024, 1024]]
shapes.labels: []
warnings: ["raw 1: dtype float32 is not the record's ['uint16']"]
errors: []
bytes_fetched: 5380161
```

The warning is `SIM_gt.mrc`, the record's `target` array (float32), listed among the raws.

`harness crop --n 4 --seed 1` made four crops with no errors and the same warning, all from the raw file: frames
0, 4, 8 and 1 (`c` 10, 14, 3 and 9; z 1, 0, 3 and 2; `source_access: file`), 248,649,793 bytes in about 10
minutes, most of them spent waiting where Zenodo answered 429. Each crop is 15.7 um across and shows actin
filaments in the noise of the low excitation level. `harness verify` reported only `crop.json has no licence` for
each, because the record block of the issue carries no licence; it found nothing else.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
