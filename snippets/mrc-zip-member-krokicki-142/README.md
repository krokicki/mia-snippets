# mrc-zip-member-krokicki-142

Reads one MRC file (MRC2014) that is a member of a zip, or a plain URL: a volume, or a stack of 2D images such
as the particle stacks CryoSPARC writes. Exactly one URL per array, `<zip url>::<member>` or a file's own URL
(https, `s3://` public buckets). No globs: a dataset of many stacks binds each file as its own raw.

Written for `zenodo-17066236-cryo-ief-simulated-particles`: 288 particle stacks (1000 x 200 x 200, float32)
that are deflate-compressed members of one 42.9 GB zip. `mrc-http-3` reads an MRC by range requests only and
stops at such a member with `NeedsFetch`.

## What it reads

- **Transport.** `io.open` first. A stored (uncompressed) member and a plain URL are read by range requests:
  opening costs the header's block, a read the rows it asks for, and `access` is `chunk`. A deflated member
  cannot be read by range (`NeedsFetch`), nor can a file whose server ignores Range: the file is staged whole
  with `io.fetch` when the array is opened and read from the staged copy, `access: file`. That costs the
  member's compressed size once per dataset cache (149 MB for each stack of the example) and nothing after.
  Deflate has no index, so no part of such a member can be had for less through `io`.
- **Header.** The 1024-byte header is parsed by the snippet: `nx, ny, nz`, `mode`, `mx, my, mz`, the cell,
  `mapc/mapr/maps`, `ispg`, `nsymbt`, `imodStamp`/`imodFlags` and `MACHST`. Data starts at `1024 + nsymbt`
  (an extended header is skipped). Byte order is `MACHST`'s (`0x44` little, `0x11` big); a file that leaves it
  unset is read in the order that gives a known mode. A file shorter than its header says is refused at open.
- **Modes.** 1 → int16, 2 → float32, 6 → uint16, 12 → float16, returned in native byte order with no value
  changed. Mode 0 is int8 as MRC2014 defines it, except in a file with the IMOD stamp, whose mode 0 holds 8-bit
  data and is returned as uint8 0..255 (stored + 128 when `imodFlags` bit 0 says the bytes are signed), as
  `mrc-http-3` does. Other modes are refused, with the list of these.
- **Axes.** `zyx`: `nz` planes of `ny` rows of `nx` pixels, as stored (row 0 is the first stored row).
- **Reads.** `read` returns the region it is asked for: for each plane, rows `y0..y1` in one seek and read
  (one byte range when read by range), with `x` cut locally. Ints, slices with steps and negative steps are
  taken as numpy takes them; an axis given as an int is dropped from the result. An int outside the array is an
  `IndexError`, an axis the array does not have a `ValueError`.
- **Voxel size.** cell (Å) / `m` (`n` when `m` is 0), in nm, to the 7 significant digits a float32 cell holds;
  `None` when a cell dimension it needs is 0. For a stack (see `stack`) only `y` and `x` are given: z counts
  images, and its step in the header is no size.

## Params

- `stack` (optional, `true` or `false`). Whether z is the index of independent 2D images (particle images, a
  tilt series) instead of depth. It changes `voxel_size_nm` only: `true` leaves z out, `false` reports z from
  the header's cell. No pixel is changed and the axes stay `zyx`.

  Absent, the header's space group decides: `ISPG` 0 is an image stack in MRC2014, any other value a volume.
  Writers do not keep to that, so the binding overrules it:
  - CryoSPARC particle stacks carry `ISPG` 0 in some files and 1 in others, and a z cell of `nz` pixels either
    way. In the example dataset `downsample/batch_000000_downsample.mrc` has `ISPG` 0 and
    `restack/batch_0_restacked.mrc` has `ISPG` 1; both are stacks of 1000 particle images. Set `stack: true`.
  - Old IMOD versions wrote volumes with `ISPG` 0. Set `stack: false` for a tomogram whose `voxel_size_nm`
    comes back without z.

  How to choose it, without looking into the file: from the record. A stack is what `imaging.dimensionality:
  2D` with a `zyx` array means, what the array's notes say ("z is the particle index"), what a particle table
  beside the files implies (a CryoSPARC `.cs` or a RELION `.star` that addresses images as index and file), and
  what the extension `.mrcs` means. A tomogram, a density map or a FIB-SEM volume is not one. What the snippet
  made of a file is in the `voxel_size_nm` that `harness describe --binding` and each `crop.json` report: with
  a z entry it was read as a volume, without one as a stack. Give the evidence in the binding's `reasons`.

  Any other value is refused.

## Errors that list the choices

- A member that is not in the zip (a misspelt name, or a glob): `KeyError` naming the zip's members that end in
  `.mrc`, `.mrcs`, `.rec`, `.map`, `.st` or `.ali`, the first 100 and their count.
- A file that is not an MRC, or has a mode this snippet does not read: `ValueError` with the header values it
  found, the supported modes, and the bytes where MRC2014 has `MAP `.
- More than one URL: `ValueError`; each file is its own array.

## Known limits

- Every deflated member bound is downloaded whole when its array is opened, before any read: a binding with
  all 288 stacks of the example dataset costs 42.9 GB at `harness smoke`. Bind as many as the job's byte cap
  and time allow; one stack holds 1000 images.
- An image smaller than the crop (200 x 200 here) is cropped whole by the harness, one crop per plane.
- One file per array: files are not joined along z, and no glob is expanded.
- Only `mapc/mapr/maps = 1 2 3` (x fastest); other axis orders are refused. Complex modes (3, 4) and mode 101
  are refused. Extended headers are skipped, not parsed.
- Mode 0 without the IMOD stamp is read as int8; there is no param for unsigned bytes in an un-stamped file
  (`mrc-http-3` has `mode0` for that, over range requests). Only mode 2 was read from real data here; the
  other modes, big-endian files, stored members and plain URLs were tested on synthetic files.
- `stack` is the binding's claim: the snippet cannot check it against the pixels.
- No labels: the particle tables of the example dataset (`.cs`: poses, shifts, class ids per particle) are not
  images or coordinates, and this snippet does not read them.

## Example

`examples/zenodo-17066236-cryo-ief-simulated-particles.yaml`: two of the dataset's 288 stacks, one of each
layout, both with `stack: true`:

| member | header | read as |
|---|---|---|
| `EMD-4608_J8/restack/batch_0_restacked.mrc` | mode 2, 200 x 200 x 1000, cell 213.4 x 213.4 x 1067 Å, `ISPG` 1 | zyx 1000 x 200 x 200 float32, y = x = 0.1067 nm |
| `EMD-0097_J38/downsample/batch_000000_downsample.mrc` | mode 2, 200 x 200 x 1000, cell 254.4 x 254.4 x 1272 Å, `ISPG` 0 | zyx 1000 x 200 x 200 float32, y = x = 0.1272 nm |

Both members are deflated (149 MB each, 160 MB staged); `harness smoke` on a cold cache fetched 298,325,248
bytes. Every plane of both files reads equal to `mrcfile`'s reading of the staged file. The images are
simulated particles under heavy noise (mean 0; values -0.96..1.01 in the EMD-4608 file and -1.81..1.69 in the
EMD-0097 file, the headers' `dmin`/`dmax`), so one crop looks like noise. The particle shows in the mean of a
stack's 1000 images: structure within 50 pixels of the centre, plain noise towards the corners.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
