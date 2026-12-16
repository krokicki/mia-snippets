# nifti-targz-member-i641

Reads one NIfTI-1 volume that is a member of a gzip-compressed tar archive at a plain URL, as `zyx` in the file's
own voxel order. The member is itself gzip (`.nii.gz`: gzip inside tar inside gzip) or a plain `.nii`; what its
bytes start with decides, not its name. Exactly one URL per array: the archive's. The member is chosen by a
param (`timepoint`, `member`), not by `<url>::<member>`, because `io` reads `::` as a zip member.

It was written for archives of one volume per time point (`<name>_t<NNN>.nii.gz`, as ASTEC writes them) that
are too large to fetch whole and whose members are in no order: neither the archive nor a member is held in
memory or written anywhere by the snippet.

- **The url.** The archive's own address, read as it is given, or a figshare file's address on figshare's web
  host, `https://figshare.com/ndownloader/files/<file id>`. **Which to bind:** a binding's urls must be on the
  record's hosts, and the worker refuses one that is not (`host 'ndownloader.figshare.com' is not one of the
  record's hosts ['figshare.com']`). A figshare record that gives the article's page as its `download_url` has
  `figshare.com` alone, so its files are bound by that address, with the file id that ends the file's download
  address (`https://ndownloader.figshare.com/files/<file id>`, which is taken as well where the record's hosts
  include it). What the snippet does with it:
  - it asks the bound address first, once per archive and job, and reads the archive from there when the answer
    starts as a gzip file does;
  - `figshare.com` does not give it the file: the host's firewall answers a client that runs no JavaScript with
    a challenge (`202`, `x-amzn-waf-action: challenge`, no bytes), which `io` sees as an empty file. The snippet
    then reads the same file id from figshare's download host, `https://ndownloader.figshare.com/files/<file
    id>`, which redirects to the object storage. The rule is figshare's and is written into the snippet: a file
    id names one file on both hosts, and the download host's address is the one figshare's API gives as the
    file's `download_url`. An answer of the web host that is an error (a 403) is treated like the empty one;
    `HostNotAllowed` and `BudgetExceeded` are not.

  The job needs the hosts of all three: `figshare.com`, `ndownloader.figshare.com` and the storage the download
  redirects to (`44c1cec316ec56bca76dfd65d2882b20.r2.cloudflarestorage.com` for the example). Any other address
  on `figshare.com` (an article's page, the zip of a whole article) is refused before it is asked, with the form
  that is taken: the page lists its files to a browser only, so the snippet cannot choose a file from it.
- **Reaching the rows.** A gzip stream has no index and can be inflated only from its first byte. There are two
  here, the archive's and the member's, and each is inflated with `zlib` and builds the missing index as it goes:
  every 8 MiB of inflated bytes it keeps the inflater's state (zlib's `copy()`: the 32 kB window and the bit
  position, about 40 kB) with the offset the state stands at in the bytes below. The member's stream takes its
  compressed bytes by offset from the inflated archive, and the archive's from `io.open` (range requests in
  `io`'s 1 MiB blocks, which `io` caches on disk and counts against the job's cap). A read then starts each
  stream from its nearest kept state before the bytes wanted, or from where its last read ended when that is
  nearer:
  - rows behind a kept state cost no network and inflate 8 MiB a stream at most, wherever they lie;
  - rows ahead of every state extend the indexes up to them: the compressed bytes from the furthest state to the
    last row asked for, and nothing behind it. A far target is fetched in reads of up to 32 MiB (four 8 MiB range
    requests side by side), sized by the compression ratio seen so far; a read whose estimate fell short takes
    twice as much next, so a call asks for at most about twice the compressed bytes it needed.

  So the first read of plane `z` costs the archive up to that plane of that member, once per job, and every later
  read of it or of a plane before it is cheap. `open_array` inflates only up to the member's NIfTI header.
- **One index per archive.** The arrays a job opens on the same archive (several time points) share its stream
  and the tar headers walked so far, so a second member costs the walk from the furthest header seen and its own
  bytes, not the archive again. Each stream is read by one thread at a time (a lock).
- **`timepoint`** (optional, a whole number): the member whose name ends in `t<digits>.nii.gz` or
  `t<digits>.nii` with that number (`32` reads `..._t032.nii.gz`; the `t` must not be inside a word), the first
  in archive order. How it is chosen: from the record's `path_pattern` (`..._t*.nii.gz`); a raw and its label get
  the same number, which is what pairs them, since archives are not in time order and not in the same order as
  each other. Which time points an archive holds is found from the snippet: open it with a number that is not
  there (`timepoint: 9999`), and it fails with `... has no time point 9999; set params.member or params.timepoint
  to one of its N files: <name> (<bytes>), ...; time points in their names (params.timepoint), in archive order:
  3, 62, 11, ...`: the first 40 names and time points in archive order, and all time points as runs (`1-63`).
  The order matters: a member costs every compressed byte before it, so the first ones listed are the cheapest.
  A tar is listed only by walking it, so that error costs every compressed byte of the archive; where the job's
  byte cap ends the walk first, the `BudgetExceeded` says which members were passed before the cap.
- **`member`** (optional): the member's full name in the tar (`./a/v.nii.gz` and `a/v.nii.gz` are one name), or
  an `fnmatch` pattern for it (`*_fuse_*`; `*` crosses `/`): the first regular member in archive order that fits.
  With `timepoint`, the first that fits both (an archive that holds two kinds of volume per time point). With
  neither, the first regular member ending in `.nii.gz` or `.nii`. `._<name>` files (the AppleDouble records
  macOS `tar` adds beside a file, which these archives are full of) are passed over, counted in the error and
  not listed, and read only by their exact name. Names come from the record's layout or from the error above.
- **`pixdim_unit`** (optional: `m`, `mm` or `um`): the unit the header's `pixdim` is in. With it the array
  reports `pixdim` times that unit as its voxel size, whatever the header's `xyzt_units` says. **Without it no
  voxel size is reported**, also when the header states a unit: the files this snippet was written for state mm
  for a pixdim of 0.3, a field of 178 mm for an embryo of about 150 µm, and a wrong voxel size written into a stage
  is worse than none. How it is chosen: from evidence of the true voxel size outside the header (the record's
  `imaging.voxel_size_nm`, a publication), compared with the header's numbers; say which in `reasons`. The
  header's numbers are seen through the snippet: any other value (`pixdim_unit: "?"`) fails with `... The
  header's pixdim is x 0.3, y 0.3, z 0.3 and its xyzt_units says the unit is mm; the volume is 592 x 623 x 603
  voxels (x, y, z)`. It is refused when a pixdim is 0, negative or not finite.
- **`background`** (optional, a whole number): the id a label member gives to its background, returned as 0.
  An ASTEC segmentation labels the background 1 and its cells from 2 and has no 0, so that as stored every
  voxel is labelled and the background is one more instance; `background: 1` returns it as 0 and the cells
  unchanged. How it is chosen: from the values, read without the param: a label whose first and last planes
  hold a single id and no 0 names its background there. Only on an integer volume; refused on float values
  with an error that says what they are.
- **`stored_values`** (optional, default false): return the stored numbers in the stored dtype, ignoring
  `scl_slope`/`scl_inter`. For an integer label whose header sets a scaling (a label array must be of an
  integer type); reason required.
- **Header.** The 348-byte NIfTI-1 header is parsed by the snippet, with numpy and the standard library only
  (nibabel is not on the allowlist): `sizeof_hdr` for the byte order, `dim`, `datatype`, `bitpix`, `pixdim`,
  `vox_offset`, `scl_slope`, `scl_inter`, `xyzt_units` and the magic, which must be `n+1`. Header extensions are
  skipped: the data starts at `vox_offset`.
- **Axes.** NIfTI stores x fastest, so the file is a C-order `(z, y, x)` block and the array is `zyx` with shape
  `(dim[3], dim[2], dim[1])`; a file with `dim[0] = 2` is `yx`. nibabel shows the same file as
  `(dim[1], dim[2], dim[3])`, the transpose: voxel `[z, y, x]` here is nibabel's `[x, y, z]`. The qform/sform
  orientation is not applied.
- **Datatypes.** uint8, int8, int16, uint16, int32, uint32, int64, uint64, float32 and float64, either byte
  order, returned in native order.
- **Values.** As stored, unless the header sets a scaling (`scl_slope` finite, not 0, and not the identity 1, 0):
  then `stored * scl_slope + scl_inter`, float32 for stored 8- and 16-bit integers and float32, float64 for
  wider types, as in `nifti-http`. The example's files set none.
- **Access.** `plane` when one plane is no more than 8 MiB of the file, since a read inflates up to that much
  whatever it asks for; `chunk` (a run of rows) for larger planes. `read` returns the region asked for: per
  plane, one run of inflated bytes from the first row wanted to the last, columns cut after. Planes of one read
  are taken in rising order, so a z-range is one pass over the streams.
- **Several gzip members.** A stream that is several gzip streams one after another (`cat a.gz b.gz`, `pigz -i`,
  bgzip) is read as their concatenation; zero padding behind the last one is ignored.
- **A cut archive or member.** A gzip stream that ends before its end mark gives the rows before the cut, and a
  read of rows from the cut on fails with `the gzip stream is cut short`, naming the stream (the archive's or
  the member's own).
- **A server without Range.** Where `io.open` or a range read raises `NeedsFetch`, the archive is staged whole
  with `io.fetch` and inflated from the staged file.

## Known limits

- Bytes: a member costs every compressed byte of the archive before it, and a plane every compressed byte of its
  member before it. A member deep in a large archive may cost more than a job's byte cap: of the example's 6.3 GB
  raw archive (63 members of about 100 MB) a 5 GB job reaches about the first 50 members, and it cannot list
  them all. The cap's error names the members passed.
- `io` keeps the compressed blocks it fetched in the job's staging directory, so a job needs disk for the part
  of the archive it read.
- One state per 8 MiB is kept in each stream for as far as it was read: 5 MB per inflated GB of the archive, and
  as much per GB of each member read. The last compressed read of each stream (up to 32 MiB) is held too.
- Single-file NIfTI-1 only: NIfTI-2, `.hdr`/`.img` pairs (magic `ni1`) and ANALYZE 7.5 are refused. x, y, z
  only: a member with a time or vector dimension larger than 1 (`dim[4..7]`) is refused (time is one member per
  time point here), and so are RGB, complex, binary and float128 data.
- Orientation is not normalised (no qform/sform reorientation, no flips); the affine is not reported.
- The time point is read only from `t<digits>` at the end of a name; an archive that names time otherwise is
  read by `member`.
- The gzip CRCs are checked only by a read that reaches the end of a stream. Bytes damaged in the middle
  inflate to wrong values, or fail as `not a gzip stream at byte ...`. A gzip member shorter than its header
  says is noticed by the read that reaches its end (`ends inside the voxel data`); a plain `.nii` at open.
- A figshare file bound by its web address has the web host's answer as its validators in the harness's
  provenance (`etag` and `last_modified` null, `size` 0 while the firewall challenges), not the archive's: the
  harness records the validators of the bound url, and the archive's (its ETag and size, from the download host)
  are in `io` under the address the bytes came from. A changed file is still noticed by `io`, which keys its
  cached blocks by those. `harness fetch` of such a binding reports ok with 0 bytes a url: it stores the web
  host's empty answer, not the archive, which reaches the cache only block by block as arrays are read.
- Refused at open, with a message naming the cause: a url with `::`, a file that is not gzip (a plain `.tar`,
  `.tar.zst`), a gzip that holds no tar (a bare `.nii.gz`: `nifti-http` reads that), a member that is a link, a
  sparse file or a directory.

## Example

`examples/figshare-8235482-phmamm-9-ascidian-embryo-spim.yaml`: live light-sheet imaging of a *Phallusia
mammillata* embryo with ASTEC whole-cell segmentations (Figshare 8235482), 63 time points.
`Phmamm-9-v2_intrareg_fuse.tar.gz` (6.3 GB) holds the fused images and `Phmamm-9-v2_intrareg_post.tar.gz`
(156 MB) the segmentations, one `.nii.gz` per time point in a shuffled order that differs between the two
(fuse starts with t032; post with t003, 62, 11, ... and has t032 as its 60th member), each beside an AppleDouble
`._` file. The binding reads time point 32 from both: `zyx` 603 x 623 x 592, uint16, access `plane`, no voxel
size (the header's 0.3 mm is not reported), the label with `background: 1`. The urls are the two archives'
addresses on `figshare.com`, the record's only host (its `download_url` is the article's page); the bytes come
from `ndownloader.figshare.com` and the storage behind it.

Tested while it was written:

- `harness smoke`, with the job's three hosts: ok, no warnings, 148,897,792 bytes in 33 s: 2 MiB of the raw
  archive (t032 is its first member) and the label archive up to its 60th member.
- `harness crop --n 4`: 4 crops, 250,609,664 bytes in 37 s; `harness verify` found nothing wrong with them but
  the licence the test's record file lacked. In the overlays of the crops cut while the snippet was written (the
  same members, bound by the download host's address) the cell outlines lie on the bright membranes, and the
  space around the embryo is unlabelled.
- The address: a patch of the raw (z 40-42) read through `https://figshare.com/ndownloader/files/53427491` and
  through `https://ndownloader.figshare.com/files/53427491` is the same, for the same 10 MiB; `io` holds
  `size: 0` and no ETag for the first address and the archive's 6,298,342,140 bytes and ETag for the second.
  With an `io` made for the purpose: a web host that answers nothing, an HTML page or an error (the download
  host is read), one that serves the archive (read there, the download host not asked), a host that is not
  allowed or a cap (raised as they are), an article's page, both hosts without a gzip file, and two arrays on
  one archive (asked once).
