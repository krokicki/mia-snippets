# mrc-priism-timepoints-zip-member-i812

Reads **one time point** of a time-lapse MRC file of the **Priism/IVE dialect** that is a member of a zip, or a
plain URL: the header that DeltaVision and structured-illumination (SIM) microscopes write. One URL per array:
`<zip url>::<member>`, a file's own URL (https, `s3://` public buckets), or a glob (`<zip url>::<glob>`,
`<dir url>/::<glob>`) that matches exactly one file.

It was written for `zenodo-13843183-biotisr-3d-mitochondria-wf` (BioTISR, mitochondria, 3D wide-field), whose
files no reader of this repository presents rightly:

1. **The sections are z positions x time points.** `Cell_035/RawSIMData_level_01.mrc` has 80 sections, which are
   10 time points of 8 z positions. The MRC2014 readers return them as one 80-plane z stack, so a crop with depth
   would run from one time point into the next. `mrc-priism-sim-phases-zip-member-i645` refuses a file of several
   time points. This snippet returns the z positions of one time point, `zyx` (8, 512, 512), chosen by `timepoint`.
2. **The pixel spacing is in micrometres.** The dialect has no cell: bytes 40-51 are the spacing along x, y and z
   in micrometres per pixel. Read as an MRC2014 cell in Angstrom, `0.06117647` becomes 0.0061 nm; it is 61.2 nm.
   This snippet reports `voxel_size_nm` as 1000 times the three floats, z included.
3. **`SIM_gt.mrc` has its int16 header words exchanged in pairs** (below), so a reader that looks for the
   dialect's stamp at byte 96 does not find it.

## What it reads

- **The dialect.** A file is taken for Priism/IVE by the int16 `-16224` (`0xC0A0`) at byte 96, which also gives
  the byte order (`a0 c0` little-endian, `c0 a0` big-endian), or by the same stamp at byte 98 (next point). These
  files have no `MAP ` at byte 208. A file without the stamp is refused, saying what is at bytes 96-99 and whether
  the file is MRC2014 (`MAP `), whose cell is in Angstrom and which the `mrc-zip-member` readers read. Nothing is
  guessed about the unit: the stamp decides.
