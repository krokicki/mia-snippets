# nifti-targz-archives-time-series-i1505

Reads a **time series kept as one NIfTI volume per time point in one or in several tar.gz archives**: single-file
NIfTI-1 members (`.nii.gz` or `.nii`) of tar.gz archives (or plain tars), each at a plain URL, as one array `tzyx`
in the files' own voxel order (`tyx` for two-dimensional files). The urls of an array are the archives its series
is split over, one url each (a series too large for one upload: `..._fuse_1.tar.gz`, `..._fuse_2.tar.gz`). The
frames are their members, so no member is named and a url carries no `::`.

With one url it reads what `nifti-targz-time-series-i1455` reads, with the same params, and gives the same
arrays; that one takes exactly one archive, so a series split over two could not be bound as one array. The walk
of an archive, its hops, the index of inflater states, the NIfTI header parser and `read` are i1455's unchanged.
`nifti-targz-member-i650` (and `-i641`) reads one member of such an archive as a single volume with no t axis;
this snippet is for a record with time (SPEC §2: a time series is one array with a `t` axis). `nifti-http` reads
a NIfTI at its own URL.

## Which members are the frames, and in which order

- **A frame is a regular member whose name ends in `t<number>.nii.gz` or `t<number>.nii`**, the `t` at the start
  of the file name or behind `_`, `.` or `-` (`emb_fuse_t045.nii.gz`, `t7.nii`; upper or lower case). Every other
  member is passed over: `.DS_Store`, a `._<name>` AppleDouble record (macOS `tar` adds one beside every file),
  directories, links, a volume named otherwise (`..._t083_original.nii.gz`).
- **The number is the time point, and the frames are ordered by it as a whole number**, lowest first: `t001` is
  frame 0 and `t180` frame 179, `t9` comes before `t10`. This is the order in which the frames were taken, read
  from the names (SPEC §2). Nothing else is used: not the order of the urls, not the order of the members in an
  archive, not names sorted as text. The example's second raw archive starts t099, t150, t133 and holds t097 as
  its 22nd volume; its label archive starts t163, t063, t100.
- **Which archive holds a time point is never assumed.** The frames of all the archives of an array are taken
  together before they are ordered: an archive named `_2` may hold a time point lower than one of `_1`, and the
  urls may be given in any order.
- **A time point is one member.** A time point with a member in two archives, or with two members in one
  (`t02` and `t002` are one time point), fails with the names, sizes and archives of both: which of two is the
  frame is not guessed.
- **Frame i of a label is frame i of its raw** when both arrays have the same first time point and none is
  missing, because frame i is time point `first + i` in each. That is what pairs a label with its raw here: the
  time point in the member names (the record says which archive segments which, e.g. `post_t<NNN>` segments
  `fuse_t<NNN>`). The snippet checks what it can see of this in one array: one member per time point, no time
  point missing between the first and the last, and `first` and `last` where the binding sets them. The harness
  refuses a label whose length along t differs from its raw's.
