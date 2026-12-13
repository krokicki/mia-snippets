# mrc-zip-member-ids-placed-krokicki-286

Reads one MRC file (MRC2014) that is a member of a zip, or a plain URL, as `zyx`: a volume, or a stack of 2D
images. One URL per array: `<zip url>::<member>`, a file's own URL (https, `s3://` public buckets), or a glob
(`<zip url>::<glob>`, `<dir url>/::<glob>`) that matches exactly one file. A label may take a second URL, a
particle table, and is then class ids.

It reads every file as `mrc-zip-member-ids-krokicki-212` does, which it supersedes (same code for the header,
the modes, `ids` and `stack`; on synthetic files of every mode and byte order, plain, stored and deflated, the
two return the same arrays), and adds what `dataversenl-xskkqv-shrec2019-cryoet-simulated` (SHREC 2019,
simulated cryo-electron tomograms) needs:

1. **A header that sets no axis order.** `reconstruction_model_N.mrc` has a header of 1024 bytes of which four
   are not zero: `nx`, `ny`, `nz` (512 each) and mode 2. `mapc/mapr/maps` are 0 0 0, which `-212` refuses
   (`unsupported axis order mapc/mapr/maps = (0, 0, 0)`). Here 0 0 0 is read as the format's default order, x
   fastest and z slowest, like 1 2 3. Any other order is still refused.
2. **A label on a slab of its raw** (`z_offset`, `z_size`). `hitbox_N.mrc` is 200 sections of 512 x 512, drawn
   on the grid of the model the tomogram was simulated from, which is sections 156..355 of the 512 sections of
   the reconstruction. Placed at `z_offset: 156` in `z_size: 512` it is a 512 x 512 x 512 label on the raw's
   grid, zero outside the slab.
3. **Class ids from a particle table** (two urls, `classes`). `hitbox_N.mrc` gives every particle's box its own
   id, and `particle_locations_model_N.txt` has one row per particle, `class z y x` and three angles, where row
   k (from 1) is the particle of id k. With the table as a second url each box is filled with the class of its
   row instead of its id.

The hitbox ids are stored as float32 (mode 2), so the instance label takes `ids: true`, as with `-212`.

## What it reads

- **Transport.** `io.open` first. A stored (uncompressed) member and a plain URL are read by range requests:
  opening costs the header's block, a read the rows it asks for, and `access` is `chunk`. A deflated member
  cannot be read by range (`NeedsFetch`), nor can a file whose server ignores Range: the file is staged whole
  with `io.fetch` when the array is opened and read from the staged copy, `access: file`. That costs the
  member's compressed size once per dataset cache and nothing after. Deflate has no index, so no part of such
  a member can be had for less through `io`.
- **Header.** The 1024-byte header is parsed by the snippet: `nx, ny, nz`, `mode`, `mx, my, mz`, the cell,
  `mapc/mapr/maps` (1 2 3, or 0 0 0 for an unset one), `ispg`, `nsymbt`, `imodStamp`/`imodFlags` and `MACHST`.
  Data starts at `1024 + nsymbt` (an extended header is skipped). Byte order is `MACHST`'s (`0x44` little,
  `0x11` big); a file that leaves it unset, as the SHREC reconstructions do, is read in the order that gives a
  known mode. A file shorter than its header says is refused at open.
- **Modes.** 1 → int16, 2 → float32, 6 → uint16, 12 → float16, returned in native byte order with no value
  changed. Mode 0 is int8 as MRC2014 defines it, except in a file with the IMOD stamp, whose mode 0 holds 8-bit
  data and is returned as uint8 0..255 (stored + 128 when `imodFlags` bit 0 says the bytes are signed). Other
  modes are refused, with the list of these.
- **Axes.** `zyx`: `nz` planes of `ny` rows of `nx` pixels, as stored (row 0 is the first stored row).
- **Reads.** `read` returns the region it is asked for: for each plane, rows `y0..y1` in one seek and read
  (one byte range when read by range), with `x` cut locally. A section outside the file's (see `z_offset`) is
  zeros and costs no read. Ints, slices with steps and negative steps are taken as numpy takes them; an axis
  given as an int is dropped from the result. An int outside the array is an `IndexError`, an axis the array
  does not have a `ValueError`.
