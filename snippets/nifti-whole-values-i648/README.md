# nifti-whole-values-i648

Reads one single-file NIfTI-1 volume, gzip-compressed (`.nii.gz`) or not (`.nii`), whose values are whole
numbers, and presents it as an integer array. It is for a label that its authors stored as floats: a vessel mask
written as float32 0.0 and 1.0 reads as integers 0 and 1, which is what a label array has to be (SPEC §2). An
integer file reads as it is stored, so the images of the same dataset bind through the same snippet.

The file is a zip member (`<zip url>::<member>`) or a plain URL (https, `s3://` public buckets). Exactly one URL
per array, no globs.

- **Whole numbers only.** Every value a read decodes is checked before it is returned. A value that is not a
  whole number (0.5, NaN), or one that the integer type does not hold (300 in uint8, an infinity), raises an
  error that names the file, the plane, how many values are affected and the first of them; for a value outside
  the type it lists the types that hold what the read met. Nothing is rounded, clipped or wrapped. A file with
  fractional values is not a label this snippet can present: `nifti-http` returns such a file as the floats it
  stores.
  The check covers what is decoded, not the whole file at open (`open_array` reads no voxels): a gzip file is
  checked a whole z plane at a time, an uncompressed one over the rows of the region read. A file with one
  fractional value in a plane that is never read is not refused.
- **Header.** The 348-byte header is parsed by the snippet, with numpy and the standard library only (nibabel
  is not on the allowlist): `sizeof_hdr` for the byte order (348 little- or big-endian), `dim`, `datatype`,
  `bitpix`, `pixdim`, `vox_offset`, `scl_slope`, `scl_inter`, `xyzt_units` and the magic, which must be `n+1`.
  Header extensions are skipped: the data starts at `vox_offset`. `open_array` reads only the header: the first
  1 MiB block of the file through `io.open`, gunzipped as far as the header when the file starts with the gzip
  magic (the file's content decides, not its name).
- **Axes.** NIfTI stores x fastest, so the file is a C-order `(z, y, x)` block and the array is `zyx` with shape
  `(dim[3], dim[2], dim[1])`; a file with `dim[0] = 2` is `yx`. nibabel shows the same file as
  `(dim[1], dim[2], dim[3])`, i.e. the transpose: voxel `[z, y, x]` here is nibabel's `[x, y, z]`. The array is
  in the file's own voxel order. The qform/sform orientation is not applied, so which anatomical direction
  x, y and z are is whatever the file's affine says. Two files of one case with the same `dim` and the same
  affine are on the same grid here.
- **Stored datatypes.** uint8, int8, int16, uint16, int32, uint32, int64, uint64, float32 and float64, either
  byte order.
- **Values and dtype.** The values are those the NIfTI standard defines: `stored * scl_slope + scl_inter` when
  the header sets a scaling (`scl_slope` finite, not 0, and not the identity 1, 0; computed in float64 as
  nibabel does), the stored numbers otherwise. They are presented in
  - the stored integer type, for an integer file without scaling: the numbers as stored, in native byte order;
  - int32, for a float file or a file with scaling;
  - the type `dtype` names, whatever the file stores.
- **Access.**
  - `.nii.gz`: `file`. A gzip stream cannot be read by range, so the first `read` stages the whole file with
    `io.fetch` (kept in the dataset cache) and inflates it as a stream. The volume is never held in memory: a
    read inflates up to the plane it needs and keeps that one z plane, so further patches on the plane cost
    nothing and a later plane continues the stream. The inflater's state is kept every 32 MiB of voxels (tens of
    kB each), so a read of an earlier plane resumes from the nearest kept state before it, at most 32 MiB
    back, and not from the start of the file; a plane ahead of the position that was passed before is reached
    the same way. Only the first pass over a part of the file inflates all of it. Gzip files of several members
    and zero padding after a member are read; each member's CRC is checked when the stream reaches its end.
  - `.nii`: `chunk`. `read({"z": k, "y": slice, "x": slice})` fetches rows `y0..y1` of plane `k` as one byte
    range through `io`'s block cache and slices `x` locally. On a server without Range, or as a deflated zip
    member, the file is fetched whole and the access is `file`.
  - In a zip, a stored member is opened by range like a plain URL; a deflated member is fetched whole at open
    (`NeedsFetch`), as `io` cannot range into it.
