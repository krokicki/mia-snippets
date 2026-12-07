# pgm-targz-glob-krokicki-31

Reads the PGM members (netpbm grey maps) of a gzip-compressed tar archive (`.tar.gz`) as one array: the members
a glob over their names matches, one per z plane, in name order. It is `image-targz-glob` for a format that
snippet rejects by its magic bytes (`not a PNG or JPEG file: header=b'P5 400 4'`).

- **URL.** Exactly one per array: the archive's plain URL. The members are named by a param, not by
  `<url>::<glob>`, because `io` reads `::` as a zip member.
- **`members`** (required): a glob over the full member names in the tar (`fnmatch` syntax, case-sensitive:
  `*`, `?`, `[...]`; `*` also crosses `/`), e.g.
  `CellDetect_v1.0/phasecontrast/trainPhasecontrast/im[0-9][0-9].pgm`. A name without glob characters is one
  member, and the scan stops at it. Only regular files match.
- **Choosing `members`.** The snippet says what the archive offers. A glob that matches nothing raises with
  every PGM member of the archive (told by its first bytes, `P2` or `P5`, not by its name), listed by folder
  with each folder's first and last name and its number of files:
  `its PGM members (P2 or P5 magic) are CellDetect_v1.0/phasecontrast/testPhasecontrast/{im01.pgm ... im11.pgm}
  (11); CellDetect_v1.0/phasecontrast/trainPhasecontrast/{im01.pgm ... im11.pgm} (11)`. So a first binding
  with any glob (`*.pgm` reads every one, a name that does not exist lists them) gives the folders to choose
  from; no other tool has to know the format. A glob that matches a member that is not a PGM raises naming the
  member and its first bytes, and one that matches PGMs of different shape or bit depth raises listing each
  shape and dtype with its members, so the glob can be narrowed to one of them.
- **Files.** PGM, both encodings, told apart by the magic number:
  - `P5` (binary): the header, then the samples as raw bytes, row by row. One byte per sample when the header's
    maxval is below 256, two bytes, most significant first, otherwise.
  - `P2` (plain): the header, then the samples as decimal numbers separated by white space.

  The header is the magic number, width, height and maxval, separated by white space, with `#` comments to the
  end of a line allowed between them, and one white space character before the raster. It must end in the
  member's first 64 KiB. Other netpbm files (`P1`, `P4` bitmaps, `P3`, `P6` colour, `P7` PAM) raise, named as
  what they are.
- **Axes and shape.** `zyx`, z in the order of the member names (plain string order, whatever order the archive
  stores them in); with one member the z axis is dropped (`yx`). A PGM is `height` rows of `width` samples, top
  row first: y is the row, x the column. Every matched member must have the first's width, height and dtype;
  the headers of all of them are read at open, so one that differs raises there, not at a later `read`.
- **dtype and values.** `uint8` when maxval is below 256, `uint16` (native byte order) otherwise. The samples
  are returned as stored. They are not rescaled by maxval: a file with maxval 15 returns 0..15. Members of one
  array may state different maxvals within one dtype.
- **Reaching the members.** A tar.gz has no index and cannot be read by range. `open_array` opens the archive
  with `io.open` and inflates the gzip stream from its first byte, once, to read the member names and the PGM
  headers of the matched members: that costs every compressed byte up to the last member wanted, and nothing
  behind it. The scan asks `io` for 1 MiB, then 2, 4, ... up to 32 MiB at a time. The archive is never fetched
  whole, unless the server has no Range or Content-Length (`NeedsFetch`), where `io.fetch` stages it.
- **`count`** (optional): how many members the glob is to match. The scan stops at the `count`-th match in
  archive order; fewer matches raise, with the archive's PGM members listed. Without it the archive is inflated
  to its end, which for a multi-GB archive is all of its bytes. A match further into the archive than the
  `count`-th is not seen, so `count` is for a folder whose full number of files is known (tar stores a folder's
  files together); give that number and the reason in the binding. A small archive needs no `count`.
