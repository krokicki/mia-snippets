# nifti-targz-member-i650

Reads one single-file NIfTI-1 volume (`.nii.gz` or `.nii`) that is a **named member of a tar.gz archive** (or of a
plain tar) at a plain URL, as `zyx` in the file's own voxel order (`yx` for a two-dimensional file). Exactly one
URL per array: the archive's own. The member is named by a param, not by `<url>::<member>`, because `io` reads
`::` as a zip member. `nifti-http` reads a NIfTI at its own URL; `image-targz-member` reads PNG and TIFF members.

**A Figshare file** is given as `https://figshare.com/ndownloader/files/<id>`, `<id>` being the file's number in
the article's file listing (the number its download link ends in). The reason: a binding's urls are on the
record's hosts, and a Figshare record's `download_url` is the article's page on `figshare.com`. The url is opened
through `io` as it is given, like every url, and read there if `figshare.com` serves it. It does not serve it to
`io`: it answers `/ndownloader/files/<id>` with `202`, `x-amzn-waf-action: challenge` and no body (an AWS WAF
challenge that a browser solves; seen 2026-12-16 with curl and through the harness), which `io` takes for a file
of 0 bytes. Where the url gives 0 bytes, the snippet reads the same file from Figshare's download host,
`https://ndownloader.figshare.com/files/<id>`, which redirects to the storage; the rule from the one address to
the other is Figshare's and is written into `snippet.py`. The job needs all three hosts: `figshare.com`, the
download host and the storage's (here `44c1cec316ec56bca76dfd65d2882b20.r2.cloudflarestorage.com`); one that is
not granted is `io`'s `HostNotAllowed`, which names it. Any other url on `figshare.com` (an article's page) raises
and says what a file's address is. Every other url, `https://ndownloader.figshare.com/files/<id>` included, is
read as it is given; one that gives 0 bytes raises and says so.

**What the provenance of such a url says** (for a person to decide): `io` records the validators of the urls it
is asked, and a crop's `source.validators` are those of the binding's urls. For
`https://figshare.com/ndownloader/files/<id>` they are what `figshare.com` answered: no `ETag`, no
`Last-Modified`, size 0. They say that the url was asked and nothing of the archive, so a changed archive is not
noticed through them. The archive's own validators (its `ETag`, `Last-Modified` and size on the storage) are in
`io` under the download host's address, which is not a url of the binding. Until this snippet asked the url, a
crop had no validators at all and `harness verify` refused it (`crop.json has no source validators`). A binding
whose url is `https://ndownloader.figshare.com/files/<id>` records the archive's validators.

Neither the archive nor the member is fetched whole, held in memory or written anywhere by the snippet. The
volumes it was written for are 557 MB of uint16 each (83 to 120 MB as `.nii.gz`) in a 16.3 GB archive.

