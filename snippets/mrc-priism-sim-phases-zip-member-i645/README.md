# mrc-priism-sim-phases-zip-member-i645

Reads one MRC file of the **Priism/IVE dialect** that is a member of a zip, or a plain URL: the header that
DeltaVision and structured-illumination (SIM) microscopes write. One URL per array: `<zip url>::<member>`, a
file's own URL (https, `s3://` public buckets), or a glob (`<zip url>::<glob>`, `<dir url>/::<glob>`) that matches
exactly one file.

It was written for `zenodo-14903845-biosr-llssim-lysosome` (BioSR for LLS-SIM, lysosomes), which the MRC2014
readers of this repository present wrongly in two ways:

1. **The pixel spacing is in micrometres.** The dialect has no cell: bytes 40-51 are the spacing along x, y and z
   in micrometres per pixel. Read as an MRC2014 cell in Angstrom, `0.0926` becomes 0.00926 nm; it is 92.6 nm.
   This snippet reports `voxel_size_nm` as 1000 times the three floats, z included.
2. **A raw SIM stack is not a zyx volume.** `Raw_LLS_SIM_SNR<k>.mrc` has 453 sections, which are 151 z positions
   of 3 illumination phases each, stored phase fastest: section `3 z + p` is phase `p` of z position `z`. It is
   returned as `czyx` (3, 151, 512, 512) with the phases as `c`, or one phase as `zyx` (`phase`).

`GT_LLS_SIM.mrc`, the reconstruction (151 sections), is `zyx` as stored and needs only the first.

## What it reads

- **The dialect.** A file is taken for Priism/IVE by the int16 `-16224` (`0xC0A0`) at byte 96, which also gives
  the byte order (`a0 c0` little-endian, `c0 a0` big-endian). These files have no `MAP ` at byte 208 and no
  machine stamp. A file without the stamp is refused, saying what is at byte 96 and whether the file is MRC2014
  (`MAP `), whose cell is in Angstrom and which the `mrc-zip-member` readers read. Nothing is guessed about the
  unit: the stamp decides.
- **Header.** Parsed by the snippet from the first 1024 bytes: `nx`, `ny`, the number of sections and the pixel
  type (bytes 0-15), the spacing (40-51), the axis order (64-75: 1 2 3, or 0 0 0 for unset), the size of the
  extended header (92), the two int16 words these files use for the z positions (98) and the sections per
  position (164), and the numbers of time points (180) and wavelengths (196). Data starts at `1024 +` the
  extended header, which is skipped. A file shorter than its header says is refused at open.
- **Pixel types.** 0 → uint8 (unsigned in this dialect), 1 → int16, 2 → float32, 6 → uint16, returned in native
  byte order with no value changed. Others (complex 3 and 4, 5, 7) are refused with this list.
- **Axes.** `zyx`: sections of `ny` rows of `nx` pixels as stored (row 0 is the first stored row). With phases,
  `czyx`: `c` is the phase, in the order the sections of one z position are stored, and `z` the z position.
- **Voxel size.** x, y and z in nm: the header's micrometres per pixel times 1000, to the 7 significant digits a
  float32 holds (`0.0926` → 92.6, `0.06173334` → 61.73334, `0.3906` → 390.6). The grid words `mx my mz` are not
  used (they are 1 1 1 in these files). z is the step between z positions, whatever the sections per position.
  `None` when x or y is not a positive number; z is left out when only z is not.
- **Transport.** `io.open` first. A stored (uncompressed) member and a plain URL are read by range requests:
  opening costs the header's block, a read the rows it asks for, and `access` is `chunk`. A deflated member
  cannot be read by range (`NeedsFetch`), nor can a file whose server ignores Range: the file is staged whole
  with `io.fetch` when the array is opened and read from the staged copy, `access: file`. Deflate has no index,
  so no part of such a member can be had for less through `io`. The members of this dataset are deflated.
- **Reads.** `read` returns the region it is asked for: for each section, rows `y0..y1` in one seek and read (one
  byte range when read by range), with `x` cut locally. Ints, slices with steps and negative steps are taken as
  numpy takes them; an axis given as an int is dropped from the result. An int outside the array is an
  `IndexError`, an axis the array does not have a `ValueError`.

