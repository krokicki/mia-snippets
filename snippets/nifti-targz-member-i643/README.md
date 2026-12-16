# nifti-targz-member-i643

Reads one single-file NIfTI-1 volume that is a **member of a tar.gz archive**, as `zyx` in the file's own voxel
order: a `.nii.gz` member, which is a gzip stream inside the archive's gzip stream, or a plain `.nii` one. Which
of the two a member is, its first bytes say, not its name. Exactly one URL per array: the archive's plain URL.
The member is named by a param, not by `<url>::<member>`, because `io` reads `::` as a zip member.
`nifti-http` reads a NIfTI file at its own URL and refuses an archive (`not a NIfTI-1 file (sizeof_hdr)`); the
other tar.gz readers take TIFF, PNG, JPEG, PGM, MRC, CZI, N5 or NetCDF members.

It is written for archives of many volumes, one member per time point (125 members of 328 MB each, inflated, in
the dataset tested), of which a binding reads a few. Neither the archive, nor what it inflates to, nor the member
is fetched whole, held in memory or written anywhere by the snippet.

- **The url, and a Figshare file link.** The url is the archive's own, and is read as it is given, with one
  exception. A record that gives a Figshare page as its `download_url`
  (`https://figshare.com/articles/dataset/<title>/<article>`) has `figshare.com` as its only host, and the
  worker refuses a binding whose urls are elsewhere (`host 'ndownloader.figshare.com' is not one of the
  record's hosts ['figshare.com']`). Such an archive is bound by the link the page gives for the file,
  `https://figshare.com/ndownloader/files/<id>`. `figshare.com` serves a client that is no browser nothing
  there: its firewall answers every request with a challenge for a browser to solve (status 202, no bytes,
  `x-amzn-waf-action: challenge`; the page and `robots.txt` get the same answer). So the snippet opens the
  link, and where what comes back is no gzip stream, reads the file with that id at
  `https://ndownloader.figshare.com/files/<id>`: Figshare's download address of the file, the `download_url`
  its API gives for it, and a host the job has to be granted (`HostNotAllowed` names it otherwise, and the
  storage host it redirects to). Where `figshare.com` does serve the link (to a client its firewall lets
  through, or from a job's cache), the archive is read there and the download address is not asked. Only that
  form of url is read anywhere but where it points: a Figshare page's own url lists nothing a client can read,
  and is refused as `not a gzip file: it is empty`, with the form of the link to bind. How the id is chosen:
  it is the number in the page's download link for the file, and in the record's or the draft's
  `https://ndownloader.figshare.com/files/<id>`.
- **Reaching the rows.** A gzip stream has no index and can be inflated only from its first byte. Both streams
  (the archive's, and a `.nii.gz` member's own) are inflated with `zlib` and build the missing index as they go:
  every 8 MiB of inflated bytes a stream keeps the inflater's state (zlib's `copy()`: the 32 kB window and the
  bit position, about 40 kB) with the offset the state stands at in the bytes below it. The archive's stream
  takes its compressed bytes from `io.open` (range requests in `io`'s 1 MiB blocks, which `io` caches on disk
  and counts against the job's cap); the member's stream takes its compressed bytes by offset from what the
  archive's inflates to. A read then starts each stream from its nearest kept state before the bytes wanted, or
  from where its last read ended when that is nearer:
  - rows behind a kept state cost no network and inflate 8 MiB of each stream at most, wherever they lie;
  - rows ahead of every state extend the indexes up to them: the compressed bytes from the furthest state to
    the last row asked for, and nothing behind it. A far target is fetched in reads of up to 32 MiB (four 8 MiB
    range requests side by side), sized by the compression ratio seen so far; where that ratio fell short, the
    next read of the same call takes twice what the last took.

  So the first read of plane `z` of a member costs the archive up to that plane of that member, once per job,
  and every later read of it or of a plane before it is cheap. `open_array` inflates only up to the member's
  NIfTI header (one 1 MiB block when the member is the archive's first).
- **`member`** (optional): the member's full name in the tar (`./a/v_t063.nii.gz` and `a/v_t063.nii.gz` are one
  name), or an `fnmatch` pattern for it (`*_t063.nii.gz`; `*` crosses `/`): the first regular member in archive
  order that fits. Default: the first regular member whose name ends in `.nii.gz` or `.nii`. `._<name>` files
  (the AppleDouble records macOS `tar` adds beside a file) are passed over by the default and by a pattern, and
  read only by their exact name. How it is chosen: the names come from the record's layout, or from the snippet.
  Open the archive with a name that is not there, and it fails with `... has no member '<name>'; set
  params.member to one of its N files, in archive order (...): <name> (<bytes>), ...`: the names and sizes of
  what the archive holds, in the order it holds them (the first 200; AppleDouble records are counted, not
  listed). A tar is listed only by walking it, so that error costs every compressed byte of the archive. Where
  the job's byte cap ends the walk first (an archive larger than the cap, or a member behind it), the
  `BudgetExceeded` it raises lists the files met up to there, which are the ones such a job can reach.
- **Pairing.** One array is one member. A volume and its segmentation in two archives are paired by the
  binding (`pairs_with`), by the part of the name they share (`fuse_t063` with `post_t063`), never by position:
  the archives tested hold their members in no time order, and each in an order of its own. A member costs
  every compressed byte before it in its archive, so a pair is cheap where both members lie early; the order
  of each archive is in the listing above.
- **Header.** The 348-byte header is parsed by the snippet, with numpy and the standard library only (nibabel
  is not on the allowlist): `sizeof_hdr` for the byte order (348 little- or big-endian), `dim`, `datatype`,
  `bitpix`, `pixdim`, `vox_offset`, `scl_slope`, `scl_inter`, `xyzt_units` and the magic, which must be `n+1`.
  Header extensions are skipped: the data starts at `vox_offset`.
- **Axes.** NIfTI stores x fastest, so the file is a C-order `(z, y, x)` block and the array is `zyx` with shape
  `(dim[3], dim[2], dim[1])`; a file with `dim[0] = 2` is `yx`. nibabel shows the same file as
  `(dim[1], dim[2], dim[3])`, the transpose: voxel `[z, y, x]` here is nibabel's `[x, y, z]`. The array is in the
  file's own voxel order; the qform/sform orientation is not applied.
- **Datatypes.** uint8, int8, int16, uint16, int32, uint32, int64, uint64, float32 and float64, either byte
  order, returned in native order.
- **Values and `stored_values`.** When the header sets a scaling (`scl_slope` finite, not 0, and not the
  identity 1, 0), `read` returns `stored * scl_slope + scl_inter`, the value the NIfTI standard defines:
  float32 for stored 8- and 16-bit integers and float32, float64 for wider types. Without a scaling the stored
  dtype and numbers are returned. `stored_values: true` turns the scaling off: for an integer label whose
  header sets one, since a label may not be floats (SPEC §2).
- **`background`** (optional, an integer): the id a label file gives its background, returned as 0, which is
  what the harness takes for unlabelled. No other value is changed. How it is chosen: from the record or the
  method's documentation (ASTEC, which wrote the segmentations tested, gives the background id 1 and the cells
  2 and up), or from `harness describe --binding`, which measures `fraction_nonzero` 1.0 on such a label where
  the space around the sample should be empty. It is refused on float values and on an id the dtype cannot
  hold. Leave it out for a raw array and for a label whose background is 0.