- **Access.** `plane`: one member is one z plane. The scan keeps no pixels. For each matched member it keeps a
  copy of the inflater's state at the 1 MiB step of the archive the member starts in (its 32 KiB window and
  counters, shared by the members of one step). `read` re-enters the gzip stream there and, for a binary member, inflates
  on to the last row of the region and no further, then returns the rows and columns asked for: a region costs
  at most 1 MiB of compressed bytes before its member plus the member down to the region's last row, served
  from `io`'s block cache, so there is no network after the scan. A plain (`P2`) member has no fixed place for
  a row and is decoded whole; the last one decoded is kept.
- **Voxel size:** `None`; a PGM header holds no pixel size. Take it from the record.

## Known limits

- Bytes and time: the scan costs the archive's compressed bytes up to the last member wanted, on every job
  (the block cache is per job). Members deep in a multi-GB archive can pass the job's byte cap
  (`BudgetExceeded`); bind folders near the archive's start, with `count`.
- Each array scans the archive itself. Two arrays on one archive share the bytes through `io`'s cache but each
  inflates the stream again.
- Plane order is the plain string order of the full member names: `im2.pgm` sorts behind `im10.pgm`. Numbers
  must be zero-padded (as `im01` .. `im11` are) for the order to be the numeric one; there is no param to order
  by a part of the name.
- A PGM file may hold several images one behind the other; only the first of a member is read, and bytes behind
  its raster are ignored. A binary member shorter than its header's raster raises at open, a plain one with
  too few numbers, a token that is not a number or a sample above maxval at `read`.
- Samples above maxval in a binary member are returned as stored, unchecked.
- A header written with a comment behind maxval, or with CR LF behind maxval, is read as the format defines it
  (one white space character, then the raster), which shifts such a file's raster.
- Grey only: no PPM colour, no PBM bitmap, no PAM. Members of differing shape cannot be one array.
- Only `.tar.gz`; a plain `.tar`, `.tar.bz2` or `.tar.xz` is not read. One archive per array. Zero bytes behind
  a gzip stream are skipped, as `gzip` does; other trailing bytes that are not another gzip stream raise.
- A region near the end of a very large binary member costs the inflation of the member up to it: the stream
  is re-entered before a member, not inside one.

## Example

`examples/zenodo-344888-hela-phase-contrast-gt.yaml`: 2D phase contrast images of HeLa cells with ground truth
masks (Zenodo 344888). The Zenodo deposit holds the labels only; the raw images are the demo data of the Oxford
VGG CellDetect software, `CellDetect_v1.0.tar.gz` (3,078,999 bytes), members
`CellDetect_v1.0/phasecontrast/trainPhasecontrast/im01.pgm` .. `im11.pgm`, each `P5 400 400 255`. This snippet
reads them as `zyx` (11, 400, 400) `uint8`; its output is bit for bit what Python's `tarfile` and
`numpy.frombuffer` give for the same members.

The labels `DS06_01_gt.tif` .. `DS06_11_gt.tif` are read with `image-tiles-glob-krokicki-9` from their 11 plain
URLs with `dtype: uint16`, as `zyx` (11, 400, 400): nine of the files are LZW `uint16` holding {0, 257} and two
(`DS06_02`, `DS06_09`) uncompressed `uint8` holding {0, 255}, which `tiff-series-http` (the draft's choice)
refuses at the read of those two planes. `original-image-list.txt` in the deposit pairs `DS06_NN` with
`trainPhasecontrast/imNN.pgm`, and the mask outlines lie on the cells of the same-numbered image.

`harness smoke` on this binding: `ok`, raw and labels (11, 400, 400), no warnings, 3,085,637 bytes fetched (the
archive whole, since the train folder is its last, and the first label file). `harness describe --binding
--planes 11` read all 11 label planes. `harness crop --n 4` made 4 crops, and `harness verify` passed all 4
once the record given to `crop` named a licence: the issue's Record block carries none, and with it as it is
`verify` reports `crop.json has no licence` for each crop and nothing else.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
