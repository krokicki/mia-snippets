# nifti-targz-time-series-i1455

Reads a **time series kept as one NIfTI volume per time point in a tar.gz**: single-file NIfTI-1 members
(`.nii.gz` or `.nii`) of one tar.gz archive (or of a plain tar) at a plain URL, as one array `tzyx` in the files'
own voxel order (`tyx` for two-dimensional files). Exactly one URL per array: the archive's own. The frames are
its members, so no member is named and the url carries no `::`.

`nifti-targz-member-i650` (and `-i641`) reads one member of such an archive as a single volume with no t axis;
this snippet is for a record with time (SPEC §2: a time series is one array with a `t` axis). `nifti-http` reads
a NIfTI at its own URL.

It reads what `nifti-targz-time-series-i1305` reads, with the same params, and gives the same arrays. The
difference is what opening costs: i1305 walks every compressed byte of the archive, so an archive larger than the
job's byte cap cannot be opened (the example's fused series is 12.19 GB). This snippet's walk hops over large
members (below, "The walk"), and opens that archive for 1.38 GB.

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
  be found, counted and ordered only by walking the archive from its first member to its last, once per job. The
  walk reads each member's tar header and keeps the first 4 kB of each frame's member, which hold its NIfTI
  header; no voxel is decoded. A plain `.tar` is walked by range requests, one block per member.