- **Voxel size and `pixdim_unit`.** `voxel_size_nm` is `None` unless the binding sets `pixdim_unit` (`m`, `mm`
  or `um`); it is then `pixdim[1..3]` times that unit, in nm (pixdim is float32; its shortest decimal is used,
  so 0.4 um gives 400.0 nm). The header's own `xyzt_units` decides nothing, unlike in `nifti-http`: the two
  files tested have the same `pixdim` 0.4 on the same grid, one with `xyzt_units` 0 (no unit) and one with 2
  (mm), and 0.4 mm voxels would make a 150 um embryo 0.24 m long. A header that is wrong in one file of a
  dataset is not believed in the next, so the unit is the binding's statement, made on evidence outside the
  header (the record's voxel size, the publication) and given in `reasons`. To look at what the header says,
  set `pixdim_unit` to anything else: the error shows `pixdim x, y, z` and the `xyzt_units` code. A `pixdim`
  that is 0, negative or not finite is refused with the param, and is no voxel size without it.
- **Access.** `plane` when one plane is no more than 8 MiB of the file, since a read inflates up to that much
  whatever it asks for; `chunk` (a run of rows) for larger planes. `read` returns the region asked for: per
  plane, one run of the file's bytes from the first row wanted to the last, columns cut after. Planes of one
  read are taken in rising order, so a z-range is one pass over the streams.
- **Several gzip members.** A stream that is several gzip streams one after another (`cat a.gz b.gz`,
  `pigz -i`, bgzip) is read as their concatenation; zero padding behind the last one is ignored.
- **A cut archive.** A gzip stream that ends before its end mark gives the rows before the cut, and a read of
  rows from the cut on fails with `the gzip stream is cut short`, naming the archive's stream or the member's.
- **A server without Range.** Where `io.open` or a range read raises `NeedsFetch`, the archive is staged whole
  with `io.fetch` and inflated from the staged file.

## Known limits

- For a Figshare file link that `figshare.com` answers with its challenge, the validators the harness records
  for the bound url (`crop.json`'s `source.validators`) are those of the challenge: size 0, no ETag, no
  Last-Modified. The archive's own (its size and ETag at `ndownloader.figshare.com`) are known to `io` under
  the address it was read at, which is not one of the binding's urls, so they are not in the crop's record: a
  changed archive is not noticed through them. Each job costs `figshare.com` the one request of that answer
  per archive; the reads go to the download host, which redirects every request to the storage.
- Bytes and time: the first read of a plane costs the archive up to it. A member deep in a large archive may
  cost more than a job's byte cap, and so does the full listing of such an archive (the 6.06 GB raw archive
  below under a 5 GB cap; the error then lists what the cap reached).
- `io` keeps the compressed blocks it fetched in the job's staging directory, so a job needs disk for the part
  of the archive it read.
- One state per 8 MiB is kept in each stream for as far as it was read: about 5 MB per inflated GB.
- A `.nii.gz` member gains nothing from the archive's gzip (the label archive tested is 0.81 of what it
  inflates to, the raw one about 1) and is inflated twice all the same.
