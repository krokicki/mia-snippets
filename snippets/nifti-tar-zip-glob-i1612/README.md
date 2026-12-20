# nifti-tar-zip-glob-i1612

Reads a set of single-file NIfTI-1 volumes (`.nii.gz` or `.nii`) that are members of a zip which is itself a
member of a plain, uncompressed tar, and lays them end to end along z into one array: `zyx`
`(N * nz, ny, nx)`. It is for a deposit that ships an nnU-Net task folder (`imagesTr/<case>_0000.nii.gz`,
`labelsTr/<case>.nii.gz`, each a 2-D image stored as 512 × 512 × 1) zipped, with the zips packed into one tar:
every file is then one plane, and a label bound with the same snippet holds the same cases plane for plane.

The url is the tar's own, with no `::`. The harness cannot address a member of a zip inside a tar, so the zip
and its files are params:

```yaml
- snippet: nifti-tar-zip-glob-i1612
  urls: [https://zenodo.org/api/records/7195636/files/1channel.tar/content]
  params:
    zip: 1channel/Task015_RPE1.zip
    members: 'Task015_RPE1/imagesTr/*_0000.nii.gz'
    pair: 'Task015_RPE1/labelsTr/*.nii.gz'
```

- **Nothing is fetched whole.** The tar's 512-byte headers are walked by range reads (pax and GNU long names
  included) up to the zip that `zip` names; the zip's directory is read from the end of the zip's byte range in
  the tar; each file is read from its own bytes when `read` asks for one of its planes. `io` reads in 1 MiB
  blocks, so a header costs the block it lies in. On a server without Range the tar is staged whole
  (`NeedsFetch`).
- **The run.** File k holds the planes `k * nz .. (k + 1) * nz - 1`. z counts files (and, in a file of several
  planes, its own z inside the file's run): two neighbouring planes of different files are different images, so
  a box deeper than one plane that crosses a multiple of `nz` joins two files. With `nz` 1 every plane is its own
  image.
- **Order and pairing.** A case is the text the wildcards of `members` stand for in a member's name
  (`RPE1_001` for `Task015_RPE1/imagesTr/*_0000.nii.gz`; with several wildcards, one text each). The files are
  ordered by case, compared run by run with a run of digits as its number: `x_2` comes before `x_10`, and the
  order of the cases is the same whether `.nii.gz` or `_0000.nii.gz` follows them in the names (plain name order
  is not: `x_10_0000` sorts before `x_1_0000` and `x_1.nii.gz` before `x_10.nii.gz`). With `pair`, only the cases
  that `pair` matches as well become planes. A raw and its label that name each other's glob as `pair` therefore
  hold exactly the same cases in the same order, whatever either folder holds besides: an image without a label
  and a label without an image are left out of both. Without `pair` the pairing rests on both folders holding the
  same cases; the harness then only sees that the two arrays are equally long.
- **Header.** The 348-byte header is parsed by the snippet, with numpy and the standard library only (nibabel is
  not on the allowlist): `sizeof_hdr` for the byte order, `dim`, `datatype`, `bitpix`, `pixdim`, `vox_offset`,
  `scl_slope`, `scl_inter`, `xyzt_units` and the magic, which must be `n+1`. `open_array` reads the first file's
  header only, from the first 64 KiB of its member (more when that does not inflate to 348 bytes), and no voxels.
- **Axes.** NIfTI stores x fastest, so a file is a C-order `(z, y, x)` block with shape
  `(dim[3], dim[2], dim[1])`; a file with `dim[0] = 2` is one plane. nibabel shows the same file as
  `(dim[1], dim[2], dim[3])`, the transpose: voxel `[z, y, x]` here is nibabel's `[x, y, z]`. The qform/sform
  orientation is not applied. A label and its image written by the same tool with the same `dim` are on the same
  grid here.
- **Values and dtype.** Without `dtype` the values are those the NIfTI standard defines, in the files' own
  type: the stored numbers in native byte order, or `stored * scl_slope + scl_inter` as float32 (float64 for
  stored types wider than 16 bit) where the header sets a scaling (`scl_slope` finite, not 0 and not the
  identity 1, 0). With `dtype` they are presented in that integer type, and every value of a file is checked
  when the file is decoded: one that is not a whole number (0.5, NaN), or that the type does not hold (300 in
  uint8), raises an error that names the file, how many values are affected, the first of them and the file's
  range, or the types that hold what the file holds. Nothing is rounded, clipped or wrapped. The check covers the
  files a read decodes, not the whole set at open: a file no read touches is not seen.
- **Every file is checked** when it is first decoded: its length and CRC against the zip's directory entry, its
  gzip stream's own CRC and length, and its shape, value type and voxel size against the first file's. A file
  that differs raises an error naming both; an array has one shape.
- **Access.** `plane` when the files hold one plane each: a member is deflate or gzip from its first byte to
  its last, so any box costs its file, which is its plane. `chunk` when they hold several: a box costs the files
  its planes lie in, each inflated whole. Decoded files are kept (the last ones read, up to 256 MiB), so the
  boxes of one plane cost one decoding.
- **Voxel size.** `pixdim[1..3]` times the spatial unit in `xyzt_units` (m, mm or µm), in nm; `None` when the
  header leaves the unit unset (code 0) or a pixdim is 0, negative or not finite. Along z it is the files' own,
  which says nothing about the distance between two files.
- **Transit failures.** Opening, and the read of one file, are tried again (waits of 2 to 64 s, eight tries)
  when they fail in transit: a transport error, a 5xx, 429 or 408 answer, a body of the wrong length. Any other
  error is raised at once.

## Params

None needs another tool to be chosen: each error lists what the tar or the zip offers.

- `zip` (needed): the zip's name in the tar as the tar spells it (`1channel/Task015_RPE1.zip`), or the end of
  that name after a `/` (`Task015_RPE1.zip`) when only one member ends so. Give the full name: the walk of the
  tar's headers then stops at the zip, and with the end of a name it goes through the whole tar, one range read
  per member. Left out or not found, open fails with `the tar's zip members: ...`.
- `members` (needed): a glob over the zip's member names, folders included (`fnmatch`: `*` also crosses `/`,
  `?` is one character, `[01]` a character set). It chooses this array's files and, by its wildcards, their
  cases. A zip may hold images and labels alike, so there is no default: left out, or matching nothing, open
  fails and lists every folder of the zip with its file counts by suffix and its first three names. Write the
  parts that differ between an image's name and its label's as text, not as wildcards
  (`.../imagesTr/*_0000.nii.gz`, not `.../imagesTr/*.nii.gz`), so that both arrays have the same cases. A glob
  that matches a file ending in neither `.nii.gz` nor `.nii` (`Task015_RPE1/*`, which takes `dataset.json`) is
  refused. One channel of a set with several channel files per case is one glob (`*_0001.nii.gz`).