- **The hops.** What the walk has no use for, the data of each member, it passes without inflating it where the
  archive's gzip stream allows. gzip writes bytes that do not deflate again (a `.nii.gz` member) largely as
  *stored* deflate blocks: a zero byte, a 16-bit length, its complement, then the bytes as they are. Three such
  blocks in a row that hold 32 kB together are recognised by their length fields, and hold everything a later
  block can refer back to, so the stream can be inflated from the first of them with nothing known of what lies
  before. Behind the header of a member of 32 MiB or more the walk estimates where the next tar header lies in
  the compressed file (from the member's size and the ratio of the last hop), looks for the last such run of
  blocks going back from a margin before that place (a volume's last planes are empty and deflate a second time,
  so the last megabytes of a member hold few: 5.3 MB before the example's second header), inflates from there
  until a tar header with a good checksum appears, and takes it for the next header. In the example a hop costs
  about 12 MiB where the member is 110 MB.
- **The hops are checked.** A hop that entered behind the header it was sent to finds no header (the member is
  then walked through, as without hops) or a later one, which would lose a member and make every later offset
  too small. The gzip trailer holds the inflated length of the stream (mod 2^32): after a walk that hopped, the
  stream is read to its end and the walk's last offset must be that length. Where it is not, where the tar
  headers do not follow one another, where zlib fails behind a hop, or where a second gzip member follows, the
  hops are dropped and the archive is walked again without them, every compressed byte of it. An archive whose
  stream holds no stored blocks (members that deflate, such as plain `.nii`) is walked that way from the start.
  So what the walk finds does not depend on the hops; what it costs does.
- **The index.** While the archive's gzip stream is inflated it keeps the inflater's state (zlib's `copy()`:
  the 32 kB window and the bit position) every 8 MiB of inflated bytes and where each hop entered, with the
  offset the state stands at. A
  `.nii.gz` member is a second gzip stream inside the first, and keeps its own states the same way, as far as it
  has been read. A read starts each stream from its nearest kept state before the bytes wanted, or from where
  its last read ended when that is nearer: a frame's member is reached from the state of the hop that found its
  header, or from a state 8 MiB before it at most, never from the archive's first byte, whatever the member's
  place in the archive. A member the walk hopped over is fetched when it is first read, from its first byte to
  the rows asked for (the example: 45 to 61 MB for a plane in the middle of a volume, 3 to 4 s); a member the
  walk inflated costs no network after it, and a read in a frame already read up to its rows none either.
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

- **An archive that cannot be hopped costs every job its whole size**, at open, whatever the job reads after:
  small members, members that are not compressed themselves, a gzip writer that makes no stored blocks. Such an
  archive larger than the job's byte cap cannot be opened; the `BudgetExceeded` then says how many frames, and
  which time points, the walk met before the cap, and how many hops it made.
- A hop rests on how gzip wrote the archive, not on the tar format: it is a saving, checked as above, and the
  snippet's answer never rests on it. What it costs varies with the files: the entry lies where the last stored
  blocks before the header are.
- `io` keeps the compressed blocks it fetched in the job's staging directory, so a job needs disk for what it
  fetched (the whole archive where it cannot be hopped).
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

`examples/figshare-11307431-phmamm-u0126-1-ascidian-embryo-spim.yaml`: Phmamm-U0126-1 (Figshare 11307431), live
SPIM imaging of a U0126-treated *Phallusia mammillata* embryo with its ASTEC whole-cell segmentation, 111 time
points t000 to t110, one `.nii.gz` per time point in two tar.gz archives written by macOS `tar`:
`Phmamm-U0126-1-v2_intrareg_fuse.tar.gz` (12,188,742,762 B, Figshare file 53363192, the fused images, 87 to 124
MB a member, 12,218,336,133 B together) and `Phmamm-U0126-1-v2_intrareg_post.tar.gz` (320,168,340 B, file
53363165, the segmentations, about 3 MB a member). Both hold an AppleDouble `._` record beside every volume.
Every volume is NIfTI-1 `n+1`, dim 675 x 620 x 735, uint16, pixdim 0.3 with `xyzt_units` 2 (mm): the walk reads
all 222 headers and they agree. The binding reads both as `tzyx` 111x735x620x675 uint16, access `frame`, with
`first: 0`, `last: 110`, and `pixdim_unit: unknown`: 0.3 mm is implausible for a ~150 µm embryo and no source
states the fused voxel size, so the arrays report none. The label has `background: 1`.

Tested while it was written (2026-12-18), the urls on `figshare.com`, the job granted the four hosts of the
issue and a byte cap of 5 GB:

- `harness smoke` on the example binding: ok, no warnings, raw and label both `[111, 735, 620, 675]`,
  1,703,335,422 bytes fetched in 5 min. With the walk of `nifti-targz-time-series-i1305` (this snippet before
  the hops worked on this archive) the same command ended at the cap, 47 of the 111 frames met.
- What opening costs, through the harness's `io`: the label archive 320,168,340 B (its members are 3 MB: no hop,
  the whole archive, 41 s); the raw archive 1,382,118,506 B of 12,188,742,762 (111 hops, one behind every
  volume and the last to the archive's end, 264 s). The stream's inflated length agreed with the walk's offsets.
- **A frame far from the archive's start and out of time order, after an ordinary one.** The raw archive's
  members are in the order t095, t087, t099, t017, t009, t109, t074, t105, ...; t000 is the 100th of 111, at
  10.92 GB of the tar. The label archive starts t024, t059, t047, t036, t028, t055, t100, t000. Read in this
  order, a 320x320 box of plane z=367: raw frame 95 (60,817,408 B fetched, 4 s), raw frame 0 (45,088,768 B,
  4 s), raw frame 60 (55,574,528 B, 3 s). A second read in frame 0 (plane 100) fetched nothing. Every frame i of
  both arrays is the member named `..._t<i>.nii.gz` (asserted over all 222).
- **Label frame i is the segmentation of raw frame i**, measured on those boxes: the mean of the raw (a membrane
  stain) on the cell outlines of label frame j over its mean off them is highest at j = i and falls on both
  sides. Raw frame 0: 1.150 with label frame 0, 1.090 and 1.074 with frames 1 and 2. Raw frame 60: 1.137 with
  label frame 60; 1.097 and 1.091 with 59 and 61; 1.080 and 1.059 with 58 and 62. Raw frame 95: 1.171 with 95;
  1.157 and 1.164 with 94 and 96; 1.142 and 1.147 with 93 and 97. The label boxes hold 9 ids at frame 0, about
  30 at frame 60 and about 40 at frame 95 (the embryo's cells divide), ids from 4 up: with `background: 1` no
  pixel is 1.
- Archives made for the purpose and read through `open_array` against numpy, every frame in a scattered order:
  five 36 MB volumes of noise as `.nii.gz` members beside AppleDouble records and a `.DS_Store`, in a shuffled
  archive order (5 hops, 31 of 171 MiB touched at open); the same as plain `.nii` members of a constant value,
  which deflate (no hop, the walk of every byte); 1 MB members (no hop); an archive written with gzip level 0
  (stored blocks of 64 kB; 2 hops, the other members walked through); and the first with the ratio set to 2, so
  that every hop enters a member too far and takes a later header for its own: the stream's length then
  disagrees with the walk, the archive is walked again without hops, and every frame reads as numpy has it.
- Not repeated here: the 35 tests of `nifti-targz-time-series-i1305`'s README on params, errors, datatypes and
  byte orders. That code is this snippet's unchanged (`first`, `last`, `members`, `pixdim_unit`, `background`,
  `stored_values`, the header parser, `read`); `harness smoke` and the reads above went through it.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