- The gzip CRC is checked only by a read that reaches the end of a stream. Bytes damaged in the middle inflate
  to wrong values, or fail as `not a gzip stream at byte ...`. A `.nii.gz` member shorter than its header says
  is noticed by the read that reaches the missing part (`ends inside the voxel data`); a plain `.nii` member is
  checked against its header at open.
- Single-file NIfTI-1 only: NIfTI-2, `.hdr`/`.img` pairs (magic `ni1`) and ANALYZE 7.5 are refused. x, y, z
  only: a file with a time or vector dimension larger than 1 is refused, and so are RGB (datatypes 128, 2304),
  complex, binary and float128 data. Time points are separate members here, one array each: `Array` has no
  time axis.
- Orientation is not normalised (no qform/sform reorientation, no flips); only `pixdim` reaches
  `voxel_size_nm`, and only with `pixdim_unit`.
- Refused at open, with a message naming the cause: a url with `::`, a file that is not gzip (a plain `.tar`,
  `.tar.zst`), a gzip stream that holds no tar (a bare `.nii.gz`: `nifti-http` reads that), a member that is a
  link, a sparse file or a directory. An archive gzipped twice is not followed.
- Plain `.nii` members, big-endian files, scaled values and the datatypes other than uint16 were tested on
  archives made for the purpose only; the dataset's members are little-endian uint16 `.nii.gz` without scaling.
- Reads are not thread-safe: one array is read by one thread.

## Example