- `pair` (optional): the `members` of the array this one is paired with, in the same zip. Set it on a raw and
  on its label, each naming the other's glob; say in `reasons` that it is set. No case in common fails at open
  and shows the first cases of each glob, which is how a wildcard that takes too much (`_0000` inside the case)
  shows.
- `dtype` (optional): `uint8`, `int8`, `uint16`, `int16`, `uint32`, `int32`, `uint64` or `int64`. Set it on a
  label whose files are float (the harness refuses a label that is not of an integer type, `label N: dtype
  float32 is not an integer type`), with the type that holds the record's label values (`uint8` for a mask of 0
  and 1). Leave it out on a raw. A read that meets a value the type does not hold names the types that do; one
  that meets a fraction says so, and the file is then not a label this snippet can present as integers. Say in
  `reasons` where the value range comes from.

## Known limits

- One url, the tar's; one zip of it per array. A plain zip (not in a tar) is read by
  `nifti-volumes-z-run-zip-glob-i861`, a tar.gz by neither.
- Single-file NIfTI-1 only: NIfTI-2, `.hdr`/`.img` pairs (magic `ni1`) and ANALYZE 7.5 are refused. x, y, z
  only: a time or vector dimension larger than 1 is refused, and so are RGB, complex, binary and float128 data.
- A file is held whole in memory to be decoded (its member, the gunzipped file and its values), so the snippet is
  for files of up to some hundred MB; a member longer than 2 GiB is refused at open. Zip members stored or
  deflated are read, encrypted ones and other methods are not.
- Several channel files per case (`_0000`, `_0001`, `_0002`) are not joined into a `c` axis: each channel is an
  array of its own.
- The files of one array have one shape, type and voxel size; the first file's header says which, and a file that
  differs is found when a read decodes it, not at open. The same holds for a value that `dtype` cannot present.
- Orientation is not normalised (no qform/sform reorientation, no flips); only `pixdim` reaches `voxel_size_nm`.
- `pair` makes the two arrays hold the same cases; it does not look into the files. That a label lies on its
  image's grid is the deposit's statement (the nnU-Net layout), checked for the example as its `reasons` say.
- Opening an array walks the tar up to its zip: one 1 MiB block per zip before it, plus the zip's directory and
  the first file's block. The blocks are kept for the job, so several arrays of one zip pay once.
- Tested on real data as little-endian float32 `.nii.gz` files of 512 × 512 × 1, deflated in the zips of a tar on
  Zenodo (the example). Stored zip members, uncompressed `.nii`, big-endian files, header scaling, files of
  several planes, 2-D files, differing shapes and a damaged member were tested on synthetic files only.

## Example

`examples/zenodo-7195636-brifiseg-brightfield-nuclei.yaml` binds the BriFiSeg brightfield images of four cell
lines (A549, HeLa, MCF7, RPE1) and their nucleus labels from `1channel.tar` on Zenodo (717 MB, five zips of
about 143 MB, each an nnU-Net task folder of 224 training and 48 test cases, every file a deflated `.nii.gz` of
512 × 512 × 1 float32). Eight raws, one per cell line and split, are `zyx` (224, 512, 512) or (48, 512, 512)
float32; each has its binary nucleus label as `uint8`, and the two A549 raws a second label from
`Task002_A549.zip` (background, nucleus centre, nucleus border), whose image members are byte for byte those of
`Task001_A549.zip`. Every array names its partner's glob as `pair`.

Measured through the snippet: all 1360 bound label files hold whole numbers only (0 and 1; 0, 1 and 2 in
Task002), five image and label planes equal an independent decode of their members with `zipfile` and `gzip`,
and the label outlines of the first A549 case lie on the nuclei of its image. Opening the eight raws read 4 MiB
(the blocks of the tar's headers and of the zips' directories and first files); a plane costs the 1 MiB block
or two its member lies in, an image member being about 550 kB and a label member about 20 kB. `harness smoke`
of the whole binding (18 arrays) read 19 MB in 83 s. In an earlier run Zenodo answered most range requests with
429, which `io` waits out: five to eight blocks a minute came through then.

The binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit that
adds it); a binding written by the worker names a commit that contains the snippet.