## The phases

How many sections a z position has is taken from the header where it says so. Both files of the example carry
two int16 words that standard Priism leaves unused for an ordinary image:

| member | sections | int16 at 98 | int16 at 164 | read as |
|---|---|---|---|---|
| `Cell_001/Raw_LLS_SIM_SNR1.mrc` | 453 | 151 | 3 | `czyx` (3, 151, 512, 512) |
| `Cell_001/GT_LLS_SIM.mrc` | 151 | 151 | 1 | `zyx` (151, 768, 768) |

The pair counts only when both are positive and multiply to the file's sections; any other header gives one
section per z position, the file as stored. `phases` overrules the header either way.

**Phase fastest** is not stated in the record and was measured on `Cell_001/Raw_LLS_SIM_SNR1.mrc` (the authors'
code could not be read from the job: `github.com` is not among its hosts):

- The illumination pattern is in the data: the first-order band of the three sections of a z position
  (`s0 + s1 e^(2πi/3) + s2 e^(4πi/3)`, summed over 23 z positions) peaks at 58 cycles across the 512 rows, a
  stripe period of 8.83 pixels (817 nm) along y, 205 times the median of the spectrum.
- At that frequency the pattern's phase steps by -114.5°, -114.2° and -131.0° from section `3z` to `3z+1`, to
  `3z+2` and on to `3z` again (circular means over z = 20..130, concentration 0.94 to 0.95): three phases a third
  of a period apart. Between the same phase of neighbouring z positions (`3z` and `3z+3`) it steps by -0.2°
  (concentration 0.96).
- The mean of each triple, which is the widefield image of its z position, correlates with the same section of
  `GT_LLS_SIM.mrc` at 0.81 (per z, on 64 x 64 block means; 0.89 over the volume). With the sections split the
  other way, three runs of 151, it is 0.40. Shifting the triples against the GT by one z position lowers 0.81 to
  0.73, and flipping z, y or x to 0.43, 0.23 and 0.39.
- Consecutive sections correlate alike everywhere (0.90 across sections 150/151 and 0.65 across 301/302, as
  their neighbours do): the stack has no seam where a second run of z would start.

## Params

Both optional, and neither is needed for the files of the example. None needs `harness describe`: each is chosen
from the record, or from the error the snippet raises.

- `phases` (a whole number ≥ 1). The sections each z position has, one per illumination phase, phase fastest.
  The array is `czyx` (phases, sections / phases, ny, nx); `phases: 1` is the file's sections as `zyx`.

  Absent, the header decides as above. Set it for a raw SIM stack whose header does not say: the record's array
  entry or notes give the count (`453 = 151 x 3 planes`, `W x H x Z x phases`), and a raw array whose shape is a
  multiple of its reconstruction's z is the sign that one is needed. A count that does not divide the sections
  is refused with what the header says and the counts that do
  (`phases 2 does not divide this file's 453 sections of 512 x 512; its header names 151 z positions of 3
  sections each (phases: 3). The counts that divide them: 1, 3, 151, 453`).

- `phase` (a whole number from 0). One phase, in stored order, alone as `zyx` (sections / phases, ny, nx).
  Absent: all phases, as `c`. Choose it only where a consumer wants a plain volume on the raw grid: one phase is
  the sample under one position of the stripes, so it carries the stripe pattern, and the three do not differ in
  kind (any of 0, 1, 2 serves). The widefield image is the mean over `c`, which a reader does not compute. A
  phase the file does not have is refused with those it has (`phase can be 0, 1, 2`); on a file with one section
  per z position only 0 or absent is taken.

Any other value of a param is refused.

## Errors that list the choices

- A member that is not in the zip: `KeyError` naming the zip's members that end in `.mrc`, `.mrcs`, `.dv`,
  `.rec` or `.st`, the first 100 and their count.
- A glob that matches nothing: `ValueError` with the same list (of the zip, or of the directory index). A glob
  that matches several files: `ValueError` naming the matches.
