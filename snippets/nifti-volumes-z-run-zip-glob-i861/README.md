# nifti-volumes-z-run-zip-glob-i861

Reads a **set of single-file NIfTI-1 volumes of one shape, one independent 3D volume per file** (`.nii.gz` or
`.nii`), and presents the set as one array: the files laid end to end along z, `zyx (N * nz, ny, nx)`. Written
for 1,000 gzip patches of 250 x 250 x 250 `float32` in one zip (SELMA3D 2024 vessels, Zenodo 19020812).

It supersedes `nifti-volumes-grid-glob-i649`, which tiled the files side by side in y and x. A crop is drawn
anywhere on a plane, so on that grid a crop showed parts of up to four unrelated files with seams between them:
most crops where the files are a little wider than the crop, and **every** crop where they are narrower, as here
(250 wide under a 256 crop). All 16 sample crops of this dataset were such mosaics, and a reviewer rejected them.
Here y and x are one file's own, so **every plane of the array is one whole plane of one file**, and no voxel is
fill.

- **URLs.** Four kinds; the files they name follow each other in binding order, and a file named twice raises.
  - a NIfTI file, at a plain url or as `<zip url>::<member>`;
  - `<zip url>::<glob>`, every matching member of a zip, sorted by name (`io.expand`; the pattern is matched
    against the whole member path and `*` also crosses `/`). A pattern that matches nothing raises with the
    zip's folders and their file counts by suffix;
  - `<dir url>/::<glob>`, every matching file of an HTTP directory index, sorted by name. One folder per url; a
    pattern that matches nothing raises with the folder's file counts by suffix and its subfolders;
  - with `params.glob`: a **text file list**. Every url is then a list that names one file a line, in its first
    tab-separated cell, as a path below the list's own folder (a BioStudies file list,
    `<study>/Files/<name>.tsv`), and `glob` chooses among those paths, sorted by path. Rows that name the same
    path count once.
- **Files.** Single-file NIfTI-1 (`n+1`), parsed by the snippet with numpy and the standard library (nibabel is
  not on the allowlist): `sizeof_hdr` for the byte order, `dim`, `datatype`, `bitpix`, `pixdim`, `vox_offset`,
  `scl_slope`, `scl_inter`, `xyzt_units`. uint8, int8, int16, uint16, int32, uint32, int64, uint64, float32 and
  float64, either byte order, returned in native order. Whether a file is gzip is decided by its first bytes,
  not its name. Every file of one array has the first file's shape, returned dtype and voxel size; one that
  differs raises when a read reaches it, naming the file and both layouts.
- **Layout.** NIfTI stores x fastest, so a file is a C-order `(z, y, x)` block of shape
  `(dim[3], dim[2], dim[1])` = `(nz, ny, nx)`, in the file's own voxel order (nibabel shows the transpose;
  qform/sform are not applied). With N files, the array's plane `Z` is plane `Z % nz` of file `Z // nz`: voxel
  `[z, y, x]` of file k is the array's `[k * nz + z, y, x]`.
- **Axes.** `zyx` `(N * nz, ny, nx)`; 2D files (`dim[0] = 2`) are one plane each, `(N, ny, nx)`. One file gives
  the file itself, `(nz, ny, nx)`, or `yx` when it is 2D.
- **Values.** As `nifti-http`: a header scaling (`scl_slope` finite, not 0, not the identity 1, 0) gives
  `stored * scl_slope + scl_inter` as float32 (float64 for stored types wider than 16 bits or float64), each
  file with its own slope; without one the stored numbers and dtype. `stored_values: true` turns scaling off.
- **Voxel size.** `pixdim[1..3]` times the unit in `xyzt_units` (m, mm, µm), in nm, from the first file; `None`
  when the header leaves the unit unset (code 0), which is the case for the example dataset, or a pixdim is not
  positive. Along z it holds inside a file. 2D files give y and x only.
