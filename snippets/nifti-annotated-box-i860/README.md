# nifti-annotated-box-i860

Reads a NIfTI-1 label volume in which one value does not name a class but marks voxels that **nobody annotated**
(an "ignore" value), and the image that label belongs to. Both arrays are the **annotated box** of their file: the
smallest box that holds every label voxel whose value is not the ignore value. The frame of ignore voxels around
it is cut off both arrays by the same box, so they keep one shape and one grid, and the ignore value that is left
inside the box reads as 0 in the label.

It was written for the MemBrain-seg training patches (see Example): float64 `.nii.gz` label files holding 0,
1 (membrane) and 2, where 2 fills a frame of about a tenth of the edge on all six faces of every patch (48 to
50 % of the file's voxels) and some regions inside. Read as stored, the label has a second class that does not
exist; with 2 mapped to 0 and nothing trimmed, half of each volume would read as background over membranes that
are visible in the image.

Files are single-file NIfTI-1, gzip-compressed (`.nii.gz`) or not (`.nii`), zip members
(`<zip url>::<member>`) or plain URLs (https, `s3://` public buckets). Exactly one URL per array, no globs.

## The two arrays of a pair

- **Label array**: `urls` is the label file; `ignore_value` names the ignore value. The array is the box of the
  label file, as integers: every value as stored (after the header's scaling), except the ignore value, which
  reads as 0.
- **Image array**: `urls` is the image file; `label_url` is the url of its label file, written as the label
  array's url is, and `ignore_value` is the same number. The box is measured on the label file and cut from the
  image, which is returned in the type it stores. The two files must have the same `dim`, otherwise open fails
  and names both.

**The measurement.** `open_array` reads the label file whole (for the image array too: the shape of the box is
not known otherwise) and passes over its voxels once, a few planes at a time. It finds, along each axis, the
first and the last index at which some voxel is not the ignore value. Outside that box the file holds only the
ignore value; each face of the box holds at least one voxel that is annotated. It is measured on each file, not
computed from the shape: the frame of the example's files is 12 of 117, 16 of 160, 17 of 171, 19 of 192, 21 of
216, 22 of 225 and 25 of 253 voxels. The image file's voxels are not read at open (a deflated zip member is
staged whole there, as `io` cannot read into it by range; see Access).

The same pass checks that every value of the label file is a whole number (nothing is rounded) and counts the
values. The opened array carries what was found, beside the attributes of the contract: `box` (per axis, the
`[start, stop)` of the array in its file), `file_shape`, `label_values` (value: voxel count, of the whole label
file) and `ignored_in_box` (the share of the box that holds the ignore value, i.e. reads as 0 without having been
annotated).

## What a file is taken to say

- **Header.** The 348-byte header is parsed by the snippet, with numpy and the standard library only (nibabel is
  not on the allowlist): `sizeof_hdr` for the byte order, `dim`, `datatype`, `bitpix`, `pixdim`, `vox_offset`,
  `scl_slope`, `scl_inter`, `xyzt_units` and the magic, which must be `n+1`. Header extensions are skipped. The
  file's content says whether it is gzip, not its name.
- **Axes.** NIfTI stores x fastest, so the file is a C-order `(z, y, x)` block and the array is `zyx`; a file
  with `dim[0] = 2` is `yx`. nibabel shows the same file transposed: voxel `[z, y, x]` here is nibabel's
  `[x, y, z]`. The qform/sform orientation is not applied. Index `[0, 0, 0]` of the array is voxel
  `[box.z[0], box.y[0], box.x[0]]` of the file.
- **Stored datatypes.** uint8, int8, int16, uint16, int32, uint32, int64, uint64, float32, float64, either byte
  order.
- **Label values and dtype.** The values are those the NIfTI standard defines (`stored * scl_slope + scl_inter`
  where the header sets a scaling other than the identity, in float64). All of them must be whole numbers; one
  that is not fails at open with the planes, the count and the first such value. They are presented in the stored
  integer type for an integer file without scaling, in int32 for a float or scaled file, or in the type `dtype`
  names. Open fails when that type does not hold the file's values other than the ignore value, and names the
  types that do. The ignore value itself need not fit: it is never presented.
- **Image values and dtype.** As `nifti-http`: the stored numbers in the stored type (native byte order), or
  `stored * scl_slope + scl_inter` where the header sets a scaling (float32 for stored 8- and 16-bit integers and
  float32, float64 for wider types).
- **Voxel size.** `voxel_size_nm` from the binding where it gives one, else `pixdim[1..3]` times the header's
  spatial unit (m, mm, µm), else `None` (no unit stated, or a pixdim that is 0, negative or not finite). Trimming
  does not change it.
- **Access.**
  - `.nii.gz`: `file`. A gzip stream cannot be read by range, so the file is staged whole with `io.fetch` (kept
    in the dataset cache) and inflated as a stream. A read inflates up to the rows of the plane it needs and
    keeps that plane of the box, so further patches on the plane cost nothing. The inflater's state is kept every
    32 MiB of voxels, so a read behind the position resumes from the nearest kept state, not from the start. The
    staged file is open only during a read, so a binding of hundreds of volumes holds no file handles.
  - `.nii`: `chunk`. A read fetches the rows it needs of each plane as one byte range and slices x locally. On a
    server without Range, or as a deflated zip member, the file is fetched whole and the access is `file`.
  - In a zip, a stored member is opened by range; a **deflated member is fetched whole at open** (`NeedsFetch`).
    The example's zip deflates its members, so opening an image array there costs the image's bytes (12 to
    124 MB each).

## Params

None of them needs another tool to be chosen: the errors of `harness smoke` say what the files hold.

- `ignore_value` (int, needed by both arrays of a pair): the label value that marks unannotated voxels. A
  binding without it fails with the label file's values, their voxel counts and what lies on the faces of the
  volume, for the example:

  ```
  params.ignore_value is not set: it is the label value that marks voxels nobody annotated, which this snippet
  trims and reads as 0. ...labelsTr/cts_patch000_split0.nii.gz holds the values 0 (3619855 voxels), 1 (32409
  voxels), 2 (3425624 voxels) of 7077888 voxels; only 2 lies on the faces of the volume, as the value of an
  unannotated frame does
  ```

  A value that alone covers all faces of a volume is what a frame looks like; that it means "not annotated" and
  is not a class is the dataset's documentation to say, and `reasons` says where it is stated or how it was
  found. A value the label file does not hold fails with the same list: a file without the ignore value has
  nothing to trim and is not this snippet's (`nifti-whole-values-i648` reads such a label as it is).
- `label_url` (str, image array only, needed there): the url of the label file of this image. An image array
  without it is taken for a label and fails on its first values that are not whole numbers, with a message that
  says so. `reasons` says where the pairing of the two files comes from.
- `voxel_size_nm` (list, optional): `[z, y, x]` in nm, `[y, x]` for a 2D file; the array's axis order, the
  reverse of pixdim's. For a file whose pixdim is not the voxel size (the default 1.0 with unit mm of a file
  written without calibration). Set it only on evidence outside the header, on both arrays of a pair, and say
  which in `reasons`. A value that is not that many positive numbers fails with what the header has:
  `the header has pixdim z, y, x = 1.0, 1.0, 1.0 and xyzt_units spatial code 2 (mm)`.