- `phases` that does not divide the sections, `phase` outside the phases: `ValueError` as quoted above.
- A file that is not of the dialect, or has a pixel type, an axis order, time points or wavelengths this snippet
  does not read: `ValueError` with the header values it found and what is supported.

## Known limits

- Every deflated member bound is downloaded whole when its array is opened, before any read: 94 MB for a raw
  stack of this dataset and 333 MB for a GT volume. Zenodo limits the request rate, and the two members of the
  example took 7 minutes on a cold cache.
- The two header words (98, 164) are the use these files make of the header, seen in one raw stack and one
  reconstruction of one cell and not documented anywhere the job could read. The snippet believes them only when
  they multiply to the sections; the phase order was measured on that one raw stack. The other members
  (`Cell_001..022`, `SNR1..5`) were listed, not read.
- Phase fastest is the only order read. A stack stored z fastest (all z of phase 0, then phase 1, ...) would be
  returned with its planes mixed; nothing in a header tells the two apart, and the measurement above is how to.
- One count per z position. A stack with several pattern orientations as well (3D-SIM: orientations x phases)
  has an order of its own for them, which this snippet does not know and was not written on.
- Files with more than one time point or wavelength are refused: their sections interleave in one of three
  orders the header names, and none was at hand to test.
- z is the step between z positions as the header gives it. In these lattice light-sheet stacks that is the
  sample-piezo step in the skewed frame (the record: the stacks are not deskewed), not a depth along the
  detection axis. The snippet does not deskew.
- The raw stack (512 x 512 pixels of 92.6 nm) and the reconstruction (768 x 768 of 61.73 nm) cover the same field
  on different grids; the snippet resamples nothing, so they are separate arrays, not a raw and its label.
- One file per array; a glob must match one file. Axis orders other than 1 2 3 and the unset 0 0 0 are refused.
  The extended header is skipped, not parsed.
- Only pixel types 6 (uint16) and 2 (float32), little-endian, in deflated zip members were read from real data.
  Types 0 and 1, big-endian files, stored members, plain URLs, globs, an extended header and `phases` on a header
  that states nothing were tested on synthetic files.

## Example

`examples/zenodo-14903845-biosr-llssim-lysosome.yaml`: `Cell_001` of `LLS SIM dataset of Lysosome.zip`, the GT
volume and the lowest-SNR raw stack, no params.

| member | header | read as |
|---|---|---|
| `Cell_001/GT_LLS_SIM.mrc` | 768 x 768 x 151, type 2, spacing 0.06173334 / 0.06173334 / 0.3906, words 151 and 1, wavelength 642 | `zyx` (151, 768, 768) float32, x = y = 61.73334 nm, z = 390.6 nm |
| `Cell_001/Raw_LLS_SIM_SNR1.mrc` | 512 x 512 x 453, type 6, spacing 0.0926 / 0.0926 / 0.3906, words 151 and 3, wavelength 642 | `czyx` (3, 151, 512, 512) uint16, x = y = 92.6 nm, z = 390.6 nm |

`harness smoke`:

```
ok: true
shapes.raw: [[151, 768, 768], [3, 151, 512, 512]]
warnings: ["raw 0: dtype float32 is not the record's ['uint16']"]
errors: []
```

The warning is the GT volume, the record's `target` array (float32), listed among the raws. On a cold cache the
two members cost 427,985,858 bytes (staged: 356,254,720 and 237,503,488); the run above read them from the cache.

Read whole through the snippet and compared with the staged files read with numpy:

- the raw's `[c, z]` equals section `3 z + c` for all 453 sections (values 28..372, each phase's mean 101.1 to
  101.3: camera counts on an offset of about 100, as the record's 35..345 sample says); `phase: 0, 1, 2` each
  equal every third section; `phases: 1` equals the file as stored;
- the GT equals the file's 151 x 768 x 768 float32 values (-3621.5..27630.4).

`harness crop --n 4` made four crops, all from the raw stack (z 54, 56, 57, 77; phases 0 and 2), each 23.7 µm
across. `harness verify` reported only `crop.json has no licence` for each, because the record block of the
issue carries no licence; it found nothing else.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