- **Voxel size.** cell (Å) / `m` (`n` when `m` is 0), in nm, to the 7 significant digits a float32 cell holds;
  `None` when a cell dimension it needs is 0. For a stack (see `stack`) only `y` and `x` are given. Placing
  changes nothing here. The SHREC reconstruction and hitbox headers state a cell of 0, so both report `None`;
  the record gives 1 nm.
- **The particle table** (second url). Text, one particle a line, cells separated by white space: a class name,
  then three numbers (SHREC: z, y, x in the model's voxels), then anything (SHREC: three angles). No header
  line; empty lines are skipped; any other line is refused with its number. Row k, counted from 1 over the
  rows, is the particle of id k. Only the class column is used: the positions are not painted, the volume's
  boxes are. Which url is the table is told from the files (a text file has no zero byte in its first 1024; an
  MRC header has), so the two urls may come in either order. The table is read whole at open (at most 64 MiB).

## Params

All optional. None needs `harness describe`: each is chosen from the record, or from the error the snippet
raises without it.

- `ids` (`true` or `false`). `true` says that the file's values are label ids (class ids, instance ids, a 0/1
  mask) and are to be returned as integers. A float file (mode 2 or 12) is returned as **int32**, each value
  unchanged: `2.0` is `2`. Nothing is rounded: a read that meets a value which is not a whole number (a
  fraction, NaN, an infinity, or a number beyond ±2^24) raises a `ValueError` that names the file's plane,
  shows up to 8 of the values and says how many of the values read they were. An integer file is returned as
  stored either way. Absent or `false`: values as the file's mode stores them, which is what a raw wants.

  Choose it from the record: `ids: true` on every label array whose encoding is ids (`semantic-ids`,
  `instance-ids`, `binary-mask`); it matters where the entry's `dtype` is a float and does nothing otherwise.
  Leave it out on every raw. With a particle table the values are ids by definition: `ids` is implied, and
  `false` is refused. The array then reports an integer dtype where the record says `float32`; `harness smoke`
  notes that as a warning, not an error.

- `z_offset` and `z_size` (whole numbers, set together). The array has `z_size` sections; the file's `nz`
  sections are sections `z_offset .. z_offset + nz - 1` of it, unchanged, and every other section is 0 in the
  array's dtype. y and x are not placed.

  Choose them from the record: `z_size` is the z extent of the raw the array pairs with (the raw array's
  `shape`; smoke's error `label 0 zyx [200, 512, 512] does not match raw 0 zyx [512, 512, 512] outside c` names
  both extents), and `z_offset` is what the label's `alignment_notes` say to add to z ("add 156 to z for
  reconstruction coordinates"). One without the other is refused, saying how many sections the file has; a
  pair that does not hold the file (`z_offset + nz > z_size`) is refused with the offsets that do.

- `classes` (a list; two urls only, and required there). The table's class names, as its first column writes
  them, in class id order: a voxel of id k holds the 1-based position in the list of the class of row k, and 0
  stays 0. The array is uint8 (uint16 from 256 classes). Every class the table has must be listed, so that no
  particle is dropped unseen; a listed class without rows marks nothing, so one list serves every table of a
  dataset. A whole number in the list stands for that name.

  Choose it by binding the two urls without it: the error lists the table's classes with their row counts
  (`... has 2498 rows of 12 classes: 1bxn (198 rows), 1qvr (230 rows), ...`). Put them in the record's class
  order where it gives one (`classes` of the label array), else in the error's sorted order.