- **Voxel size.** `pixdim[1..3]` times the spatial unit in `xyzt_units` (m, mm or µm), in nm. `None` when the
  header leaves the unit unset (code 0) and the binding does not give `pixdim_unit`, or when a pixdim is 0,
  negative or not finite. pixdim is float32; its shortest decimal is used (0.02292 mm gives 22920.0 nm).

## Params

Neither param needs another tool to be chosen: the errors of `harness smoke` and of a read say what the file
holds.

- `dtype` (optional): `uint8`, `int8`, `uint16`, `int16`, `uint32`, `int32`, `uint64` or `int64`, the integer
  type the values are presented in. Leave it out unless there is a reason: the default (the stored integer type,
  or int32 for a float or scaled file) holds any label a float32 file can number exactly. Set it to give a mask
  a smaller type when the record states its values (a binary mask of 0 and 1 as `uint8`), or a wider one when a
  read fails with `values lo..hi do not fit ...`: that error lists the types that hold the values it met. Any
  other name raises an error listing the eight. Say in `reasons` where the value range comes from.
- `pixdim_unit` (`m`, `mm` or `um`, optional): the unit of `pixdim` for a file whose `xyzt_units` does not
  state one (the array then opens with `voxel_size_nm` `None`). Set it only with evidence from the record or a
  sibling file, and say which in `reasons`. It never overrides the header: a file that states a different unit
  is refused, and the error names the header's unit.

## Known limits

- Single-file NIfTI-1 only: NIfTI-2, `.hdr`/`.img` pairs (magic `ni1`) and ANALYZE 7.5 are refused.
- x, y, z only: a file with a time or vector dimension larger than 1 (`dim[4..7]`) is refused, and so are RGB
  (datatypes 128, 2304), complex, binary and float128 data.
- A file whose values are not whole numbers is refused at the read that meets one, not at open, and a value in
  a part of the file that no read decodes is never seen (see above).
- Orientation is not normalised (no qform/sform reorientation, no flips), and the affine's translation and
  rotation are not reported; only `pixdim` reaches `voxel_size_nm`.
- A truncated gzip file is only noticed when a read reaches the missing part (an `EOFError` naming the file);
  an uncompressed file is checked against the header at open.
- The first read of a late plane of a `.nii.gz` inflates everything before it (a fraction of a second per 100 MB
  of voxels); the harness reads in ascending plane order when staging.
- A scaled 64-bit integer file is computed in float64, exact up to 2^53.
- Tested on real data as little-endian `.nii.gz` members stored in a zip (the example). Plain URLs, `.nii`,
  deflated zip members, big-endian files, header scaling, 2-D files and gzip files of several members were
  tested on synthetic files only.

## Example

`examples/zenodo-22092756-mouse-brain-micro-pcct-vessels.yaml` binds case `mouse_02` of a photon-counting
micro-CT dataset of mouse brains: the contrast-agent volume of the whole brain (int16, read as stored) and the
case's vessel mask (float32 holding 0.0 and 1.0, presented as `uint8`), both `zyx` 670 × 438 × 541 at 22.92 µm,
members of `mouse_02.zip` on Zenodo. Read whole through the snippet, both equal an independent gunzip of the
members, and the mask holds only 0 and 1. The mask of the largest case, `mouse_01` (1523 × 799 × 1048 at
10.54 µm, 5.1 GB of float32 voxels in a 33 MB member), opens the same way: the first pass to its last plane
took 6 s, planes behind the position 0.05 s each, and the seven planes read held only 0 and 1. Its `snippets_commit` is the commit before this snippet's own (a
binding can't name the commit that adds it); a binding written by the worker names a commit that contains the
snippet.
