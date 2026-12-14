# mrc-targz-nested-gzip-member-krokicki-488

Reads one MRC volume that is a member of a gzip-compressed tar archive (`tomos.tar.gz` holding
`starFiles/ts066.st_rec.mrc`), as `zyx`, where the tar may lie under **more than one gzip layer**: a `tar.gz`
that was gzipped a second time, so that its gzip stream inflates to another gzip stream and only that one to the
tar. Exactly one URL per array: the archive's plain URL. The member is named by a param, not by
`<url>::<member>`, because `io` reads `::` as a zip member; an archive that holds one MRC needs no param.

It reads everything `mrc-targz-member-krokicki-161` reads, with the same params and the same result (it is that
snippet's reader with its gzip index made a layer that can stand on another), and supersedes it: `-161` stops at
a twice-gzipped archive with `the gzip stream does not hold a tar archive this snippet can walk: invalid header`.

It is written for members too large to hold: the tomograms it was tested on are 2.8 GB of float32 in a 19 GB
archive. Neither the archive, nor a layer of it, nor the member is held in memory or written anywhere by the
snippet.

- **How many layers.** Read from the file, no param: the archive is inflated as gzip; where the inflated bytes
  start with the gzip magic `1f 8b 08` and are not a tar header (a tar header's checksum field holds the sum of
  its 512 bytes), they are inflated again, up to 4 layers. So one binding can name a plain `tar.gz` and a
  twice-gzipped one side by side. The opened array says what it found as `gzip_layers`.
- **Reaching the rows.** A gzip stream has no index and can be inflated only from its first byte. The snippet
  inflates each layer with `zlib` and builds the missing index as it goes, one per layer: every 8 MiB of
  inflated bytes it keeps the inflater's state (zlib's `copy()`: the 32 kB window and the bit position, about
  40 kB) with the offset the state stands at in the bytes the layer reads. The first layer reads the archive
  through `io.open` (range requests in `io`'s 1 MiB blocks, which `io` caches on disk and counts against the
  job's cap); a further layer reads the inflated bytes of the layer before it. A read then starts, in each
  layer, from the nearest kept state before the bytes it needs, or from where the layer's last read ended when
  that is nearer:
  - rows behind the kept states cost no network. The tar's layer inflates 8 MiB at most to reach them, and a
    layer under it up to 8 MiB more than the bytes that took (at most 17 MiB or so), wherever the rows lie;
  - rows ahead of every state extend the indexes up to them: the compressed bytes from the furthest state to
    the last row asked for, and nothing behind it. A far target is fetched in reads of up to 32 MiB (four 8 MiB
    range requests side by side), sized by the compression ratio seen so far, so the read does not overshoot
    the rows by more than a block of the archive;
  - a layer keeps the compressed bytes it read last (32 MiB at most), since a read ends inside them and the next
    one goes on from there: plane after plane, each layer inflates its bytes once.

  So the first read of plane `z` costs the archive up to that plane, once per job, and every later read of it or
  of a plane before it is cheap. `open_array` inflates only up to the member's MRC header (one 1 MiB block when
  the member is the archive's first, under one layer or two). The index of a 2.8 GB member is about 330 states
  per layer, 13 MB each.
- **`member`** (optional): the member's full name in the tar (`./a/tomo.mrc` and `a/tomo.mrc` are one name), or
  an `fnmatch` pattern for it (`*.mrc`, `*ts066*`; `*` crosses `/`): the first regular member in archive order
  that fits. Default: the first regular member whose name ends in `.mrc`, `.rec` or `.map`. `._<name>` files
  (the AppleDouble records macOS `tar` adds beside a file) are passed over by the default and by a pattern, and
  read only by their exact name. How it is chosen: leave it out for an archive that holds one MRC. For an archive
  that holds several, open it once without the param or with a name that is not there: an archive without a
  fitting member fails with `... set params.member to one of its N files: <name> (<bytes>), ...`, the names and
  sizes of what it holds (the first 40). That error costs the whole archive, since a tar is listed only by
  walking it, and a member further into the archive costs every compressed byte before it, on the first read.
  Where the job's byte cap ends the walk before the archive does, the error is still the cap's
  (`BudgetExceeded`) and it names what the walk passed: `... It has no member '<asked>' among the N files before
  that point: <name> (<bytes>), ...`. Those are the members a job of that cap can reach, in archive order. The
  walk asks for the compressed bytes of a member it passes over in reads sized for the member (up to 32 MiB),
  so a later member takes few requests.
- **`mode0`** (optional, only value `uint8`): as in `mrc-http-3`. Mode 0 follows the header: a file with the IMOD
  stamp (`IMOD` at byte 152) is uint8 0..255, with the top bit flipped when imodFlags bit 0 says the bytes are
  stored signed; a file without the stamp is the MRC2014 int8. `mode0: uint8` reads an un-stamped mode 0 member
  whose bytes are unsigned as uint8. Set it only on evidence that the int8 reading wraps: the record's dtype
  `uint8` with a value range above 127, or negative values where the record says the range starts at 0. It is
  refused on a stamped file and on any other mode, with an error that says why.
- **MRC.** The 1024-byte header is parsed by the snippet: modes 0, 1, 2, 6, 12 (int8, int16, float32, uint16,
  float16), either byte order (MACHST), the extended header (`nsymbt` bytes) skipped. `mapc/mapr/maps` must be
  1, 2, 3; the array is then `zyx` = sections, rows, columns as stored. Another mode or axis order fails at open
  with the header's values. The member must be as long as its header says.
- **Voxel size.** Cell lengths over `mx, my, mz` (over `nx, ny, nz` where they are unset), Å to nm; `None` when a
  cell length is 0 (the tomograms of the example: their voxel size is the paper's, not the header's).
- **Access.** `plane` when one plane is no more than 8 MiB of the file, since a read inflates up to that much
  whatever it asks for; `chunk` (a run of rows) for larger planes. `read` returns the region asked for: per
  plane, one run of inflated bytes from the first row wanted to the last, columns cut after. Planes of one read
  are taken in rising order, so a z-range is one pass over the stream.
- **dtype.** The file's, in native byte order.
- **Several gzip members.** A gzip stream that is several gzip members one after another (`cat a.gz b.gz`, `pigz
  -i`, bgzip) is read as their concatenation, in any layer; zero padding behind the last one is ignored.
- **A server without Range.** Where `io.open` or a range read raises `NeedsFetch`, the archive is staged whole
  with `io.fetch` and inflated from the staged file.

## Known limits

- Bytes and time: the first read of a plane costs the archive up to it, so a job that draws planes across a
  tomogram fetches most of what the archive holds of it, once. A second gzip layer around a gzip stream saves
  nothing, so the 2.8 GB tomogram of the example is about 2.5 GB of its archive; plane 0 is cheap (smoke below),
  the last plane is all of it, and a member behind it costs that much before its first row.
- Requests: one per 8 MiB of the archive at best. zenodo.org counts requests per address and minute and answers
  those over its count with 429, which `io` waits out; while the example was tested most requests were answered
  so (see below), and a read then takes as long as the host makes it.
- `io` keeps the compressed blocks it fetched in the job's staging directory, so a job needs disk for the part
  of the archive it read.
- A gzip CRC is checked only by a read that reaches the end of that layer's stream. Bytes damaged in the middle
  of the archive inflate to wrong values, or fail as `not a gzip stream at byte ...`, which names the layer.
- An archive cut short fails where a read needs the missing bytes or the next ones a layer asks for with them
  (`... is cut short`), naming the layer that ended early.
- One state per 8 MiB and layer is kept for as far as the stream was read (5 MB per inflated GB and layer), and
  each layer holds the compressed bytes of its last read, 32 MiB at most.
- Refused at open, with a message naming the cause: a url with `::`, a file that is not gzip (a plain `.tar`),
  gzip layers that hold no tar (a bare `.mrc.gz`), more than 4 gzip layers, a member that is a link, a sparse
  file or a directory, a member shorter than its header says, complex and 4-bit modes (3, 4, 101), an axis order
  other than 1 2 3.
- Other compressions around or inside the tar (bzip2, xz, zstd) are not read.
- Extended headers are skipped, not parsed (no per-section metadata, no tilt angles). `ispg`/`nz` are not used
  to tell an image stack from a volume: sections are `z`.
- Reads are not thread-safe: one array is read by one thread.

## Example

`examples/zenodo-10521060-fascin-actin-cryoet-segmentation.yaml`: bin3 cryo-ET tomograms of reconstituted
fascin and F-actin bundles with their network segmentations (Zenodo 10521060). `tomos.tar.gz` (19.1 GB) and
`denoised.tar.gz` (2.7 GB) are gzip applied twice; `semSeg_fascin_channel_binarized.tar.gz` (93 MB) and
`semSeg_actin_channel_binarized.tar.gz` (158 MB) are plain `tar.gz`. The binding reads tilt series ts066 from
three of them: the tomogram `starFiles/ts066.st_rec.mrc` (the first member of its archive) and, paired with it,
the fascin and the actin map, all `zyx` 266x1920x1364, float32 (mode 2), no voxel size in the header (cell 0),
access `chunk` (a plane is 10.5 MB).

Tested while it was written:

- `harness smoke`: ok, the three arrays 266x1920x1364, 25,165,824 bytes (plane 0 of each; the actin map of
  ts066 lies behind other members of its archive, the tomogram and the fascin map are their archives' first), in
  6 minutes: zenodo.org answered most requests with 429.
- One process, the plain archive before the twice-gzipped ones, as a job opens them: the fascin archive
  (`gzip_layers` 1), then `tomos.tar.gz` (2), the fascin array read again, then `denoised.tar.gz` (2, default
  member). Opening each cost one 1 MiB block. Rows 0..400 of plane 0 of the tomogram and rows 0..300 of the
  denoised one equal, value for value, what a plain inflate of the archive's first 3 MiB, twice, holds behind
  the member's header; header dmin/dmax there are -127/128 and 0/1.9386, as the record says.
- A member that is not there, on the fascin archive: the error lists its 26 files with their sizes
  (`fascin_channel_binarized/ts066.st_rec_channel1.mrc (2786489344 bytes)` first), for the archive's 93 MB.
- Over a local range server, on archives made for the test: 1 to 4 layers read alike in scattered order and 5
  are refused; a plain archive, a twice-gzipped one and the plain one again on one `io`; the same result as
  `mrc-targz-member-krokicki-161` on a plain `tar.gz` (default member, pattern, `mode0`, AppleDouble records);
  several gzip members and padding in either layer; a cut or damaged layer named in the error; the cap met on
  the walk; a pass through 60 planes inflating each layer once; a walk to the fourth of five 12.6 MB members in
  14 requests at most.
- Not run here: `harness crop` on the tomogram, which fetches up to 2.5 GB from a host that was refusing most
  requests; the mia-data worker runs it on the pull request.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
