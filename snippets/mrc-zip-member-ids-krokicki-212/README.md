# mrc-zip-member-ids-krokicki-212

Reads one MRC file (MRC2014) that is a member of a zip, or a plain URL, as `zyx`: a volume, or a stack of 2D
images. Exactly one URL per array: `<zip url>::<member>`, a file's own URL (https, `s3://` public buckets), or
a glob (`<zip url>::<glob>`, `<dir url>/::<glob>`) that matches exactly one file.

It reads every file as `mrc-zip-member-krokicki-142` does, which it supersedes, and adds the param `ids` for a
**label volume whose ids are stored as floats**. Written for `zenodo-7739793-membrain-seg-training-patch`: a
raw tomogram patch and its label volume, both 160 x 160 x 160 float32 (mode 2, written by `mrcfile`) and both
deflated members of one zip. The label holds the class ids 0, 1 and 2 as `0.0`, `1.0` and `2.0`.
`mrc-http-3` stops at a deflated member with `NeedsFetch`. `mrc-zip-member-krokicki-142` reads both members,
but returns the label as float32, and the harness takes a label of an integer dtype only: `harness stage`
fails on it with `label dtype float32 is not an integer type`.

## What it reads

- **Transport.** `io.open` first. A stored (uncompressed) member and a plain URL are read by range requests:
  opening costs the header's block, a read the rows it asks for, and `access` is `chunk`. A deflated member
  cannot be read by range (`NeedsFetch`), nor can a file whose server ignores Range: the file is staged whole
  with `io.fetch` when the array is opened and read from the staged copy, `access: file`. That costs the
  member's compressed size once per dataset cache and nothing after. Deflate has no index, so no part of such
  a member can be had for less through `io`.
- **Header.** The 1024-byte header is parsed by the snippet: `nx, ny, nz`, `mode`, `mx, my, mz`, the cell,
  `mapc/mapr/maps`, `ispg`, `nsymbt`, `imodStamp`/`imodFlags` and `MACHST`. Data starts at `1024 + nsymbt`
  (an extended header is skipped). Byte order is `MACHST`'s (`0x44` little, `0x11` big); a file that leaves it
  unset is read in the order that gives a known mode. A file shorter than its header says is refused at open.
- **Modes.** 1 → int16, 2 → float32, 6 → uint16, 12 → float16, returned in native byte order with no value
  changed. Mode 0 is int8 as MRC2014 defines it, except in a file with the IMOD stamp, whose mode 0 holds 8-bit
  data and is returned as uint8 0..255 (stored + 128 when `imodFlags` bit 0 says the bytes are signed). Other
  modes are refused, with the list of these.
- **Axes.** `zyx`: `nz` planes of `ny` rows of `nx` pixels, as stored (row 0 is the first stored row).
- **Reads.** `read` returns the region it is asked for: for each plane, rows `y0..y1` in one seek and read
  (one byte range when read by range), with `x` cut locally. Ints, slices with steps and negative steps are
  taken as numpy takes them; an axis given as an int is dropped from the result. An int outside the array is an
  `IndexError`, an axis the array does not have a `ValueError`.
- **Voxel size.** cell (Å) / `m` (`n` when `m` is 0), in nm, to the 7 significant digits a float32 cell holds;
  `None` when a cell dimension it needs is 0 (the example's files state a cell of 0 Å). For a stack (see
  `stack`) only `y` and `x` are given.

## Params