- **A header with its int16 words exchanged in pairs.** The raw stacks of the example have the header as Priism
  documents it. `SIM_gt.mrc`, the reconstruction, has every int16 in the other half of its four bytes:

  | int16 of the dialect | `RawSIMData_level_01.mrc` | `SIM_gt.mrc` |
  |---|---|---|
  | 96: stamp, 98: z positions (this writer's use) | -16224, 8 | 8, -16224 |
  | 160: image type, 162: lens | 0, 101 | 101, 0 |
  | 164, 166: n1, n2 | 5, 3 | 3, 5 |
  | 180: time points, 182: image sequence | 10, 0 | 0, 10 |
  | 196: wavelengths, 198: first wavelength | 1, 525 | 525, 1 |
  | 200, 202: second wavelength, third | 488, 0 | 0, 488 |

  That is a big-endian header turned little-endian four bytes at a time: right for the int32 and float32 words
  (`nx`, the pixel type and the spacing of `SIM_gt.mrc` are in place) and wrong for pairs of int16. The snippet
  sees it by the stamp at byte 98 and then reads each int16 from the other half of its four bytes (byte `n ^ 2`).
  All of the six pairs above agree with that reading. They are every int16 word set between bytes 88 and 224 of
  the two headers but one: `SIM_gt.mrc` has 130 at byte 104, among the bytes the dialect leaves unused.
- **Header.** Parsed by the snippet from the first 1024 bytes: `nx`, `ny`, the number of sections and the pixel
  type (bytes 0-15), the spacing (40-51), the axis order (64-75: 1 2 3, or 0 0 0 for unset), the size of the
  extended header (92), the numbers of time points (int16 at 180) and wavelengths (196), the image sequence (182)
  and the z positions these files state at byte 98. Data starts at `1024 +` the extended header, which is
  skipped. A file shorter than its header says is refused at open.
- **Time points, z and wavelengths.** A word of 0 for the time points or the wavelengths counts as 1. The z
  positions of one time point and wavelength are `sections / (time points x wavelengths)`, which must be whole.
  The image-sequence word says which runs fastest through the sections:

  | word | name | section of (z, t, w) |
  |---|---|---|
  | 0 | ZTW | `z + nz * (t + nt * w)` |
  | 1 | WZT | `w + nw * (z + nz * t)` |
  | 2 | ZWT | `z + nz * (w + nw * t)` |

  With one wavelength all three are `z + nz * t`: the z positions of time point 0, then those of time point 1.
  Any other word is refused where it matters (more than one of z, t and w has several values).
- **Axes.** `zyx`: the z positions of the time point, each `ny` rows of `nx` pixels as stored (row 0 is the first
  stored row). A file of several wavelengths is `czyx`, `c` the wavelength in the header's order.
- **Pixel types.** 0 → uint8 (unsigned in this dialect), 1 → int16, 2 → float32, 6 → uint16, returned in native
  byte order with no value changed. Others (complex 3 and 4, 5, 7) are refused with this list.
- **Voxel size.** x, y and z in nm: the header's micrometres per pixel times 1000, to the 7 significant digits a
  float32 holds (`0.06117647` → 61.17647, `0.03058824` → 30.58824, `0.135` → 135.0). The grid words `mx my mz` are
  not used (they are 1 1 1 in these files). `None` when x or y is not a positive number; z is left out when only
  z is not.
- **Transport.** `io.open` first. A stored (uncompressed) member and a plain URL are read by range requests:
  opening costs the header's block, a read the rows it asks for, and `access` is `chunk`. A deflated member
  cannot be read by range (`NeedsFetch`), nor can a file whose server ignores Range: the file is staged whole
  with `io.fetch` when the array is opened and read from the staged copy, `access: file`. Deflate has no index,
  so no part of such a member can be had for less through `io`. The members of this dataset are deflated.
- **Reads.** `read` returns the region it is asked for: for each section, rows `y0..y1` in one seek and read (one
  byte range when read by range), with `x` cut locally. Ints, slices with steps and negative steps are taken as
  numpy takes them; an axis given as an int is dropped from the result. An int outside the array is an
  `IndexError`, an axis the array does not have a `ValueError`.

## The order of the sections

The record says "sections = z x 10 timepoints, order unknown". The header gives it (10 time points, 1 wavelength:
z fastest under every image sequence), and it was measured on all three members of `Cell_035`, read whole:

- **A seam at every 8th section.** The correlation of each section with the next (on block means, 128 x 128):

  | member | inside a run of 8 | across sections 8k-1 / 8k |
  |---|---|---|
  | `RawSIMData_level_01.mrc` | 0.992 to 0.997 | 0.971 to 0.973 |
  | `RawSIMData_level_02.mrc` | 0.998 to 0.999 | 0.975 to 0.978 |
  | `SIM_gt.mrc` | 0.812 to 0.949 | 0.601 to 0.625 |

  All nine seams of each file lie below every other pair. Split as runs of 10 (time fastest) the sections show no
  seam: 0.992 inside and 0.992 across in `level_01`.
- **Bleaching in steps of 8.** The section means of `RawSIMData_level_02.mrc` are 1939, 1732, 1689, ... 1641 for
  sections 0-7, then 1733, 1605, ... 1542 for 8-15, and so on down to 1152 ... 1007 for 72-79: the same profile
  through z eight sections long, ten times, lower each time. Sections 8 apart (the same z, the next time point)
  correlate more (0.989 in `level_01`) than sections 7 or 9 apart (0.986, 0.985).
- **The raw stacks and the reconstruction agree on the time points.** With the smooth background of each section
  removed (a 16 x 16 block mean) and `SIM_gt.mrc` averaged 2 x 2 onto the raw grid, every one of the 80 sections
  of `RawSIMData_level_02.mrc` matches best a reconstruction section of its own run of 8, and each run of 8
  matches its own run best (0, 1, ... 9). `RawSIMData_level_01.mrc`, the weak excitation level (values 85..277),
  tells less: 45 of its 80 sections match best inside their own run, and its runs match the reconstruction's runs
  0, 1, 2, 2, 4, 4, 6, 6, 7, 9.
- **Rows and columns are stored alike in the three files.** Without the background removed, a section of
  `RawSIMData_level_02.mrc` correlates with the same section of the reconstruction at 0.37; with y flipped, x
  flipped or the two transposed, at -0.02, 0.02 and -0.09.
- **z inside a time point is weakly told.** A wide-field section holds its neighbours' light, so a raw section
  matches the reconstruction of the next z almost as well as its own (0.430 and 0.425, background removed), and
  the best-matching reconstruction plane rises with the raw z without following it plane for plane (3, 3, 3, 4,
  4, 7, 7, 7 for z 0..7). With z reversed inside each time point the match falls from 0.366 to 0.339 (background
  kept). Nothing here contradicts the header; it is not an independent proof of the plane-for-plane z order.

## Params

One, optional in the schema and needed for a file of several time points. It does not need `harness describe`:
it is chosen from the record, or from the error the snippet raises.

- `timepoint` (a whole number from 0). The time point to return, in stored order. The array is its z positions,
  `zyx` (sections / time points, ny, nx).

  A file of more than one time point has no default, because an array holds one and the file does not say which:
  left out, the snippet answers with what the file has
  (`timepoint is not set: this file's 80 sections of 512 x 512 are 10 time points of 8 z positions (image
  sequence ZTW), and an array holds one time point; timepoint can be 0 to 9`). A time point the file lacks is
  refused the same way (`timepoint 10 is not in this file: ...; timepoint can be 0 to 9`). A file of one time
  point takes 0 or nothing.

  Which one: the record's sample and notes say how many there are (`10 timepoints per ROI`). The first, 0, is the
  least bleached. To have several time points of one file, bind the file once for each; they are staged once.

Any other value of the param is refused.

## Errors that list the choices

- `timepoint` missing or outside the file: `ValueError` as quoted above.
- A member that is not in the zip: `KeyError` naming the zip's members that end in `.mrc`, `.mrcs`, `.dv`,
  `.rec` or `.st`, the first 100 and their count.
- A glob that matches nothing: `ValueError` with the same list (of the zip, or of the directory index). A glob
  that matches several files: `ValueError` naming the matches.
- A file that is not of the dialect, or has a pixel type, an axis order or an image sequence this snippet does
  not read, or sections that are not a whole number of z positions: `ValueError` with the header values it found
  and what is supported.
- A raw SIM stack with several sections per z position: `ValueError` (next section).

## Known limits

- An array is one time point; the snippet returns no time axis (an array's axes are letters of `czyx`). The ten
  time points of a file are ten arrays of one binding.
- Every deflated member bound is downloaded whole when its array is opened, before any read: 46 MB for the two
  raw stacks of `Cell_035` together and 311 MB for its `SIM_gt.mrc` (336 to 881 MB unpacked for the other cells).
  Zenodo limits the request rate: the three members of the example took a little over two minutes on a cold cache.
- **Illumination phases are not read.** The writer of these files puts the z positions at byte 98 (8 in all
  three). A file whose sections are a multiple of that count times its time points and wavelengths has several
  sections per z position, the illumination phases of a raw SIM stack, in an order this snippet does not know
  together with time; it is refused, naming `mrc-priism-sim-phases-zip-member-i645`, which reads such a file of
  one time point. The files here are named `RawSIMData_*` but are wide-field: one section per z position. A word
  at byte 98 that does not divide the z count is ignored (standard Priism leaves it unused).
- Only one wavelength was read from real data. Several wavelengths, the three image sequences, big-endian files,
  pixel types 0 and 1, stored members, plain URLs, globs and an extended header were tested on synthetic files.
- The pair-exchanged header was seen in one file (`Cell_035/SIM_gt.mrc`). Only the int16 words the snippet uses
  are read through it; the other 59 `SIM_gt.mrc` and the other 118 raw members were listed (`harness list`: 60 cells of
  the same three names), not read.
- The plane-for-plane z order inside a time point rests on the header and on the seams, not on a match with the
  reconstruction (above). Whether z rises towards or away from the coverslip is not in the header.
- The extended header is skipped, not parsed (these files have none). The header's `min max mean` are not used:
  those of `SIM_gt.mrc` (-45657, 109821) are not the file's own (-39148, 88576).
- z is the header's step, 135 nm, which no document of the record states; x and y (61.17647 nm) are the record's
  61.2 nm.
- The raw stacks (512 x 512 pixels of 61.2 nm) and the reconstruction (1024 x 1024 of 30.6 nm) cover the same
  field on different grids; the snippet resamples nothing, so they are separate arrays, not a raw and its label.
- One file per array; a glob must match one file. Axis orders other than 1 2 3 and the unset 0 0 0 are refused.

## Example

`examples/zenodo-13843183-biotisr-3d-mitochondria-wf.yaml`: the three members of `Cell_035` of
`BioTISR_Mitochondria_3D.zip`, each with `timepoint: 0`.

| member | header | read as |
|---|---|---|
| `Cell_035/SIM_gt.mrc` | 1024 x 1024 x 80, type 2, spacing 0.03058824 / 0.03058824 / 0.135, 10 time points, 1 wavelength, sequence 0, int16 words exchanged in pairs | `zyx` (8, 1024, 1024) float32, x = y = 30.58824 nm, z = 135 nm |
| `Cell_035/RawSIMData_level_01.mrc` | 512 x 512 x 80, type 6, spacing 0.06117647 / 0.06117647 / 0.135, 10 time points, 1 wavelength, sequence 0 | `zyx` (8, 512, 512) uint16, x = y = 61.17647 nm, z = 135 nm |
| `Cell_035/RawSIMData_level_02.mrc` | the same | the same |

`harness smoke`:

```
ok: true
shapes.raw: [[8, 1024, 1024], [8, 512, 512], [8, 512, 512]]
shapes.labels: []
warnings: ["raw 0: dtype float32 is not the record's ['uint16']"]
errors: []
```

The warning is the reconstruction, the record's `target` array (float32), listed among the raws. On a cold cache
the three members cost 357,608,366 bytes (46,432,708 for the two raw stacks, 311,175,658 for `SIM_gt.mrc`;
staged: 41,944,064 twice and 335,545,344); the run above read them from the cache.

Read whole through the snippet and compared with the staged files read with numpy:

- for each member and each `timepoint` 0..9, the array equals sections `8 t .. 8 t + 7` of the file, and
  sub-regions with ints, steps and negative steps equal the same cuts of them;
- values: `RawSIMData_level_01.mrc` 85..277 (the record's sample: 86..277), `RawSIMData_level_02.mrc` 149..8503
  (the second excitation level), `SIM_gt.mrc` -39147.7..88575.6 (the record's sample: -37515.5..83148.1).

`harness crop --n 4` made four crops, all from `SIM_gt.mrc` (the largest array), each 7.8 µm across: hollow
tubes, the outer membrane of mitochondria. `harness verify` reported only `crop.json has no licence` for each,
because the record block of the issue carries no licence; it found nothing else.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
