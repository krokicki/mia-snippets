# mat73-volumes-nested-zip-glob-i912

Reads a **set of MATLAB v7.3 MAT-files (HDF5), one independent 3-D volume of the same shape per file, that are
members of a zip which is itself a member of another zip**, and presents the set as one array: the files laid
end to end along z, `zyx (N * nz, ny, nx)`. Written for DeepRock-SR-3D (DRP-215): 30,000 cubes of 100, 50 or 25
voxels a side, `uint8`, in `DeepRockSR-3D.zip` (5.5 GB), a stored member of `DRP-215_archive.zip` (15.7 GB).

No snippet read HDF5 through two zip levels: `hdf5-zip-member-krokicki-134` takes everything after the first
`::` as one member name of the outer zip, and `hdf5-dataset-zip-glob-i436` reads one 2-D dataset a file and
refuses MATLAB variables.

- **URL.** One url, the zip that holds the MAT-files: `<outer zip url>::<inner zip member>`, names as they are
  (spaces included), or a plain zip url. Not a third `::` part: `io.open` and `io.fetch` take one `::`, so the
  inner zip is what the url names and `member` says which files in it. A url with two `::` is refused with the
  url and the `member` to write instead; an inner name the outer zip does not hold is refused with the outer
  zip's files.
- **`member`.** The full name of one MAT-file in that zip, or an `fnmatch` glob over its member names (`*` also
  crosses `/`), which takes every matching file, sorted by name as strings. Nothing is skipped: every file the
  glob names is a volume of the array.
- **Files.** MAT-files of version 7.3, which are HDF5 files behind a 512-byte text header, opened with h5py.
  The volume is the dataset `key` names, or, without `key`, the file's one 3-D dataset of numbers (bool,
  integer or float). A MATLAB variable must be numeric or logical (`MATLAB_class`); MATLAB's own groups
  (`#refs#`, `#subsystem#`) are not offered. A MATLAB 5 file (v7 and older, not HDF5) is refused by name.
- **Axis order.** MATLAB writes a variable of size (rows, columns, slices) with its dimensions reversed, so the
  HDF5 dataset is (slices, columns, rows). The array is `zyx` with z = slices, y = rows, x = columns: plane z is
  MATLAB's `temp(:, :, z + 1)`, as `imshow` draws it. A dataset without the `MATLAB_class` attribute (HDF5
  written by something else) is taken as stored, (z, y, x).
- **Layout.** With N files of `(nz, ny, nx)`, plane `Z` of the array is plane `Z % nz` of file `Z // nz`: voxel
  `[z, y, x]` of file k is the array's `[k * nz + z, y, x]`. One file (a `member` that is a name, or a glob that
  matches one) is that volume alone, `(nz, ny, nx)`.
- **Values.** As stored, in the stored dtype (native byte order). A MATLAB logical is its stored `uint8`.
- **Voxel size.** `None`. A MAT-file has no place for it, and the example's files carry the one attribute
  `MATLAB_class`.
- **Access.** `chunk`: a read costs the files its planes are in and nothing else is fetched. See *What a read
  costs*.

Every file of one array has the first file's shape and dtype. `open_array` reads the first file; a file that
differs raises when a read reaches it, naming the file and both layouts.

## What the run means

This is the layout of `nifti-volumes-z-run-zip-glob-i861`, for the same reason: a crop is drawn anywhere on a
plane, and a grid of small volumes side by side would show several unrelated files in one crop.

- y and x are real everywhere: a plane of the array is one plane of one file, whole. Where the files are
  narrower than the crop, the harness crops the plane whole (100 x 100 in the example).
- z is real inside a file: planes `k * nz` to `(k + 1) * nz - 1` are file k's own slices, in order. **Plane
  `k * nz - 1` and plane `k * nz` are not neighbours in the specimen**: the last slice of one file and the
  first of the next. In the example, neighbouring planes inside `0901.mat` correlate at 0.94 and its last plane
  with the first of `0902.mat` at -0.05. A box one plane deep never crosses; a box D planes deep crosses when
  it starts in the last D - 1 planes of a file. A use that takes deep crops and must not see a joint binds the
  files one per array (`member` a file name), or takes boxes that start on `k * nz + j` with `j <= nz - D`.
- Which run of planes a file got is the order of the names, sorted as strings (`0999.mat` before `1000.mat`;
  names that are not zero-padded sort `10` before `9`). The file of plane `Z` is the `Z // nz`-th of the sorted
  matches.
- Two folders that hold the same file numbers (a volume and its downsampled version) pair file by file: file k
  of one array is file k of the other, each with its own nz. Nothing but the name order makes that pairing.

## What a read costs

Everything is read by range through `io.open(url)`, in `io`'s 1 MiB blocks, which a job keeps on disk.