- `ids` (optional, `true` or `false`). `true` says that the file's values are label ids (class ids, instance
  ids, a 0/1 mask) and are to be returned as integers.

  - A float file (mode 2 or 12) is returned as **int32**, each value unchanged: `2.0` is `2`. Nothing is
    rounded. A read that meets a value which is not a whole number (a fraction, NaN, an infinity, or a number
    beyond ±2^24, where float32 stops counting in ones) raises a `ValueError` that names the plane, shows up to
    8 of the values it met and says how many of the values read they were. Only the values of the region read
    are checked, so the check costs no extra bytes; a file that holds no ids fails at the first patch.
  - An integer file (mode 0, 1, 6) is returned as stored, with or without `ids`.
  - Absent or `false`: values as the file's mode stores them. That is what a raw array wants.

  How to choose it, without looking into the file: from the record. Set `ids: true` on every label array whose
  record entry is an encoding of ids (`semantic-ids`, `instance-ids`, `binary-mask`). It matters where the
  entry's `dtype` is a float (`float32`, `float16`) and does nothing otherwise, so it is safe on any label of
  ids. Leave it out on every raw array, and on a label that is not ids (a probability map, a distance map):
  this snippet returns that as float, and the harness has no integer label to make of it. An MRC header cannot
  say which of the two a float file is; its `dmin`/`dmax`/`dmean` (0, 2, 1.0878 in the example's label) are a
  hint a writer may leave unset, and the snippet does not read them.

  The array then reports dtype `int32` where the record says `float32`; `harness smoke` notes that as a
  warning (`label 0: dtype int32 is not the record's ['float32']`), not an error.

- `stack` (optional, `true` or `false`). Whether z is the index of independent 2D images (particle images, a
  tilt series) instead of depth. It changes `voxel_size_nm` only: `true` leaves z out, `false` reports z from
  the header's cell. No pixel is changed and the axes stay `zyx`.

  Absent, the header's space group decides: `ISPG` 0 is an image stack in MRC2014, any other value a volume.
  Writers do not keep to that, so the binding overrules it: CryoSPARC particle stacks carry `ISPG` 0 in some
  files and 1 in others, and old IMOD versions wrote volumes with `ISPG` 0. Choose it from the record: a stack
  is what `imaging.dimensionality: 2D` with a `zyx` array means, what the array's notes say ("z is the particle
  index"), what a particle table beside the files implies (a CryoSPARC `.cs`, a RELION `.star`), and what the
  extension `.mrcs` means. A tomogram, a density map or a FIB-SEM volume is not one. What the snippet made of a
  file is in the `voxel_size_nm` that `harness describe --binding` and each `crop.json` report: with a z entry
  it was read as a volume, without one as a stack.

Any other value of either param is refused.

## Errors that list the choices

- A member that is not in the zip: `KeyError` naming the zip's members that end in `.mrc`, `.mrcs`, `.rec`,
  `.map`, `.st` or `.ali`, the first 100 and their count.
- A glob that matches nothing: `ValueError` with the same list (of the zip, or of the directory index).
- A glob that matches several files: `ValueError` naming the matches; name one, and bind each file as its own
  array.
- `ids: true` on a file with values that are not whole numbers: `ValueError` showing the values (above).
- A file that is not an MRC, or has a mode this snippet does not read: `ValueError` with the header values it
  found, the supported modes, and the bytes where MRC2014 has `MAP `.
- More than one URL: `ValueError`; each file is its own array.

## Known limits

- Every deflated member bound is downloaded whole when its array is opened, before any read. Bind as many as
  the job's byte cap and time allow.
- `ids` is the binding's claim, checked only on the values a read returns: a float file whose values all
  happen to be whole numbers passes. It does not renumber, merge or name ids, and it says nothing about what an
  id means.
- Float ids come back as int32 whatever their range; the snippet does not pick a narrower dtype, because that
  would take reading the data (or trusting `dmin`/`dmax`) at open.
- One file per array: files are not joined along z, and a glob must match one file.
- Only `mapc/mapr/maps = 1 2 3` (x fastest); other axis orders are refused. Complex modes (3, 4) and mode 101
  are refused. Extended headers are skipped, not parsed.
- Mode 0 without the IMOD stamp is read as int8; there is no param for unsigned bytes in an un-stamped file
  (`mrc-http-3` has `mode0` for that, over range requests).
- `stack` is the binding's claim: the snippet cannot check it against the pixels.
- Only mode 2 in a deflated zip member was read from real data here. The other modes, big-endian files,
  stored members, plain URLs, directory globs and float16 ids were tested on synthetic files, where every read
  without `ids` equals that of `mrc-zip-member-krokicki-142`.

## Example

`examples/zenodo-7739793-membrain-seg-training-patch.yaml`: the record's raw and label, the whole dataset.

| member | header | read as |
|---|---|---|
| `MemBrain-seg/tomos_raw/tomo02_patch000.mrc` | mode 2, 160 x 160 x 160, cell 0 Å, `ISPG` 1, `dmin`/`dmax` -54.14 / 41.70 | raw, zyx float32, voxel size `None` |
| `MemBrain-seg/patches_labels/tomo02_patch000_lab.mrc` | mode 2, 160 x 160 x 160, cell 0 Å, `ISPG` 1, `dmin`/`dmax` 0 / 2 | label with `ids: true`, zyx int32, voxel size `None` |

Both members are deflated and staged whole, 16,385,024 bytes each: the raw is 15,168,295 bytes in the zip, the
label 167,839. `harness smoke` on a cold cache fetched 15,434,368 bytes. Both volumes, read whole through the snippet, equal `mrcfile`'s reading of the staged files
(the label after its cast to int32). `harness stage` writes the label as an int32 OME-Zarr array and
`harness check-stage` passes; the same binding without `ids` fails there with
`label dtype float32 is not an integer type`.

What the label holds, measured on the whole volume:

- ids 0, 1 and 2 and nothing else: 1,677,965 voxels of 0 (41.0 %), 380,629 of 1 (9.3 %), 2,037,406 of 2
  (49.7 %).
- Id 2 fills the outer 16 voxels on all six faces (every voxel outside `[16:144]` on each axis, so planes
  z 0..15 and 144..159 are 2 throughout) and 38,558 voxels inside. Ids 0 and 1 occur only inside.
- Id 1 lies on the dark membranes of the raw: the raw's mean under id 1 is -1.27 against 0.25 under id 0.
  With the label mirrored along z, y or x, or with two axes swapped, the two means differ by less than 0.13, so
  the label is on the raw's grid as read.

The record leaves the classes unset (the MemBrain-seg documentation names membrane, no membrane and ignore
without numbers), and the binding passes the ids on as stored. `patches_preprocessed/tomo02_patch000.mrc`, the
zip's third member, equals the raw voxel for voxel and is not bound.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
