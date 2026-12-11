# mrc-targz-member-krokicki-161

Reads one MRC volume that is a member of a gzip-compressed tar archive (`tomo.tar.gz` holding `tomo.mrc`), as
`zyx`. Exactly one URL per array: the archive's plain URL. The member is named by a param, not by
`<url>::<member>`, because `io` reads `::` as a zip member; an archive that holds one MRC needs no param.

It is written for members too large to hold: the tomograms it was tested on are 1.2 GB of float32 in a 1.1 GB
archive (`image-targz-member` refuses a member over 1 GiB, and reads TIFF and PNG only). Neither the archive nor
the member is held in memory or written anywhere by the snippet.

- **Reaching the rows.** A gzip stream has no index and can be inflated only from its first byte. The snippet
  inflates it with `zlib` from compressed bytes that come through `io.open` (range requests in `io`'s 1 MiB
  blocks, which `io` caches on disk and counts against the job's cap), and it builds the missing index as it
  goes: every 8 MiB of inflated bytes it keeps the inflater's state (zlib's `copy()`: the 32 kB window and the
  bit position, about 40 kB) with the archive offset the state stands at. A read then starts from the nearest
  kept state before its first row, or from where the last read ended when that is nearer:
  - rows behind a kept state cost no network and inflate 8 MiB at most, wherever they lie;
  - rows ahead of every state extend the index up to them: the compressed bytes from the furthest state to
    the last row asked for, and nothing behind it. A far target is fetched in reads of up to 32 MiB (four 8 MiB
    range requests side by side), sized by the compression ratio seen so far, so the read does not overshoot
    the rows by more than a block.

  So the first read of plane `z` costs the archive up to that plane, once per job, and every later read of it or
  of a plane before it is cheap. `open_array` inflates only up to the member's MRC header (one 1 MiB block when
  the member is the archive's first). The index of a 2.5 GB member is about 320 states, 13 MB.
- **`member`** (optional): the member's full name in the tar (`./a/tomo.mrc` and `a/tomo.mrc` are one name), or
  an `fnmatch` pattern for it (`*.mrc`, `*_03*`; `*` crosses `/`): the first regular member in archive order
  that fits. Default: the first regular member whose name ends in `.mrc`, `.rec` or `.map`. `._<name>` files
  (the AppleDouble records macOS `tar` adds beside a file) are passed over by the default and by a pattern, and
  read only by their exact name. How it is chosen: leave it out for an archive that holds one MRC. For an archive
  that holds several, open it once without the param or with a name that is not there: an archive without a
  fitting member fails with `... set params.member to one of its N files: <name> (<bytes>), ...`, the names and
  sizes of what it holds (the first 40). That error costs the whole archive, since a tar is listed only by
  walking it. A member further into the archive costs every compressed byte before it, on the first read.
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
  cell length is 0.
- **Access.** `plane` when one plane is no more than 8 MiB of the file, since a read inflates up to that much
  whatever it asks for; `chunk` (a run of rows) for larger planes. `read` returns the region asked for: per
  plane, one run of inflated bytes from the first row wanted to the last, columns cut after. Planes of one read
  are taken in rising order, so a z-range is one pass over the stream.
- **dtype.** The file's, in native byte order.
- **Several gzip members.** A gzip file that is several gzip streams one after another (`cat a.gz b.gz`, `pigz
  -i`, bgzip) is read as their concatenation; zero padding behind the last one is ignored.
- **A server without Range.** Where `io.open` or a range read raises `NeedsFetch`, the archive is staged whole
  with `io.fetch` and inflated from the staged file.

## Known limits

- Bytes and time: the first read of a plane costs the archive up to it, so a job that draws planes across a
  tomogram fetches most of its archive, once. The test below fetched 845 MB of the 1.1 GB archive for four
  crops, in 9.5 minutes at what zenodo.org served (about 1.5 MB/s over four requests at a time); the largest
  archives of that dataset are 2.5 GB. Plane 0 is cheap (smoke: 3 MiB), the last plane is the whole archive.
- `io` keeps the compressed blocks it fetched in the job's staging directory, so a job needs disk for the part
  of the archive it read.
- The gzip CRC is checked only by a read that reaches the end of the stream. Bytes damaged in the middle of
  the archive inflate to wrong values, or fail as `not a gzip stream at byte ...`.
- One state per 8 MiB is kept for as far as the stream was read: 5 MB per inflated GB.
- Refused at open, with a message naming the cause: a url with `::`, a file that is not gzip (a plain `.tar`),
  a gzip that holds no tar (a bare `.mrc.gz`), a member that is a link, a sparse file or a directory, a member
  shorter than its header says, complex and 4-bit modes (3, 4, 101), an axis order other than 1 2 3.
- Extended headers are skipped, not parsed (no per-section metadata, no tilt angles). `ispg`/`nz` are not used
  to tell an image stack from a volume: sections are `z`.
- Reads are not thread-safe: one array is read by one thread.

## Example

`examples/zenodo-18022755-ptk2-actin-adhesion-cryoet.yaml`: cryo-ET tomograms of PtK2 cell adhesions and
their actin segmentations (Zenodo 18022755), 14 pairs `tomo-ExtDatFig1_NN.tar.gz` (1.1-2.5 GB) and
`actin_seg-ExtDatFig1_NN.tar.gz` (3.7-12 MB), each holding one `.mrc` as its only member. The binding reads
pair 03, the smallest tomogram: `zyx` 248x1110x1110, float32 (mode 2) for the tomogram and int8 (mode 0, no
IMOD stamp, values {0, 1}) for the segmentation, voxel size 1.01 nm on every axis, access `plane` for both.

Tested while it was written:

- `harness smoke`: ok, 3,145,728 bytes (plane 0 of both arrays; the tomogram's header and first rows are in
  the archive's first block).
- `harness crop --n 4`: 4 crops on planes 141 and 187, 845,397,759 bytes, 9.5 minutes; `harness verify` found
  nothing wrong with them but the licence the test's record file lacked. In the overlays the segmentation
  stops at the cell edge seen in the tomogram.
- The segmentation read whole through the snippet (0.5 s once its 5.5 MB are fetched; an index of 37 states)
  equals, voxel for voxel, what `mrcfile` reads from the extracted member: int8, values {0, 1}, 10.0%
  foreground. Planes 0..9 of the tomogram, read in scattered order through the index, equal a plain inflate of
  the archive's first bytes. Its gzip stream deflates float32 noise to 0.90 of its size.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