- **Access.** `chunk` for a run: a read costs the files its planes are in, and nothing else is fetched. A gzip
  stream cannot be read by range, so the first read that touches a gzip file stages it whole with `io.fetch`
  (kept in the dataset cache) and inflates it as a stream up to the planes asked for; the planes it inflates
  stay in memory (up to 32 MiB per file, the 8 files read last stay open), so further boxes on them cost
  nothing, and an earlier plane inflates again from the start of the file. A plain `.nii` is read by row range.
  A lone gzip file is `file`. `open_array` reads the listing and the first file's header: its first 1 MiB block
  at a plain url or in a stored zip member, the whole member when the zip deflated it (`NeedsFetch`), as in the
  example dataset.
- **Retries.** A step that fails in transit is tried again by the snippet, on top of `io`'s own tries of each
  request. See *Retries*.

## What the run means

- y and x are real everywhere: a plane of the array is one plane of one file, whole. A crop of one plane never
  shows two files, whatever its size and place. Where the files are narrower than the crop, the harness crops
  the plane whole (250 x 250 in the example), one position a plane.
- z is real inside a file: planes `k * nz` to `(k + 1) * nz - 1` are file k's own z, in order. **Plane
  `k * nz - 1` and plane `k * nz` are not neighbours in the specimen**: the last plane of one file and the first
  of the next. In the example, neighbouring planes inside the first file correlate at 0.99 and its last plane
  with the next file's first at -0.16. A box one plane deep never crosses; a box D planes deep crosses when it
  starts in the last D - 1 planes of a file, `(D - 1) / nz` of uniform starts (12% for 32 planes in files of
  250). Where a crop is placed is the harness's decision, not a reader's; a use that takes deep crops and must
  not see a joint binds the files one per array (below), or takes boxes that start on `k * nz + j` with
  `j <= nz - D`.
- Which run of planes a file got is the order of the urls and names (names sort as strings: `patch_1000` before
  `patch_999`). File names are not exposed; the file of plane `Z` is the `Z // nz`-th of the sorted list, which
  `harness list <url with its glob>` prints.
- One array is one set: a stain, a folder, a sample. Sets that differ in voxel size or in what they show are
  separate arrays.
- A stage plan whose patch is wider than a file holds no footprint in this array and stages nothing of it
  (`plan.split_ranges`, as read; no stage was run here): a 256 patch does not fit files 250 wide. That is the
  plan's finding about the dataset, and the files have no such patch to give; the grid of i649 made one up from
  four files.
- **Separate volumes.** An array bound to one file url is that file alone, `zyx (nz, ny, nx)`, read as
  `nifti-http` reads it. Every such array costs one header read at open (one whole file where the zip deflated
  its members).

## Retries