- **One series per array.** In each archive the frames are members whose names differ in the number alone; an
  archive that holds two such sets (`a_fuse_t001.nii.gz` and `a_post_t001.nii.gz`) is refused until `members`
  chooses one. The archives of an array are parts of one series: their frames have the same file name but for
  the number (`Phmamm-1-v2_intrareg_fuse_t<N>.nii.gz` in both), while the directory may differ from archive to
  archive (`..._fuse_1/`, `..._fuse_2/`). Archives whose frames are named differently (a fuse and a post
  archive in one array's urls) are refused, with what each holds. An archive without any frame is refused too.
- **The frames are one grid and one type.** Every frame's header, in every archive, must give the same dim, the
  same data type (after `scl_slope`/`scl_inter`, where a header sets them) and, where a voxel size is reported,
  the same voxel size as the first time point's. The error names the member that differs and both values. Byte
  order and `vox_offset` may differ from member to member.

## Params

All are optional. None needs `harness describe` or any other tool to be chosen: what the archives hold is in the
record's layout and in the snippet's errors, which list it for each archive (its series, as the member names
with `<N>` for the time point, and the runs of time points it holds).

- **`first`**, **`last`** (whole numbers): the time points of frame 0 and of the last frame, as the member names
  give them (`1` for `..._t001.nii.gz`). Default: the lowest and the highest the archives hold. How they are
  chosen:
  - Leave both out to read every time point the archives hold. The array's length along t is then the number
    of its frames.
  - Set both, to the same values on a raw and its label, so that the two arrays are the same time points
    whatever their archives hold (the harness reports a label whose t length differs from its raw's), or to read
    a run of the series. Setting them where the defaults already agree, as the example does, makes a later
    change of an archive fail at open instead of pairing other frames.
  - The numbers come from the record (`n_items`, `path_pattern`, the listed members) or from the snippet: a
    value that is not a time point of the series fails with `params.first = 0 is not a time point of the
    series: the series holds time points 1-180 (180), in 2 archives (<url>: <dir>/x_fuse_t<N>.nii.gz: time
    points 1-96 (96); <url>: ... time points 97-180 (84))`.
  - A time point between `first` and `last` without a member in any archive fails with the missing numbers
    and with what each archive holds: a series with a hole is not read as one array, because frame i would no
    longer be time point `first + i`. Add the url of the archive that holds them, or set `first` and `last` to
    a run without a hole.
- **`members`** (an `fnmatch` pattern; `*` crosses `/`): for an archive that holds more than one series. Of the
  members named as frames, those whose full name (`./a/x` and `a/x` are one name) fits the pattern are the
  frames, in every archive of the array. Default: all of them. How it is chosen: only when the snippet asks for
  it. Open the archives without it; where one holds several series the error names it and lists each series as
  its name with `<N>` for the time point, and its time points (`a/emb_fuse_t<N>.nii.gz: time points 1-3 (3);
  a/emb_post_t<N>.nii.gz: time points 1-4 (4)`): set a pattern that fits the names of one (`*_post_t*`). A
  pattern that fits no frame of an archive fails with the same list, and an archive with no frame at all with
  the names and sizes of its files (the first 200).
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

- **The walk, at open, once per archive and job.** A tar has no index and a gzip stream starts only at its first
  byte, so the frames can be found, counted and ordered only by walking each archive from its first member to
  its last. The walk reads each member's tar header and keeps the first 4 kB of each frame's member, which hold
  its NIfTI header; no voxel is decoded. A plain `.tar` is walked by range requests, one block per member. What
  a walk found is kept for the job's `io`: an archive named by two arrays of a binding is walked once, and the
  arrays share its index.
- **The hops.** What the walk has no use for, the data of each member, it passes without inflating it where the
  archive's gzip stream allows. gzip writes bytes that do not deflate again (a `.nii.gz` member) largely as
  *stored* deflate blocks: a zero byte, a 16-bit length, its complement, then the bytes as they are. Three such
  blocks in a row that hold 32 kB together are recognised by their length fields, and hold everything a later
  block can refer back to, so the stream can be inflated from the first of them with nothing known of what lies
  before. Behind the header of a member of 32 MiB or more the walk estimates where the next tar header lies in
  the compressed file (from the member's size and the ratio of the last hop), looks for the last such run of
  blocks going back from a margin before that place (a volume's last planes are empty and deflate a second time,
  so the last megabytes of a member hold few), inflates from there until a tar header with a good checksum
  appears, and takes it for the next header. In the example a hop costs 8.4 to 8.7 MB where the member is 127
  to 165 MB.
- **The hops are checked.** A hop that entered behind the header it was sent to finds no header (the member is
  then walked through, as without hops) or a later one, which would lose a member and make every later offset
  too small. The gzip trailer holds the inflated length of the stream (mod 2^32): after a walk that hopped, the
  stream is read to its end and the walk's last offset must be that length. Where it is not, where the tar
  headers do not follow one another, where zlib fails behind a hop, or where a second gzip member follows, the
  hops are dropped and that archive is walked again without them, every compressed byte of it. An archive whose
  stream holds no stored blocks (members that deflate, such as plain `.nii`) is walked that way from the start.
  So what the walk finds does not depend on the hops; what it costs does.
- **The index.** While an archive's gzip stream is inflated it keeps the inflater's state (zlib's `copy()`:
  the 32 kB window and the bit position) every 8 MiB of inflated bytes and where each hop entered, with the
  offset the state stands at. A `.nii.gz` member is a second gzip stream inside the first, and keeps its own
  states the same way, as far as it has been read. A read starts each stream from its nearest kept state before
  the bytes wanted, or from where its last read ended when that is nearer: a frame's member is reached from the
  state of the hop that found its header, or from a state 8 MiB before it at most, never from its archive's
  first byte, whatever the member's place in the archive. A member the walk hopped over is fetched when it is
  first read, from its first byte to the rows asked for (the example: 68 to 86 MB, 5 to 6 s, for a plane in
  the middle of a volume); a member the walk inflated costs no network after it, and a read in a frame already
  read up to its rows none either.
- **`read`** takes `t` as an index (one frame a read, as the harness asks; a slice of `t` is answered frame by
  frame) and returns the box it is asked for: per plane, one run of the frame's bytes from the first row wanted
  to the last, columns cut after. The planes of one read are taken in rising order, so a z-range is one pass
  over the streams. A frame is read from the archive that holds it; a read never touches another archive.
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
  it is given. As with `nifti-targz-time-series-i1455`, the validators `io` records for a `figshare.com` url are
  what `figshare.com` answered (no `ETag`, no `Last-Modified`, size 0), so a changed archive is not noticed
  through them; a binding whose url is on `ndownloader.figshare.com` records the archive's own.
- **Several gzip members, a cut file, a server without Range.** A stream that is several gzip streams one after
  another is read as their concatenation, and zero padding behind the last is ignored. An archive whose gzip
  stream is cut short fails at open. A frame whose own stream is cut gives the rows before the cut, and a read
  of rows from the cut on fails with `the gzip stream is cut short`, naming the member; a `.nii` member shorter
  than its header says fails at open. Where `io.open` or a range read raises `NeedsFetch`, the archive is staged
  whole with `io.fetch` and read from the staged file.

## Known limits

- **Opening costs a walk of every archive of the array**, in every job, whatever the job reads after. An
  archive that cannot be hopped costs its whole size: small members, members that are not compressed
  themselves, a gzip writer that makes no stored blocks. Archives whose walks together pass the job's byte cap
  cannot be opened; the `BudgetExceeded` then names the archive the cap ended in and says how many frames, and
  which time points, its walk met before the cap, and how many hops it made.
- A hop rests on how gzip wrote the archive, not on the tar format: it is a saving, checked as above, and the
  snippet's answer never rests on it. What it costs varies with the files: the entry lies where the last stored
  blocks before the header are.
- `io` keeps the compressed blocks it fetched in the job's staging directory, so a job needs disk for what it
  fetched (a whole archive where it cannot be hopped).
- Memory: one state (about 60 kB) per 8 MiB of the inflated archives as far as they were inflated, the first
  4 kB of every frame's member, and the states of the frames read so far, 1024 of them at most (the frames read
  longest ago are let go, and are inflated from their member's first byte if they are read again); up to 32 MiB
  of compressed bytes last taken for each archive and for the frame being read.
- The frames must be named `t<number>.nii(.gz)`. A series whose time point is elsewhere in the name, or whose
  names carry no number, is not read: its order would be a guess.
- The archives of an array must name their frames alike but for the number. Parts whose file names differ
  (`a_t001.nii.gz` in one archive, `b_t100.nii.gz` in the next, or `.nii` in one and `.nii.gz` in the other) are
  not read as one series.
- A series with a missing time point is read only as the runs without a hole (`first`, `last`). The time points
  that both a raw and its label hold are not found by the snippet (an array is opened without the other): the
  binding states them as `first` and `last` on both, and each array fails where it does not hold them all.
- A member that holds several time points (a NIfTI time dimension longer than 1) is refused.
- The gzip CRC is checked only by a read that reaches the end of a stream. Bytes damaged in the middle of an
  archive inflate to wrong values, or fail as `not a gzip stream at byte ...`.
- Refused at open, with a message naming the cause: no url, a url named twice, a url with `::`, a url on
  `figshare.com` that is not `/ndownloader/files/<id>`, an empty file, a file that is neither gzip nor tar, an
  archive with no frame or with several series, archives whose frames are named differently, two members for a
  time point, a hole; a frame that is NIfTI-2, the header of a `.hdr`/`.img` pair, RGB, complex, binary or
  float128, or that differs from the first in dim, type or voxel size.
- No orientation: the qform and sform are not read, the axes are the stored ones.
- Reads are not thread-safe: one array is read by one thread.

## Example

`examples/figshare-8223890-phmamm-1-ascidian-embryo-spim.yaml`: Phmamm-1 (Figshare 8223890), live SPIM imaging
of a wild-type *Phallusia mammillata* embryo with its ASTEC whole-cell segmentation, 180 time points t001 to
t180, one `.nii.gz` per time point in three tar.gz archives:

| archive | Figshare file | bytes | frames | members, in archive order |
|---|---|---|---|---|
| `Phmamm-1-v2_intrareg_fuse_1.tar.gz` | 53400821 | 13,722,995,438 | t001-t096 (96), 127 to 156 MB each | t001, t002, ... t096: in time order, no other regular file |
| `Phmamm-1-v2_intrareg_fuse_2.tar.gz` | 58497757 | 13,390,611,373 | t097-t180 (84), 156 to 165 MB each | t099, t150, t133, t142, ...; t097 is the 22nd volume (at 3.35 GB of the tar), t098 the 53rd; an AppleDouble `._` record beside every volume, and a `.DS_Store` |
| `Phmamm-1-v2_intrareg_post.tar.gz` | 58497748 | 523,156,354 | t001-t180 (180), 2.5 to 4.1 MB each | t163, t063, t100, t071, ...; `._` records and a `.DS_Store` |

So the issue's counts (96 + 85 raw files and 181 label files for 180 time points) are 180 volumes and a
`.DS_Store` in each of the last two archives: no time point is in both raw archives, and none is missing. Every
volume is NIfTI-1 `n+1`, dim 612 x 578 x 707, uint16, pixdim 0.3 with `xyzt_units` 2 (mm): the walk reads all
360 headers and they agree. The binding reads the raw (two urls) and the label (one) as `tzyx` 180x707x578x612
uint16, access `frame`, with `first: 1`, `last: 180`, and `pixdim_unit: unknown`: 0.3 mm is implausible for a
~150 µm embryo and no source states the fused voxel size, so the arrays report none. The label has
`background: 1`.

Tested while it was written (2026-12-18), the urls on `figshare.com`, the job granted the four hosts of the
issue and a byte cap of 5 GB:

- `harness smoke` on the example binding: ok, no warnings, raw and label both `[180, 707, 578, 612]`,
  2,067,237,405 bytes fetched in 6.5 min: the three walks, and nothing more for the patch (plane 0 of frame 0,
  t001, lies in blocks the walks fetched).
- What opening costs, through the harness's `io`: the label archive 523,156,354 B (its members are 2.5 to 4.1
  MB: no hop, the whole archive, 75 s); `fuse_1` 839,142,126 B of 13,722,995,438 (96 hops, 177 s); `fuse_2`
  704,938,925 B of 13,390,611,373 (84 hops, 127 s). A hop is behind every volume, the last to the archive's end,
  and each stream's inflated length agreed with its walk's offsets. Together the raw opens for 1.54 GB of
  27.11 GB.
- **A member of the second archive, stored behind others, after an ordinary one.** The raw was opened with its
  urls in the other order (`fuse_2` first), and a 320x320 box of plane z=353 was read in this order: frame 0
  (t001, the first member of `fuse_1`: 68,157,440 B fetched, 5 s), frame 96 (t097, the 22nd volume of `fuse_2`,
  behind t099 and 20 others and among AppleDouble records: 78,643,200 B, 6 s), frame 97 (t098, its 53rd:
  78,643,200 B, 5 s), frame 179 (t180: 85,983,232 B, 6 s), frame 60 (back in `fuse_1`: 75,497,472 B, 5 s). A
  second read in frame 96 (plane 100) fetched nothing. Every frame i of both arrays is the member named
  `..._t<i+1>.nii.gz` (asserted over all 360), 96 raw frames from `fuse_1` and 84 from `fuse_2`.
- **Label frame i is the segmentation of raw frame i**, measured on those boxes: the mean of the raw (a membrane
  stain) on the cell outlines of label frame j over its mean off them is highest at j = i and falls on both
  sides, also across the seam between the two raw archives. Raw frame 0: 1.841 with label frame 0, 1.510 and
  1.336 with frames 1 and 2. Raw frame 60: 1.772 with 60; 1.673 and 1.682 with 59 and 61; 1.512 and 1.546 with
  58 and 62. Raw frame 96 (the first of `fuse_2`): 1.621 with 96; 1.529 and 1.529 with 95 and 97; 1.445 and
  1.456 with 94 and 98. Raw frame 97: 1.641 with 97; 1.553 and 1.538 with 96 and 98. Raw frame 179: 1.493 with
  179; 1.408 and 1.349 with 178 and 177. The label boxes hold 22 ids at frame 0, 30 at frame 60, 50 at frame
  96 and 77 at frame 179 (the embryo's cells divide).
- **`background: 1`.** Plane z=353 of label frame 0 as stored (the label opened without the param): lowest id
  1, no 0, 52.4% of the plane is 1; with the param that 52.4% reads 0, no pixel is 1 and every other pixel is
  unchanged. Frame 179: 63.5%, the same.
- Archives made for the purpose, served by the harness's range server and read through the loader and
  `open_array` against numpy (14 tests, kept out of the repository, which takes only the snippet's directory):
  a series split over two archives with neither in time order and a time point of the second lower than some
  of the first, AppleDouble records and a `.DS_Store` among them, every frame read in a scattered order and
  with the urls reversed; a label archive in yet another order paired with it by `first` and `last`, with
  `background`; a time point in both archives, and twice in one (`t002` and `t02`); a hole, with `first` and
  `last` on a run without one, a `first` that is no time point, `first` behind `last`; archives of two series
  (fuse and post) in one array; a member of the second archive that differs from the first frame in dim, and
  in data type; an archive with no frame; an archive with two series and `members`; no url, a url twice, a
  url with `::`, an article's page on figshare.com, bad param types, `background` on a float array; an
  archive opened by three arrays of one `io` and walked once (no byte fetched and no request made by the
  second and third); a plain `.tar` and a `.tar.gz` of plain `.nii` members as the two parts; two archives of
  20 MB volumes of noise with `HOP_MIN` lowered so that the walk hops in both (3 hops each, under 60% of the
  bytes at open); the same with the ratio set to 2, so that every hop enters a member too far and takes a
  later header for its own: the stream's length then disagrees with the walk, the archive is walked again
  without hops, and every frame reads as numpy has it; and a cap that ends a walk.
- `harness crop --n 4` and `harness verify` on the example binding: 4 crops made, no errors or warnings,
  2,215,086,621 bytes fetched in 6.9 min (the walks, and 148 MB for the crops). The sampler drew frame 107 (t108, a member of
  `fuse_2`), planes z=129, 617, 196 and 168; in the overlays the label's outlines lie on the membranes of the
  raw. `verify` decoded every PNG and reported one thing per crop, `crop.json has no licence`: the record block
  of the issue, which the test used as `record.yaml`, carries no licence field.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
