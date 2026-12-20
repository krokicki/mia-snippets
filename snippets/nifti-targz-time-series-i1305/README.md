# nifti-targz-time-series-i1305

Reads a **time series kept as one NIfTI volume per time point in a tar.gz**: single-file NIfTI-1 members
(`.nii.gz` or `.nii`) of one tar.gz archive (or of a plain tar) at a plain URL, as one array `tzyx` in the files'
own voxel order (`tyx` for two-dimensional files). Exactly one URL per array: the archive's own. The frames are
its members, so no member is named and the url carries no `::`.

`nifti-targz-member-i650` reads one member of such an archive as a single volume with no t axis; this snippet is
for a record with time (SPEC §2: a time series is one array with a `t` axis). `nifti-http` reads a NIfTI at its
own URL.

## Which members are the frames, and in which order

- **A frame is a regular member whose name ends in `t<number>.nii.gz` or `t<number>.nii`**, the `t` at the start
  of the file name or behind `_`, `.` or `-` (`emb_fuse_t045.nii.gz`, `t7.nii`; upper or lower case). Every other
  member is passed over: `.DS_Store`, a `._<name>` AppleDouble record (macOS `tar` adds one beside every file),
  directories, links, a volume named otherwise (`..._t083_original.nii.gz`).
- **The number is the time point, and the frames are ordered by it as a whole number**, lowest first: `t030` is
  frame 0 and `t079` frame 49, `t9` comes before `t10`. This is the order in which the frames were taken, read
  from the names (SPEC §2). The order of the members in the archive is not used: it is neither time order nor
  the same in two archives of one dataset (the example's fuse archive starts t045, t038, t057, its post archive
  t076, t068, t064).
- **Frame i of a label is frame i of its raw** when both arrays have the same first time point and none is
  missing, because frame i is time point `first + i` in each. That is what pairs a label archive with its raw
  archive here: the time point in the member names (the record says which archive segments which, e.g.
  `post_t<NNN>` segments `fuse_t<NNN>`). The snippet checks what it can see of this in one archive: one member
  per time point, no time point missing between the first and the last, and `first` and `last` where the binding
  sets them. The harness refuses a label whose length along t differs from its raw's.
- **One series per array.** The frames of an array are members whose names differ in the number alone. An
  archive that holds two such sets (`a_fuse_t001.nii.gz` and `a_post_t001.nii.gz`) is refused until `members`
  chooses one.
- **The frames are one grid and one type.** Every frame's header must give the same dim, the same data type
  (after `scl_slope`/`scl_inter`, where a header sets them) and, where a voxel size is reported, the same voxel
  size as the first time point's. The error names the member that differs and both values. Byte order and
  `vox_offset` may differ from member to member.

## Params

All are optional. None needs `harness describe` or any other tool to be chosen: what an archive holds is in the
record's layout and in the snippet's errors, which list it.

