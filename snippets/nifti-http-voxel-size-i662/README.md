# nifti-http-voxel-size-i662

Reads one single-file NIfTI-1 volume, uncompressed (`.nii`) or gzip-compressed (`.nii.gz`), from any URL `io`
can open (https, `s3://` public buckets), and lets the binding state the voxel size where the header's is wrong.
Exactly one URL per array.

It reads a file as `nifti-http` does (same header parsing, axes, values and access). What it adds is the voxel
size: `nifti-http` takes a unit from the binding only where the header states none, and refuses to override a
stated one. This snippet takes the unit, or the size itself, from the binding in place of a header value that
evidence outside the file shows to be wrong. It was written for a dataset of four files that state their voxel
size in three ways (see Example): pixdim right with no unit, pixdim right with the wrong unit (mm for µm), and
pixdim never filled in (1.0, no unit).

- **Header.** The 348-byte header is parsed by the snippet, with numpy and the standard library only (nibabel
  is not on the allowlist): `sizeof_hdr` for the byte order (348 little- or big-endian), `dim`, `datatype`,
  `bitpix`, `pixdim`, `vox_offset`, `scl_slope`, `scl_inter`, `xyzt_units` and the magic, which must be `n+1`.
  Header extensions are skipped: the data starts at `vox_offset`. `open_array` reads only the header: the first
  1 MiB block of the file through `io.open`, gunzipped as far as the header when the file starts with the gzip
  magic (the file's content decides, not its name).
- **Axes.** NIfTI stores x fastest, so the file is a C-order `(z, y, x)` block and the array is `zyx` with shape
  `(dim[3], dim[2], dim[1])`; a file with `dim[0] = 2` is `yx`. nibabel shows the same file as
  `(dim[1], dim[2], dim[3])`, i.e. the transpose: voxel `[z, y, x]` here is nibabel's `[x, y, z]`. The array is
  in the file's own voxel order. The qform/sform orientation is not applied.
- **Datatypes.** uint8, int8, int16, uint16, int32, uint32, int64, uint64, float32 and float64, either byte
  order, returned in native order.
- **Values.** When the header sets a scaling (`scl_slope` finite, not 0, and not the identity 1, 0), `read`
  returns `stored * scl_slope + scl_inter`, the value the NIfTI standard defines. The dtype is then float32 for
  stored 8- and 16-bit integers and float32, float64 for wider types. Without a scaling the stored dtype and
  numbers are returned. `stored_values: true` turns the scaling off.
- **Access.**
  - `.nii`: `chunk`. `read({"z": k, "y": slice, "x": slice})` fetches rows `y0..y1` of plane `k` as one byte
    range through `io`'s block cache and slices `x` locally; a range of z is that, plane by plane. On a server
    without Range the file is fetched whole and the access is `file`.
  - `.nii.gz`: `file`. A gzip stream cannot be read by range, so the first `read` stages the whole file with
    `io.fetch` and inflates it as a stream. The volume is never held in memory: a read inflates up to the plane
    it needs and keeps that one z plane. An earlier plane inflates again from the start of the file.

## Voxel size

`voxel_size_nm` is, in this order:

1. `params.voxel_size_nm`, where the binding gives it: the size itself, nothing of the header's used;
2. `pixdim[1..3]` times `params.pixdim_unit`, where the binding gives that: the header's numbers in the
   binding's unit, whatever unit the header states or leaves out;
3. `pixdim[1..3]` times the spatial unit in the header's `xyzt_units` (m, mm or µm), as `nifti-http` reports it;
4. `None`, when the header states no unit (code 0, or a code that is no length).

In 2 and 3 a pixdim that is 0, negative or not finite gives no voxel size: `None` in 3, an error in 2 that
points to `voxel_size_nm`. pixdim is float32; its shortest decimal is used (0.375 µm gives 375.0 nm).

Neither param can be checked against the file, which is why each needs its reason: the header is the thing
being contradicted. The snippet does not compare a stated size with the header's.

## Params

- `pixdim_unit` (`m`, `mm` or `um`, optional): the unit `pixdim` is in. For a file whose pixdim holds the right
  numbers and whose unit is unset or wrong. Unlike `nifti-http`'s param of the same name it overrides a unit the
  header states, so it is set only on evidence outside the header: the record's voxel size, the publication, or
  a sample that the stated unit would make absurdly large (410 voxels of 0.5 mm are 205 mm of a nano-tomography
  field of view). Say which in `reasons`.
- `voxel_size_nm` (list, optional): `[z, y, x]` in nm, `[y, x]` for a 2D file. This is the array's axis order,
  the reverse of pixdim's x, y, z. For a file whose pixdim is not the voxel size in any unit: the default 1.0 of
  a file written without calibration, or 0. Evidence as above, or the header of the file it is paired with (a
  label on its raw's grid); say which in `reasons`.
- `stored_values` (bool, optional, default false): return the stored numbers in the stored dtype, ignoring
  `scl_slope`/`scl_inter`. For an integer label whose header sets a scaling; reason required.

`pixdim_unit` and `voxel_size_nm` together are refused: the first says the header's numbers are right, the second
that they are not.

**How they are chosen, with no other tool.** Every error of the two params states what the header has. A binding
with `pixdim_unit: "?"` fails in `harness smoke` (one 1 MiB request per file) with, for the example's files:

```
CC.nii:       ... the header has pixdim z, y, x = 0.375, 0.375, 0.375 and xyzt_units spatial code 0 (no unit stated)
CS.nii:       ... the header has pixdim z, y, x = 0.5, 0.5, 0.5 and xyzt_units spatial code 2 (mm), i.e. 500000, 500000, 500000 nm
CS_Label.nii: ... the header has pixdim z, y, x = 1.0, 1.0, 1.0 and xyzt_units spatial code 0 (no unit stated)
```

Compare that with the voxel size the record or the publication gives: equal after the stated unit, no param;
equal after another unit, `pixdim_unit`; not equal in any unit, `voxel_size_nm`. Where no source outside the
header gives the voxel size, set neither and leave what the header says (or `None`): a guess is worse than
nothing. The pixdim in the error is listed in the array's axis order (z, y, x), the order `voxel_size_nm` takes.

## Known limits

- Single-file NIfTI-1 only: NIfTI-2, `.hdr`/`.img` pairs (magic `ni1`) and ANALYZE 7.5 are refused.
- x, y, z only: a file with a time or vector dimension larger than 1 (`dim[4..7]`) is refused, and so are RGB
  (datatypes 128, 2304), complex, binary and float128 data.
- Orientation is not normalised (no qform/sform reorientation, no flips), and the affine is not reported. The
  voxel size comes from `pixdim` or the binding only: a file whose sform disagrees with its pixdim is not
  noticed.
- A label must be of an integer type (SPEC §2): a label stored as floats, or an integer label with a header
  scaling and no `stored_values`, is refused by the harness.
- A truncated gzip file is only noticed when a read reaches the missing part; an uncompressed file is checked
  against the header at open.
- Random access to a `.nii.gz` costs CPU, not bytes: planes read in descending z order each restart the
  stream.
- Tested on real data for little-endian uncompressed `.nii` only (the example: float64 raws and uint8 labels,
  about 2 GB and 260 MB each, read by range). The `.nii.gz` path, big-endian files, the other datatypes, 2D
  files and scaling were tested on synthetic files over a local range server. Zip members are untested.

## Example

`examples/zenodo-23722083-xnh-white-matter-segmentation.yaml` binds the two regions of an X-ray nano-holotomography
dataset of white matter, each a float64 raw volume and a uint8 semantic label on the same grid (CC 1532 × 410 ×
410, CS 1561 × 410 × 410, zyx). The record gives the voxel size as 375 nm (CC) and 500 nm (CS) isotropic, from
the paper's Methods, and the four headers say:

| file | pixdim | xyzt_units | param | voxel_size_nm |
|---|---|---|---|---|
| `CC.nii` | 0.375 | 0 (none) | `pixdim_unit: um` | 375 |
| `CC_Label.nii` | 0.375 | 0 (none) | `pixdim_unit: um` | 375 |
| `CS.nii` | 0.5 | 2 (mm) | `pixdim_unit: um` | 500 (the header alone: 500000) |
| `CS_Label.nii` | 1.0 | 0 (none) | `voxel_size_nm: [500, 500, 500]` | 500 |

Its `snippets_commit` is the commit before this snippet's own (a binding can't name the commit that adds it); a
binding written by the worker names a commit that contains the snippet.