- `stack` (`true` or `false`). Whether z is the index of independent 2D images (particle images, a tilt
  series) instead of depth. It changes `voxel_size_nm` only: `true` leaves z out, `false` reports z from the
  header's cell. Absent, the header's space group decides (`ISPG` 0 is an image stack in MRC2014, any other
  value a volume); writers do not keep to that (CryoSPARC, old IMOD), so the binding overrules it. Choose it
  from the record: a stack is what `imaging.dimensionality: 2D` with a `zyx` array means, what the array's
  notes say, what a particle table that addresses slices implies (a CryoSPARC `.cs`, a RELION `.star`), and
  what the extension `.mrcs` means. It changes nothing where the header states no cell, as in SHREC.

Any other value of a param is refused.

## Errors that list the choices

- A member that is not in the zip: `KeyError` naming the zip's members of that kind (those that end in `.mrc`,
  `.mrcs`, `.rec`, `.map`, `.st` or `.ali`; for a name with another extension, such as a table's `.txt`, the
  members with that extension), the first 100 and their count.
- A glob that matches nothing: `ValueError` with the same list (of the zip, or of the directory index). A glob
  that matches several files: `ValueError` naming the matches.
- `classes` missing, empty, or without a class the table has: `ValueError` with the table's classes and their
  row counts.
- `z_offset` without `z_size` or the reverse, or a pair that does not hold the file: `ValueError` with the
  file's sections and the offsets that fit.
- Values that are to be ids and are not whole numbers: `ValueError` showing the values.
- An id in the volume beyond the table's rows (or below 0): `ValueError` at the read that meets it, with the
  ids and the number of rows; the table is not this volume's.
- One url that is a text file, two urls of which not exactly one is text, `classes` with one url, more than
  two urls: `ValueError` saying what each file is.
- A file that is not an MRC, or has a mode or axis order this snippet does not read: `ValueError` with the
  header values it found, what is supported, and the bytes where MRC2014 has `MAP `.

## Known limits

- Every deflated member bound is downloaded whole when its array is opened, before any read. A SHREC
  reconstruction is 0.5 GB; bind as many tomograms as the job's byte cap and time allow.
- Placing is along z only, by whole sections, with zeros around: no y or x offset, no scaling, no flip. The
  sections outside the file are 0 whatever the file would have held there; for SHREC the simulated model has
  nothing outside its 200 sections, so 0 (no particle) is what is there.
- `z_offset` is the binding's claim; the snippet cannot check it against the raw. See the measurement below.
- The table's row order is trusted to be the ids' order (id k = row k). The snippet checks only that no id
  read is beyond the rows. It was measured on SHREC tomogram 0 (below), not on the others.
- The table's positions and angles are not used; a table without a volume of ids (points only) is not read.
  The class of a voxel where two boxes overlap is that of the id the volume stores there.
- `ids` is the binding's claim, checked only on the values a read returns. Float ids come back as int32
  whatever their range.
- One MRC file per array: files are not joined along z, and a glob must match one file.
- Axis orders other than 1 2 3 and the unset 0 0 0 are refused. Complex modes (3, 4) and mode 101 are refused.
  Extended headers are skipped, not parsed. Mode 0 without the IMOD stamp is read as int8.
- A header that sets nothing has `ISPG` 0, which reads as a stack; it states no cell either, so nothing comes
  of it.
- Only mode 2 in deflated zip members was read from real data here. The other modes, big-endian files, stored
  members, plain URLs, globs, IMOD bytes, int16 ids with a table and uint16 class ids were tested on synthetic
  files.

## Example

`examples/dataversenl-xskkqv-shrec2019-cryoet-simulated.yaml`: tomogram 0 of `shrec19_cryoet_full_dataset.zip`,
the raw and two labels on its grid, each zyx 512 x 512 x 512.

| member | header | read as |
|---|---|---|
| `full_dataset/0/reconstruction_model_0.mrc` | 512 x 512 x 512, mode 2; every other field 0 (no `MAP `, no `MACHST`, maps 0 0 0, cell 0) | raw, float32, voxel size `None` |
| `full_dataset/0/hitbox_0.mrc` | 512 x 512 x 200, mode 2, maps 1 2 3, cell 0, `ISPG` 1, `dmin`/`dmax` 0 / 2498, written by mrcfile | instance label with `ids`, `z_offset: 156`, `z_size: 512`: int32 |
| the same with `full_dataset/0/particle_locations_model_0.txt` | 2,498 rows of `class z y x` and three angles, 12 classes | semantic label with `classes`, same placing: uint8, ids 1..12 |