- **Reaching the rows.** A `.nii.gz` in a tar.gz lies under two gzip streams, the archive's and the member's own,
  and a gzip stream has no index and can be inflated only from its first byte. Each of the two is inflated with
  `zlib` and builds the missing index as it goes: every 8 MiB of inflated bytes it keeps the inflater's state
  (zlib's `copy()`: the 32 kB window and the bit position, about 40 kB) with the offset the state stands at in the
  bytes below. The member's stream takes its compressed bytes by offset from what the archive's stream inflates
  to, and that one from `io.open` (range requests in `io`'s 1 MiB blocks, which `io` caches on disk and counts
  against the job's cap). A read starts each stream from its nearest kept state before the bytes wanted, or from
  where its last read ended when that is nearer:
  - rows behind a kept state cost no network and inflate 8 MiB a stream at most, wherever they lie;
  - rows ahead of every state extend the indexes up to them: the compressed bytes from the furthest state to the
    last row asked for, and nothing behind it. A far target is fetched in reads of up to 32 MiB (four 8 MiB range
    requests side by side), sized by the compression ratio of the bytes the read took last, so a target is
    overshot by about a block. The member's stream never asks for bytes behind the member's end.

  So `open_array` costs the archive up to the member's NIfTI header (one 1 MiB block when the member is the
  archive's first), the first read of plane `z` costs the archive up to that plane, once per job, and every later
  read of it or of a plane before it is cheap. A `.nii` member (not gzipped) has one stream, and a member of a
  plain `.tar` is read by range with none.
- **`member`** (optional): the member's full name in the tar (`./a/vol_t015.nii.gz` and `a/vol_t015.nii.gz` are
  one name), or an `fnmatch` pattern for it (`*_t015.nii.gz`; `*` crosses `/`): the first regular member in
  archive order that fits. Default: the first regular member whose name ends in `.nii.gz` or `.nii`. `._<name>`
  files (the AppleDouble records macOS `tar` adds beside a file, here one per volume) are passed over by the
  default and by a pattern, and read only by their exact name. How it is chosen:
  - **A member costs every compressed byte of the archive before it**, so the member to bind is the earliest one
    in archive order that serves, and archive order is not name order (the fuse archive below starts t015, t115,
    t068). Leave `member` out, or take the record's first-listed member, to read the first volume.
  - Arrays that belong together (a raw volume and its segmentation, in two archives) are paired by what their
    names share, here the time point `t<NNN>`: bind the same one in both, by full name where a pattern could fit
    a second file (`*_t083*` also fits `..._t083_original.nii.gz`).
  - The names come from the record's layout, or from the snippet: open the archive with a name that is not there
    and it fails with `... has no member '<name>'; set params.member to one of its N files: <name> (<bytes>),
    ...`, the names and sizes in archive order (the first 200). A tar is listed only by walking it, so that error
    costs every compressed byte of the archive. Where the job's byte cap ends the walk first, the
    `BudgetExceeded` says so and lists the files the walk passed whole: those are the members a job with that cap
    can read, in the order of their cost.
- **`pixdim_unit`** (optional: `m`, `mm`, `um` or `unknown`): the voxel size is `pixdim[1..3]` in the unit the
  header's `xyzt_units` states, and `None` where it states none (code 0) or a `pixdim` is not positive. The
  param replaces the stated unit: `um` reads `pixdim` as micrometres whatever the header says (microscopy
  volumes are often written with the NIfTI default `mm`, or with no unit), and `unknown` reports no voxel size.
  How it is chosen: from the record, not from the file. Leave it out when the record's voxel size is the
  header's. Set a unit when a source (the paper, the description) gives the voxel size and it equals `pixdim`
  in that unit. Set `unknown` when the record judges the stated unit implausible and no source gives another
  (its `voxel_size_nm` is null): a voxel size the file states wins over the record's when a stage is written,
  so a wrong one must not be reported. A reason in the binding is required.
- **`background`** (optional, a whole number): for a label of ids whose background is not stored as 0. The
  stored id that marks "no object" is returned as 0, and every other id unchanged. ASTEC segmentations store 1
  outside the embryo and no 0, so unset, the background is one more object and every pixel counts as annotated.
  How it is chosen: from the dataset's description of its label convention (ASTEC: the background is 1), and
  from what the label measures: `harness describe --binding` reports `fraction_nonzero` 1.0 on every plane of a
  label that stores no 0, and the id to name is the one at the volume's corners. Leave it out for a raw array
  and for a label whose background is 0. It is refused, at open, on an array that is not of an integer type.
  A reason in the binding is required.
- **`stored_values`** (optional, `true`): as in `nifti-http`. `scl_slope` and `scl_inter` are applied when the
  slope is finite, not 0 and the pair is not 1, 0; the array is then `float32` (`float64` for stored types wider
  than 16 bits or float64). `stored_values: true` returns the stored numbers in the stored dtype instead, e.g.
  for an integer label whose header carries a scaling: a label array must be of an integer type (SPEC §2).
- **NIfTI.** The 348-byte header is parsed by the snippet (no nibabel): either byte order (from `sizeof_hdr`),
  datatypes uint8, int8, int16, uint16, int32, uint32, int64, uint64, float32, float64, `vox_offset`, 2 or 3
  dimensions (further dimensions of size 1 are ignored). NIfTI stores x fastest, so the file is a C-order
  `(z, y, x)` block and the array is `zyx` = `dim[3], dim[2], dim[1]` as stored: no qform or sform is applied,
  and nothing is flipped. Whether a member is gzipped is read from its first bytes, not from its name.
- **Access.** `plane` when one plane is no more than 8 MiB of the file, since a read inflates up to that much
  whatever it asks for; `chunk` (a run of rows) for larger planes. `read` returns the region asked for: per
  plane, one run of the file's bytes from the first row wanted to the last, columns cut after. Planes of one
  read are taken in rising order, so a z-range is one pass over the streams.
- **dtype.** The file's, in native byte order; a float type where the header's scaling is applied.
- **Several gzip members.** A stream that is several gzip streams one after another (`cat a.gz b.gz`, `pigz -i`,
  bgzip) is read as their concatenation; zero padding behind the last one is ignored.
- **A cut file.** A gzip stream that ends before its end mark gives the rows before the cut, and a read of rows
  from the cut on fails with `the gzip stream is cut short`, naming the stream. A `.nii.gz` that inflates to
  fewer bytes than its header says fails at the read that passes its end (its length is known only there); a
  `.nii` member shorter than its header says fails at open.
- **A server without Range.** Where `io.open` or a range read raises `NeedsFetch`, the archive is staged whole
  with `io.fetch` and read from the staged file.

## Known limits

- Bytes and time: the first read of a plane costs the archive up to it, so a job that draws planes across a
  volume fetches the compressed bytes of that volume and of every member before it, once. A member deep in a
  large archive costs more than a job's byte cap, and so does the error that lists all the members of such an
  archive; the `BudgetExceeded` then lists the members the cap reaches.
- `io` keeps the compressed blocks it fetched in the job's staging directory, so a job needs disk for the part
  of the archive it read, and every job fetches what it reads once more: 450 MB for the example binding (the
  label's archive up to its member, and the raw volume as far as its last plane read).
- One state per 8 MiB is kept in each stream for as far as it was read: about 5 MB per inflated GB.
- Up to 32 MiB of compressed bytes last taken are held per stream of an open array.
- The gzip CRC is checked only by a read that reaches the end of a stream. Bytes damaged in the middle of the
  archive inflate to wrong values, or fail as `not a gzip stream at byte ...`.
- Refused at open, with a message naming the cause: a url with `::`, a url on `figshare.com` that is not
  `/ndownloader/files/<id>`, an empty file, a file that is neither gzip nor tar (a bare `.nii.gz`:
  `nifti-http`), a member that is a link, a sparse file or a directory, NIfTI-2, the header of
  a `.hdr`/`.img` pair, a time or vector dimension longer than 1, RGB, complex, binary and float128 datatypes.
- No orientation: the qform and sform are not read, the axes are the stored ones.
- Reads are not thread-safe: one array is read by one thread.

## Example

`examples/figshare-23992869-phmamm-16-ascidian-embryo-spim.yaml`: Phmamm-16 (Figshare 23992869), live SPIM
imaging of a *Phallusia mammillata* embryo with its ASTEC whole-cell segmentation, one `.nii.gz` volume per time
point in two tar.gz archives written by macOS `tar` (pax headers, an AppleDouble `._` record beside every
volume): `Phmamm-16-v2_intrareg_fuse.tar.gz` (16,284,061,832 B, the fused images, 83 to 120 MB a member,
Figshare file 58493164) and `Phmamm-16-v2_intrareg_post.tar.gz` (387,953,197 B, the segmentations, about 3 MB a
member, file 58493155). The binding's urls are `https://figshare.com/ndownloader/files/<id>`, on the record's
host, which gives 0 bytes of them; the bytes come from `ndownloader.figshare.com`. Every volume is
NIfTI-1 `n+1`, little-endian, dim 585 x 678 x 702, uint16, `scl_slope` 1, pixdim 0.3 with `xyzt_units` 2 (mm),
no qform or sform. The binding reads time point t015 from both, `zyx` 702x678x585 uint16, access `plane`
(a plane is 793 kB), with `pixdim_unit: unknown`: 0.3 mm is implausible for a ~150 µm embryo and no source states
the fused voxel size, so the arrays report none. The label has `background: 1`: the segmentations
store 1 outside the embryo (81% of the voxels, all eight corners) and no 0. `fuse_t015` is the first volume of
the fuse archive; `post_t015` lies 366 MB into the post archive.

Tested while it was written:

- `harness smoke`: ok, no warnings, 365,953,024 bytes in 1 min 42 s: one 1 MiB block for the raw (the first
  volume of its archive, a patch of plane 0), the rest for the label, 366 MB into its archive.
- `harness crop --n 4`: 4 crops on planes 248 and 559, 449,839,104 bytes in 1 min 51 s (the raw up to its last
  plane read, 84 MB, and the label); `harness verify` found nothing wrong with them but the licence the test's
  record file lacked. In the overlays the cell outlines lie on the membranes of the fused image, and the
  background outside the embryo is unlabelled.
- With the urls on `figshare.com` (2026-12-16, a job granted `figshare.com`, `ndownloader.figshare.com` and the
  storage's host): `harness smoke` ok, no warnings, 365,953,024 bytes in 1 min 36 s; `harness crop --n 4` made 4
  crops with no warning or error, 442,499,072 bytes. Before the rule was written the same binding failed at
  open, with 0 bytes fetched, on the empty file `figshare.com` gives. Without `ndownloader.figshare.com` among
  the job's hosts the smoke reports `host_not_allowed` naming it, and the article's page as the url raises and
  says what a file's address is. The earlier results in this list were measured with the urls on
  `ndownloader.figshare.com`, which is where the bytes come from either way.
- With the url itself asked first (2026-12-16, the same three hosts): the worker's 16 crops of the head before
  were all refused with `crop.json has no source validators`, because the snippet had asked `io` for the
  download host's address alone. Now `harness smoke` is ok with no warnings, 365,953,024 bytes in 1 min 45 s,
  and `harness crop --n 4` makes the same 4 crops (planes 559 and 248, 449,839,104 bytes, no warning or error)
  with `source.validators` `{"https://figshare.com/ndownloader/files/58493164": {"etag": null, "last_modified":
  null, "size": 0}}`; `harness verify` passes all 4 (the test's record file given a licence). Against an `io`
  made for the purpose: a `figshare.com` file url that gives 0 bytes is asked first and the download host
  second, one that serves the archive is read there and the download host is not asked, an article's page is
  refused before anything is asked, and 0 bytes from both addresses, or from any other url, raise the
  empty-file error.
- Against a reading that shares no code with the snippet (the same bytes fetched with curl, walked with
  `tarfile` in stream mode and inflated with `gzip.decompress`): the whole of `fuse_t015`, `post_t015` and
  `post_t080`, all 702 planes each, read through the snippet in boxes of 64 planes from the last to the first
  after 256x256 patches on planes 351, 20, 600, 351, 100, equal it voxel for voxel. Once the patches had
  indexed a volume up to plane 600, reading it whole took under 2 s.
- The listing errors on the real archives: a name that is not there lists the post archive's 152 files in
  archive order (387,953,197 bytes, the whole archive); on the fuse archive under a cap of 1.5 GB the
  `BudgetExceeded` lists the 14 volumes the walk passed (t015, t115, t068, t076, t107, t007, t119, t019, t064,
  t131, t031, t052, t023, t123) and the one it began (t040).
- Archives made for the purpose, served by the harness's range server and read through the loader (31 tests):
  every datatype in both byte orders against numpy on ten regions (integers, steps, negative steps, empty
  ranges); members by name, by pattern and by default beside AppleDouble records, pax and GNU long names; a
  plain `.nii` member and a plain tar; a 26 MB member behind a 12 MB one read in scattered order with no byte
  fetched twice and none more than two blocks behind the member, and again on the same staging directory with
  no byte fetched; the two
  listing errors; `pixdim_unit` on stated and unset units; scaling and `stored_values`; `background`;
  two-dimensional files; concatenated gzip members and padding in both streams, a member boundary at a block
  edge; a cut in either stream and a short member; the refusals above (but a sparse member and a
  directory named as the member); a server that ignores Range.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