As in i649. `io` tries each request four times, 1, 4 and 16 s apart. Every step of this snippet that makes
requests is tried again after 2, 4, 8, 16, 32, 64 and 64 s, 8 tries and 190 s of waiting in all, when it fails
**in transit**: one of the client's transport errors (a timeout, a connection refused, dropped or cut inside a
body, the `ProxyError` of a proxy that answers 502), an HTTP 5xx, 429 or 408, or a body of the wrong length. The
steps are: a file list; a zip's or folder's listing; the first file's header at open; and, in a read, one file
(its staging or open, the check of its header, its voxels). A step is repeated whole: a staging that failed
keeps nothing, so the pieces of the file that had arrived are fetched again and count against the byte cap
twice (at most one file's size per failed try). Anything else is raised at once: a 404 or 403, the byte cap, a
host that is not allowed, and every `ValueError` of this snippet (a file of another shape, a damaged gzip
stream). A step that still fails raises `TransitFailure` with the url, the last error and the seconds spent.

## Choosing params

No tool but this snippet and `harness list` is needed.

- **Which url form.** Files in a zip: `<zip url>::<glob>`, one url per folder of the zip that is one set
  (`harness list <zip url>` shows the members), and no params. Files a publisher lists (BioStudies:
  `<study>/Files/*.tsv`): bind the list and set `glob`. Files in a folder with a stable index:
  `<dir url>/::<glob>`.
- A url glob that matches nothing raises with what the zip or folder holds, e.g. `The zip holds 4 files in 2
  folders: V/a/ (1 .json, 2 .nii.gz; the first: m.json, p0.nii.gz, p1.nii.gz); V/b/ (1 .nii.gz; ...)`.
- `glob` (file lists only): start with `'*.nii.gz'`. A pattern that matches nothing raises with every folder
  the list names and its file counts by suffix; narrow the pattern to one set when the list mixes sets. A list
  bound without `glob` raises `not a NIfTI-1 file ...: it is text ... If it is a file list, set params.glob`.
- `stored_values`: only with a reason (integer labels whose header scaling is known to be wrong, or a set where
  some files carry a scaling and others do not, which raises naming this param).
- There is no `columns`: nothing is tiled. A binding of i649 moves here by dropping it.
- Whether the files are what one array assumes is checked by the snippet: the first file at open, the others
  at read, with an error that names the file and both layouts.

## Known limits

- The joint in z, above: a box deeper than one plane that crosses a multiple of nz holds planes of two files.
- Files are checked against the first when they are read, not at open, so a set that mixes shapes fails at the
  first read that touches the odd file.
- A gzip file is fetched whole even for one plane, and where the zip deflated its members so is the first file
  of each array at open. In the example a file is 37.0 MB (C00) or 30.3 MB (C01) on average in the zip, so a
  crop job of n planes costs about n files: one draw, one file.
- Planes read in descending z order beyond what is kept in memory restart the gzip stream (CPU, not bytes).
- A host that stays away makes a read wait up to 190 s a file before it fails (*Retries*).
- Single-file NIfTI-1 only: NIfTI-2, `.hdr`/`.img` pairs and ANALYZE are refused, and so are time or vector
  dimensions larger than 1, RGB, complex, binary and float128 data.
- Orientation is not normalised and the affine is not reported; only `pixdim` reaches `voxel_size_nm`, and only
  when the header states its unit (there is no `pixdim_unit` param as in `nifti-http`).
- No labels were tested. A label set of the same file names reads as an array with the same layout when it is
  bound with a glob that matches the same number of files in the same order; nothing else pairs file k of one
  array with file k of another.
- On real data only gzip files in a deflated zip were read (the example). Tested on synthetic files over a local
  range server: stored and deflated zips, plain `.nii` (by range), big-endian, 2D files, scaling and
  `stored_values`, voxel size, a file list with `glob`, a directory-index glob, and the errors above. The
  retries are i649's code unchanged and were not run again. The dataset i649 was written for (BioStudies
  S-BIAD3281, file lists) was not read with this snippet.

## Example

`examples/zenodo-19020812-selma3d-vessels-unannotated.yaml`: the two folders of `Vessels.zip`, one array each,
500 files of `zyx (250, 250, 250)` `float32` in each: `zyx (125000, 250, 250)`, voxel size `None` (pixdim 1, 1,
1 and no unit in the headers), no scaling (scl_slope 1, scl_inter 0). All 1,000 members are deflated in the zip,
so opening stages the first file of each array.

Checked on it (2026-12-16):

- Against the files inflated whole and cut with numpy, equal in every case: planes 0, 125 and 249 and a
  32-plane box of the first file of each array; a 20-plane box over the joint of files 0 and 1 of C00 (planes
  240 to 259); rows of plane 327 (file 1, its plane 77); the array's last plane, 124999 (file `patch_0499`, its
  plane 249).
- The first file of C01 measures 3 to 65437, p50 730, p99 26470, whole numbers, no zeros: the record's sample.
- The planes of the array are the sharp ones. Of the three orthogonal sections through the middle of the first
  C00 file, the one at a fixed z shows a crisp vessel network with the stripes of a light sheet, and the two
  that hold z are blurred along it: `dim[3]` is the optical axis, as the record's `zyx` says.
- `harness smoke`: ok, no warnings, shapes `[125000, 250, 250]` twice, 64,844,853 bytes (the zip's directory and
  the first file of each array). `harness crop --n 8`: 8 of 8 made, none rejected, 261,871,219 bytes in 4
  minutes, each crop the whole 250 x 250 plane of one file (files 295, 245 and 150 of C00; 172, 188, 64, 430
  and 361 of C01), which cannot hold a seam; the two that were looked at (files 295 of C00 and 64 of C01) show
  one continuous vessel image. `harness verify` reports one error, the same for each crop: `crop.json has no
  licence`. The record block of the issue carries no licence.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