`examples/figshare-23898933-asaspe-1-ascidiella-embryo-spim.yaml`: live light-sheet imaging of an *Ascidiella
aspersa* embryo with its ASTEC whole-cell segmentation (Figshare 23898933). `Asaspe-1-v3_intrareg_fuse.tar.gz`
(6.06 GB) holds the fused volumes, `Asaspe-1-v3_intrareg_post.tar.gz` (214 MB) the segmentations, one `.nii.gz`
per time point in each, written by macOS `tar` (an AppleDouble record beside every file). The urls are the
page's links for the two files, `https://figshare.com/ndownloader/files/58493188` and `.../58493185`: the
record's host is `figshare.com` alone, which answered every request of the tests with its challenge, so both
archives were read at `ndownloader.figshare.com`. The binding reads
time point 63 from both: `fuse_t063` is the raw archive's first member, `post_t063` the 120th of the label
archive's 125. Both are `zyx` 508 x 530 x 609 uint16 (`dim` 609, 530, 508; `pixdim` 0.4; `vox_offset` 352;
`scl_slope` 1, `scl_inter` 0), access `plane` (a plane is 645 kB), no voxel size.

Tested while it was written (the first two again with the urls on `figshare.com`, the others with the
download addresses as urls, before the worker refused them; the bytes read are the same):

- `harness smoke`: ok, no warnings, 205,520,896 bytes in 57 s: one 1 MiB block for the raw (the archive's
  first member), the rest for the label member, which lies 204 MB into its archive.
- `harness crop --n 4`: 4 crops on planes 71 to 449, 255,852,544 bytes in 58 s (the label archive up to
  `post_t063`, and the 50 MB of `fuse_t063` up to the last plane drawn); 3 draws were rejected as unlabelled,
  which is `background: 1` at work (without it every voxel of the label is nonzero). `harness verify` found
  nothing wrong with the crops but the licence the test's record file lacked; their `source.validators` are
  the challenge's (see Known limits). In the overlays of `harness preview` the cell outlines lie on the bright
  membranes of the raw, and the space outside the embryo is unlabelled.
- The url handling, through the loader and `io` on a transport made for the purpose (9 cases): a link answered
  with the challenge and read at the download host through its redirect to the storage; a link that redirects
  to the file, read as given with the download host never asked; a link answered with an HTML page; the
  download host not granted (`HostNotAllowed` names it); neither address a gzip file (the error names both);
  the download address bound directly; a page url and an empty file elsewhere (refused, no second address);
  a member that is not there (the error names the bound url and where it was read).
- Both members against a reading that shares no code with the snippet: the archive through `tarfile`'s stream
  reader (`r|gz`), the member through `gzip.decompress`, whole (327,934,672 bytes each). Six 256 x 256 patches
  on planes 300, 10, 507, 254, 0 and 253 in that order, a 32-plane box, a strided read with a falling z and
  whole planes through the snippet equal it, voxel for voxel, for the raw (values 0..359) and for the label
  (119 ids, 1..199, no 0; planes 0, 10 and 507 hold only id 1). A patch behind a kept state took 0.01 to
  0.03 s, the first one deep in a member 0.1 to 0.5 s.
- The label archive's listing, through the error for a name that is not there: 126 files in archive order
  (125 time points `t000`..`t124` and a `.DS_Store`), 127 AppleDouble records not listed; it starts `t095`,
  `t099`, `t087`, `t050`, `t033`. The raw archive was not listed: its 6.06 GB are more than the test's cap.
- The headers, through the error for a `pixdim_unit` that is no unit: `pixdim x, y, z = 0.4, 0.4, 0.4` in
  both, `xyzt_units` 0 (no unit stated) in `post_t063` and 2 (mm) in `fuse_t063`.
- Archives made for the purpose, served by the harness's range server and read through the loader (54 cases):
  every datatype in both byte orders as `.nii.gz` and as `.nii` members, a 2D file, a member by name, by
  pattern and by default beside AppleDouble records, the listing and its order, a 60 MB member behind a 24 MB
  one read in scattered order with nothing fetched twice and nothing behind it fetched, a member whose ratio
  changes behind a member of zeros (5 requests), `pixdim_unit` against each header unit, scaling,
  `stored_values`, `background` and their refusals, concatenated gzip members and padding in both streams, a
  cut in either stream, a member shorter than its header says, a byte cap that ends the walk and names what was
  met, ustar, GNU and pax tars, a server that ignores Range, and the refusals listed above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