- **`first`**, **`last`** (whole numbers): the time points of frame 0 and of the last frame, as the member names
  give them (`30` for `..._t030.nii.gz`). Default: the lowest and the highest the archive holds. How they are
  chosen:
  - Leave both out to read every time point of the archive. The array's length along t is then the number of
    its frames.
  - Set both, to the same values on a raw and its label, where the two archives do not hold the same time
    points (the harness then reports a label whose t length differs from its raw's), or to read a run of the
    series. Setting them where the defaults already agree, as the example does, makes a later change of an
    archive fail at open instead of pairing other frames.
  - The numbers come from the record's layout (`path_pattern`, the listed members) or from the snippet: a value
    that is not a time point of the archive fails with `... is not a time point of the archive: series <name>
    holds time points 30-79 (50)`, the runs of numbers the archive holds and their count.
  - A time point between `first` and `last` without a member fails with the missing numbers: a series with a
    hole is not read as one array, because frame i would no longer be time point `first + i`. Set `first` and
    `last` to a run without a hole.
- **`members`** (an `fnmatch` pattern; `*` crosses `/`): for an archive that holds more than one series. Of the
  members named as frames, those whose full name (`./a/x` and `a/x` are one name) fits the pattern are the
  frames. Default: all of them. How it is chosen: only when the snippet asks for it. Open the archive without it;
  where it holds several series the error lists each as its name with `<N>` for the time point, and its time
  points (`a/emb_fuse_t<N>.nii.gz: time points 1-3 (3); a/emb_post_t<N>.nii.gz: time points 1-4 (4)`): set a
  pattern that fits the names of one (`*_post_t*`). A pattern that fits no frame fails with the same list, and
  an archive with no frame at all with the names and sizes of its files (the first 200).
- **`pixdim_unit`** (`m`, `mm`, `um` or `unknown`): the voxel size is `pixdim[1..3]` in the unit the header's
  `xyzt_units` states, and `None` where it states none (code 0) or a `pixdim` is not positive. The param
  replaces the stated unit: `um` reads `pixdim` as micrometres whatever the header says (microscopy volumes are
  often written with the NIfTI default `mm`, or with no unit), and `unknown` reports no voxel size. How it is
  chosen: from the record, not from the file. Leave it out when the record's voxel size is the header's. Set a
  unit when a source (the paper, the description) gives the voxel size and it equals `pixdim` in that unit. Set
  `unknown` when the record judges the stated unit implausible and no source gives another (its `voxel_size_nm`
  is null): a voxel size the file states wins over the record's when a stage is written, so a wrong one must not
  be reported. Time has no entry in the voxel size. A reason in the binding is required.
- **`background`** (a whole number): for a label of ids whose background is not stored as 0. The stored id that
  marks "no object" is returned as 0, and every other id unchanged. ASTEC segmentations store 1 outside the
  embryo and no 0, so unset, the background is one more object and every pixel counts as annotated. How it is
  chosen: from the dataset's description of its label convention (ASTEC: the background is 1), and from what the
  label measures: `harness describe --binding` reports `fraction_nonzero` 1.0 on every plane of a label that
  stores no 0, and the id to name is the one at the volume's corners (`id_min` on a plane outside the object).
  Leave it out for a raw array and for a label whose background is 0. It is refused, at open, on an array that
  is not of an integer type. A reason in the binding is required.
- **`stored_values`** (`true`): `scl_slope` and `scl_inter` are applied when the slope is finite, not 0 and the
  pair is not 1, 0; the array is then `float32` (`float64` for stored types wider than 16 bits or float64).
  `stored_values: true` returns the stored numbers in the stored dtype instead, e.g. for an integer label whose
  header carries a scaling: a label array must be of an integer type (SPEC §2). A reason in the binding is
  required.

## How it reads

- **The walk, at open.** A tar has no index and a gzip stream starts only at its first byte, so the frames can
  be found, counted and ordered only by reading the archive from its first byte to its last: `open_array` costs
  **every compressed byte of the archive, once per job** (the example: 713,843,506 B and 23,863,998 B, 23 s and
  7 s). The walk reads each member's tar header and keeps the first 4 kB of each frame's member, which hold its
  NIfTI header; no voxel is decoded. A plain `.tar` is walked by range requests, one block per member.
- **The index.** While the archive's gzip stream is inflated it keeps the inflater's state (zlib's `copy()`:
  the 32 kB window and the bit position) every 8 MiB of inflated bytes, with the offset the state stands at. A
  `.nii.gz` member is a second gzip stream inside the first, and keeps its own states the same way, as far as it
  has been read. A read starts each stream from its nearest kept state before the bytes wanted, or from where
  its last read ended when that is nearer, so after the walk a read of any frame costs no network (`io` holds
  the blocks it fetched) and inflates 8 MiB of the archive at most plus the frame's own stream: from the
  member's first byte to the rows asked for the first time, 8 MiB at most once the frame's states reach them.
- **`read`** takes `t` as an index (one frame a read, as the harness asks; a slice of `t` is answered frame by
  frame) and returns the box it is asked for: per plane, one run of the frame's bytes from the first row wanted
  to the last, columns cut after. The planes of one read are taken in rising order, so a z-range is one pass
  over the streams.
- **Access** is `frame`: the first read in a frame inflates that frame's member up to the plane asked for, and
  later reads in the same frame start from its kept states, so what a read costs is its frame and crops
  gathered in one frame share it.
- **NIfTI.** The 348-byte header is parsed by the snippet (no nibabel): either byte order (from `sizeof_hdr`),
  datatypes uint8, int8, int16, uint16, int32, uint32, int64, uint64, float32, float64, `vox_offset`, 2 or 3
  dimensions (further dimensions of size 1 are ignored). NIfTI stores x fastest, so a member is a C-order
  `(z, y, x)` block and a frame is `zyx` = `dim[3], dim[2], dim[1]` as stored: no qform or sform is applied, and
  nothing is flipped. Whether a member is gzipped is read from its first bytes, not from its name. The dtype is
  the file's, in native byte order; a float type where the header's scaling is applied.
- **A Figshare file** is given as `https://figshare.com/ndownloader/files/<id>`, `<id>` being the file's number
  in the article's file listing (the number its download link ends in): a binding's urls are on the record's
  hosts, and a Figshare record's `download_url` is the article's page on `figshare.com`. The url is opened
  through `io` as it is given, and read there if `figshare.com` serves it. To a client that is no browser it
  answers `202`, `x-amzn-waf-action: challenge` and no body, which `io` takes for a file of 0 bytes; the snippet
  then reads the same file from Figshare's download host, `https://ndownloader.figshare.com/files/<id>`, which
  redirects to the storage. The job needs all three hosts (`figshare.com`, `ndownloader.figshare.com` and the
  storage's, here `44c1cec316ec56bca76dfd65d2882b20.r2.cloudflarestorage.com`); one that is not granted is
  `io`'s `HostNotAllowed`, which names it. Any other url on `figshare.com` (an article's page) raises and says
  what a file's address is. Every other url, `https://ndownloader.figshare.com/files/<id>` included, is read as
  it is given. As with `nifti-targz-member-i650`, the validators `io` records for a `figshare.com` url are what
  `figshare.com` answered (no `ETag`, no `Last-Modified`, size 0), so a changed archive is not noticed through
  them; a binding whose url is on `ndownloader.figshare.com` records the archive's own.
- **Several gzip members, a cut file, a server without Range.** A stream that is several gzip streams one after
  another is read as their concatenation, and zero padding behind the last is ignored. An archive whose gzip
  stream is cut short fails at open. A frame whose own stream is cut gives the rows before the cut, and a read
  of rows from the cut on fails with `the gzip stream is cut short`, naming the member; a `.nii` member shorter
  than its header says fails at open. Where `io.open` or a range read raises `NeedsFetch`, the archive is staged
  whole with `io.fetch` and read from the staged file.

## Known limits

- **Every job pays the whole archive**, at open, whatever it reads after: an archive larger than the job's byte
  cap cannot be opened. The `BudgetExceeded` then says how many frames, and which time points, the walk met
  before the cap. (A sibling of the example, Phmamm-16, keeps its fused series in a 16.3 GB archive.)
- `io` keeps the compressed blocks it fetched in the job's staging directory, so a job needs disk for the whole
  archive.
- Memory: one state (about 60 kB) per 8 MiB of the inflated archive, the first 4 kB of every frame's member,
  and the states of the frames read so far, 1024 of them at most (the frames read longest ago are let go, and
  are inflated from their member's first byte if they are read again); up to 32 MiB of compressed bytes last
  taken for the archive and for the frame being read.
- The frames must be named `t<number>.nii(.gz)`. A series whose time point is elsewhere in the name, or whose
  names carry no number, is not read: its order would be a guess.
- A series with a missing time point is read only as the runs without a hole (`first`, `last`).
- A member that holds several time points (a NIfTI time dimension longer than 1) is refused.
- The gzip CRC is checked only by a read that reaches the end of a stream. Bytes damaged in the middle of the
  archive inflate to wrong values, or fail as `not a gzip stream at byte ...`.
- Refused at open, with a message naming the cause: more than one url, a url with `::`, a url on `figshare.com`
  that is not `/ndownloader/files/<id>`, an empty file, a file that is neither gzip nor tar, an archive with no
  frame, with several series, with two members for a time point or with a hole; a frame that is NIfTI-2, the
  header of a `.hdr`/`.img` pair, RGB, complex, binary or float128, or that differs from the first in dim, type
  or voxel size.
- No orientation: the qform and sform are not read, the axes are the stored ones.
- Reads are not thread-safe: one array is read by one thread.

## Example

`examples/figshare-11307293-phmamm-u0126-2-ascidian-embryo-spim.yaml`: Phmamm-U0126-2 (Figshare 11307293), live
SPIM imaging of a U0126-treated *Phallusia mammillata* embryo with its ASTEC whole-cell segmentation, 50 time
points t030 to t079, one `.nii.gz` per time point in two tar.gz archives written by macOS `tar`:
`Phmamm-U0126-2-v3_intrareg_fuse.tar.gz` (713,843,506 B, Figshare file 58493191, the fused images, about 14 MB
a member) and `Phmamm-U0126-2-v3_intrareg_post.tar.gz` (23,863,998 B, file 58493194, the segmentations, about
0.5 MB a member). Both hold an AppleDouble `._` record beside every volume, and the post archive a `.DS_Store`
(6148 B, with its own `._.DS_Store`) between its volumes. Every volume is NIfTI-1 `n+1`, dim 381 x 282 x 380,
uint16, pixdim 0.6 with `xyzt_units` 2 (mm). The binding reads both as `tzyx` 50x380x282x381 uint16, access
`frame`, with `first: 30`, `last: 79`, and `pixdim_unit: unknown`: 0.6 mm is implausible for a ~150 µm embryo and
no source states the fused voxel size, so the arrays report none. The label has `background: 1`.

Tested while it was written (2026-12-18):

- `harness smoke` on the example binding, the urls on `figshare.com`, the job granted the four hosts of the
  issue: ok, no warnings, raw and label both `[50, 380, 282, 381]`, 737,707,504 bytes fetched (the two archives,
  whole, each once) in 31 s.
- `harness crop --n 4` (seed 1): 4 crops, no warning or error, 737,707,504 bytes in 30 s, all in frame 2 (t032)
  on planes 59, 149, 264 and 357, as `frame` access gathers them; `harness verify` found nothing wrong with them
  but the licence that the test's record file (the issue's Record block) lacks. In the overlay the cell outlines
  lie on the membranes of the fused image and the background outside the embryo is unlabelled.
- Against a reading that shares no code with the snippet (each archive fetched whole, walked with `tarfile` in
  stream mode, every volume inflated with `gzip.decompress` and placed by the number in its name): **all 50
  frames of the label and all 50 of the raw, every voxel**, read through the snippet a frame at a time in
  archive order, which is not frame order (the post archive's first volumes are frames 46, 38, 34, 22, 1, 10;
  the `.DS_Store` lies between the sixth and the seventh). No byte was fetched after the two walks.
- The label at frame 15 (t045) with `background: 1`: plane z=190 has `fraction_nonzero` 0.437 and 21 ids (15 to
  93, 17 of one component, at most 3), and the outer planes z=38 and z=342 are empty. Without the param the same
  planes have `fraction_nonzero` 1.0 and `id_min` 1.
- The pairing, measured: on plane z=190 of raw frames 0, 15, 30 and 49, the mean of the raw (a membrane stain)
  on the cell outlines of label frame j over its mean off them, for every j within 3 frames. It is highest at
  j = i each time and falls on both sides: 1.61 at frame 0 (1.56, 1.52, 1.49 for frames 1 to 3); 1.47 at 15
  (1.42 and 1.40 beside it, 1.36 and 1.31 three away); 1.39 at 30 (1.31 and 1.31; 1.21 and 1.19); 1.55 at 49
  (1.46, 1.38, 1.31 for frames 48 to 46). So label frame i is the segmentation of raw frame i.
- After the walks, 40 pairs of 256x256 raw and label patches on random frames and planes took 2.1 s, with no
  byte fetched.
- Archives made for the purpose, served by the harness's range server and read through the loader (35 tests):
  32 frames in a shuffled archive order beside a `.DS_Store`, an AppleDouble record and a text file, against
  numpy on ten regions (integers, steps, negative steps, empty ranges) of every frame, `t` as an index, a numpy
  integer, a slice and absent; numbers without leading zeros (8 to 100) ordered as numbers; `first` and `last`
  and their errors; a hole; two series and `members`; two members for one time point; an archive with no frame;
  a member that differs in dim, type or voxel size, named; one that is no gzip stream or no NIfTI; a member of
  the other byte order; `background`, `pixdim_unit`, scaling and `stored_values`; every datatype in both byte
  orders; plain `.nii` members, a plain tar, two-dimensional files; four 20 MiB frames read in scattered order
  with no byte fetched after the walk, and again with every frame's states let go after each read; the byte
  cap during the walk; a cut archive and a cut member; the Figshare rule against an `io` made for the purpose
  (the url asked first and the download host second where it gives 0 bytes, the download host not asked where
  it serves the archive, an article's page refused before anything is asked).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