- Both members against a reading that shares no code with the snippet. The label archive fetched whole and read
  with `tarfile` and `gzip` of the standard library; the raw archive's first 104 MiB inflated in one piece with
  `zlib`, its first tar headers read by hand and the member inflated with `gzip`. Patches on five planes in
  scattered order (z 400, 17, 602, 300, 0 and 500, 3, 301, 602, 120) and then the whole volume, read through
  the snippet, equal them voxel for voxel (444,792,096 bytes each). The label holds 170 ids, 1 to 173; id 1 is
  73.8% of the volume and all of planes 0 and 602, and no voxel is 0. The raw is 0 to 648, median about 103.
- The listing: `timepoint: 9999` on the label archive fails with its 63 files (and 64 AppleDouble files beside
  them) and the time points 1-63 in archive order, for the archive's 155,634,113 bytes.
- Archives made for the purpose, served by the harness's range server and read through the loader: members by
  time point, name and pattern from archives in different orders, every datatype in both byte orders as `.nii.gz`
  and `.nii`, `yx` files, members of 16 and 24 MB read in scattered order with nothing fetched twice and a second
  member of the same archive for no further bytes, `pixdim_unit`, `background` and `stored_values` with their
  refusals, a cut in either stream, files that are no tar, no gzip or no NIfTI-1, a server that ignores Range,
  and a byte cap that ends the walk.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