- **The inner zip's directory**: once per job. The first array that names the zip reads its end record and its
  directory (5.7 MB for the example's 30,065 entries); the parsed directory is shared by the arrays of the job
  that are open on the zip (a binding's arrays are all open at once), so every further array costs no request
  and no parsing for it. An array opened after the last one on the zip was dropped parses the directory again,
  from the blocks the job has on disk.
- **A file**: one read, its local header and its data together, which is the blocks the file lies in (1 or 2
  for the example's files, which are 9 kB to 951 kB). The file is held in memory as the zip stores it; a
  deflated member (all 30,000 of the example, though their voxels are gzip chunks already) is inflated
  there and checked against the directory's length and CRC, a stored one checked the same way. A deflate
  stream cannot be read from its middle and h5py needs the whole file to open it, so a file is the smallest
  unit there is.
- **Opening an array**: the first file (for its shape and dtype). It stays open, so plane 0 costs nothing more.
- **A box**: the files its planes lie in, which are fetched if they are not open, and of each the HDF5 chunks
  the box covers: `read` hands the box to h5py, which inflates those chunks and no others. (The example's HR
  cubes are chunked 100 x 100 x 6 with the 6 along rows, so a z plane touches all 17 chunks of its file and a
  band of rows touches a few.) The files read last stay open, up to 64 MiB of them, and the last one always.
- **A deflated inner zip** cannot be read by range (`NeedsFetch`): it is staged whole with `io.fetch`, once,
  and read from the cache.

Measured on the example through this snippet, from an empty workspace: directory 5.69 MB; opening the HR, X2
and X4 arrays 2.1, 1.0 and 1.0 MB; a plane of another HR file 2.1 MB. The host delivers about 65 kB a second,
so the directory takes about 100 s and a file 15 to 30 s.

## Choosing params

No tool but this snippet and `harness list` is needed.

- **url**: `harness list <outer zip url>` prints the outer zip's members; the inner zip is one of them.
- **`member`**: bind without it (or with any name the zip does not hold) and `harness smoke` fails with what
  the inner zip holds, its folders as patterns with their file counts and sizes:

  ```
  params.member is needed: the full name of one MAT-file in <url>, or an fnmatch glob over its member names
  (`*` also crosses `/`), e.g. '<folder>/*.mat'; got None. The zip holds:
  DeepRockSR-3D/carbonate3D/carbonate3D_test_HR/*.mat (100 files, 704,197 to 947,314 B),
  DeepRockSR-3D/carbonate3D/carbonate3D_test_LR_default_X2/*.mat (100 files, 85,932 to 118,217 B), ...
  ```

  A pattern from that list is a `member` as it stands. One folder, or one size of volume, is one array: files of
  different shapes do not make one, and the sizes in the list show which folders differ. (Up to 80 patterns
  are listed.)
- **`key`**: leave it out. A file with one 3-D dataset of numbers is read by it. A file with several, or none,
  fails at open with its datasets, and so does a `key` the file does not hold:

  ```
  params.key 'volume' is not in the file; the file's datasets of numbers:
  'temp' (uint8 [100, 100, 100] as stored, MATLAB uint8)
  ```

  The dataset the first file is read by is every file's.

## Known limits

- The joint in z, above: a box deeper than one plane that crosses a multiple of nz holds planes of two files.
- Files are checked against the first when they are read, not at open, so a glob that mixes shapes fails at
  the first read that touches the odd file.
- A file is fetched whole and held in memory even for one plane; files over 512 MiB are refused. This is a
  reader for sets of small volumes. One large HDF5 file in a zip is `hdf5-zip-member-krokicki-134`'s (one zip
  level).
- 3-D datasets only: a 2-D image a file, or a 4-D stack, is refused with the file's datasets.
- The orientation of a volume is MATLAB's, as stored: nothing says which way the specimen lay, and no
  `axes` or `flip` param changes it.
- No labels were tested. A label set of the same file names reads as an array with the same layout when its
  glob matches the same number of files in the same order; a label must be stored as integers or bool.
- One url an array: one zip. Files of two inner zips are two arrays.
- On real data only deflated members of a stored inner zip were read (the example): `uint8` MATLAB variables,
  gzip chunks. Tested on synthetic files over a local range server: stored and deflated members, a deflated
  inner zip (staged whole), a plain zip url, a dataset without `MATLAB_class`, float64, `key`, regions with
  steps and descending slices across files, a member whose bytes do not match its CRC, and the errors above.

## Example

`examples/drp-215-deeprock-sr-digital-rocks.yaml`: the sandstone test split of DeepRock-SR-3D, one array per
folder of 100 files: HR `zyx (10000, 100, 100)`, the two x2 folders `(5000, 50, 50)`, the two x4 folders
`(2500, 25, 25)`, all `uint8`, voxel size `None`. Plane 0 of raw 0 is plane 0 of
`DeepRockSR-3D/sandstone3D/sandstone3D_test_HR/0901.mat`. The 2D PNGs of the dataset are read by
`png-zip-canvas-instance-masks-krokicki-56` and `png-zip-canvas-glob-krokicki-73`; the binding's reasons say why
they are not in this example and how they are bound.

Checked on `0901.mat`, read through the snippet after a plane of another file: planes 0 to 99 of raw 0 equal
h5py's read of `temp` (from the member as `zipfile` extracts it) with its last two dimensions exchanged, values
22 to 255 as the record says; the same array bound with `member` as the file's name is the same cube. The
2 x 2 x 2 block mean of that cube correlates with `0901x2.mat` at 0.999 as read (0.23 with y and x exchanged)
and its 4 x 4 x 4 block mean with `0901x4.mat` at 0.998, so a file and its downsampled versions have the same
orientation and pair by number.