- `dtype` (str, label array only, optional): `uint8`, `int8`, `uint16`, `int16`, `uint32`, `int32`, `uint64` or
  `int64`. Default: the stored integer type, or int32 for a float or scaled file. `uint8` for a binary mask
  whose values the record states. A type that does not hold the values fails at open and lists those that do.

## Known limits

- **Unannotated voxels inside the box read as background.** The box is a box; ignore voxels inside it become 0
  and cannot be told from annotated background in the label array. `ignored_in_box` says how much of the box
  that is. Over the 96 label files of the example's dataset measured so far it is 0 in 46, 0.4 % in the median,
  2.3 % on average and at most 14.6 % (see Example). A dataset where most of the box is unannotated is not
  served well by this.
- **A label without any class voxel is an all-zero array.** 17 of those 96 label files hold only 0 and 2; they
  open and read as background everywhere. The snippet does not refuse them: whether such a patch is a negative
  example or an unfinished one is not in the file.
- The label file is read and inflated whole at every open of either array of a pair (0.03 to 0.25 s for the
  example's 117³ to 253³ float64 volumes), twice per pair.
- One ignore value per binding entry. A label file that does not hold it is refused, and so is one that holds
  nothing else.
- The image is paired with its label by the binding (`label_url`); only the two `dim` are compared.
- Positions in the array are relative to the box, not to the file: add `box[axis][0]` to get the file's index.
- Single-file NIfTI-1 only: NIfTI-2, `.hdr`/`.img` pairs and ANALYZE 7.5 are refused, and so are a time or
  vector dimension larger than 1, RGB, complex, binary and float128 data. Orientation is not normalised.
- A truncated gzip file is noticed when the stream reaches the missing part (for a label file, at open).
- Tested on real data as little-endian float64 `.nii.gz` members deflated in a zip (the example). Stored zip
  members, plain URLs, uncompressed `.nii`, big-endian files, integer labels, header scaling and 2D files were
  tested on synthetic files over a local range server.

## Example

`examples/zenodo-15089686-membrain-seg-cryoet-membranes.yaml` binds four image/label pairs of the MemBrain-seg
training set (cryo-ET patches with membrane annotations; one 14.3 GB zip on Zenodo with 245 pairs, members
deflated), with `ignore_value: 2`, `dtype: uint8` on the labels and `voxel_size_nm: [1, 1, 1]`:

| pair | file | box, each axis | array | membrane | ignored in box |
|---|---|---|---|---|---|
| `imagesVal/spinach_tomo38_patch000_split0` | 225³ | [22, 203) | 181³ | 5.0 % | 2.5 % |
| `imagesTr/cts_patch000_split0` | 192³ | [19, 173) | 154³ | 0.9 % | 0 |
| `imagesTr/atty_YTC009_3_lam11_ts2_corrected_patch0_split0` | 253³ | [25, 228) | 203³ | 5.9 % | 4.9 % |
| `imagesTr/chlamy_165_patch10_split0` | 117³ | [12, 105) | 93³ | 3.6 % | 2.4 % |

Read whole through the snippet, all eight arrays equal an independent gunzip of the members cut with a box
computed by numpy (`argwhere(label != 2)`); outside that box every label voxel is 2, the labels hold only 0 and 1,
and the images are float64 as stored. `harness smoke` passes with the expected warning that the labels' uint8 is
not the record's float64 (their stored type).

96 of the dataset's 245 label files were measured through the snippet (all of `labelsVal`, and the `atty`,
`chlamy` and `cts` files, four `deepict` and one each of `polnet`, `rory` and `spinach` of `labelsTr`; Zenodo's
rate limit ended the pass). Every one holds 0 and 2, 79 of them 1 as well, and nothing else; every one is a cube
framed by the same number of voxels on all six faces, 47.7 to 49.8 % of the file. The files of the prefixes
`virly` and `hdcr` were not reached.

The binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit that
adds it); a binding written by the worker names a commit that contains the snippet.