All three members are deflated and staged whole. `harness smoke` on a cold cache fetched 500,576,249 bytes in
22 s: the reconstruction is 497.7 MB in the zip (536,871,936 bytes staged), the hitbox volume 2.5 MB
(209,716,224 staged), the table 29 KB (87,430).

Read whole through the snippet and compared with the staged files read with numpy:

- the raw equals the file's 512^3 float32 values (range -108,767..131,581);
- the instance label equals the hitbox file cast to int32 in sections 156..355 and is 0 in sections 0..155 and
  356..511. It holds 0 and the ids 1..2498, every value a whole number; a box has 320 to 27,000 voxels (median
  3,328), and the boxes fill 23.3 % of the slab, 9.1 % of the placed volume;
- the class label equals the instance label looked up in the table, and holds 0 and 1..12.

What ties the three together, measured on tomogram 0:

- **id k is row k.** At every one of the 2,498 rows' own position (z, y, x as the table gives them, counted
  from 0, indexing the hitbox file as stored) the hitbox id is the row's number, counted from 1. With y and x
  swapped that holds for 79 rows. So a box's class is its row's.
- **the z offset.** The readme says to add 156 to the model's z for reconstruction coordinates. The noise-free
  model (`grandmodel_0.mrc`, on the hitbox grid) correlates with reconstruction sections `o .. o + 199` at
  -0.039, -0.089, -0.116, **-0.137**, **-0.137**, -0.115, -0.089, -0.046 for o = 150, 154, 155, **156**,
  **157**, 158, 159, 162 (all 200 sections, every second pixel of the central 256 x 256; dense matter is dark
  in the reconstruction): the curve is symmetric about 156.5, so
  the two grids differ by a half voxel and 156 is one of the two nearest whole offsets, the one the readme
  names. The raw's mean inside the boxes is -5,384 against -983 outside at 156.
- **no flip, no shift in y or x.** At offset 156 the correlation weakens from -0.137 to between -0.104 and
  -0.115 for a shift of one pixel in y or x, and to under 0.01 in size with the reconstruction mirrored along
  z, y or x or with y and x swapped.

Classes of the example, in the sorted order the binding uses (the record gives none), with the rows and voxels
of tomogram 0:

| id | class (PDB) | particles | voxels |
|---|---|---|---|
| 1 | 1bxn | 198 | 338,400 |
| 2 | 1qvr | 230 | 1,810,000 |
| 3 | 1s3x | 214 | 108,992 |
| 4 | 1u6g | 192 | 521,948 |
| 5 | 2cg9 | 225 | 610,736 |
| 6 | 3cf3 | 210 | 1,202,436 |
| 7 | 3d2f | 214 | 867,584 |
| 8 | 3gl1 | 207 | 205,400 |
| 9 | 3h84 | 221 | 890,112 |
| 10 | 3qm1 | 193 | 190,300 |
| 11 | 4b4t | 155 | 4,088,700 |
| 12 | 4d8q | 239 | 1,372,608 |

`harness crop --n 4` made four crops: two aimed at a label, in the slab (z 235 and 301), and two placed freely,
which fell outside it (z 81 and 506) and have empty labels. In the preview of the crop at z 235 the dark
particles lie in the marked boxes.
`harness verify` then reported only `crop.json has no licence` for each, because the record block of the issue
carries no licence; it found nothing else.

Tomograms 1-9 have the same three members under `full_dataset/<N>/` (listed, not read). That includes tomogram
9: the zip's readme and the record say its folder holds the reconstruction and projections only, but this zip
(the full dataset, published after the contest) lists `hitbox_9.mrc` and `particle_locations_model_9.txt` too.
The marks are boxes, not outlines: a hitbox is the box around a particle, so both labels
are box labels.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
