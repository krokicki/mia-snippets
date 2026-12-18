# csv-points-targz-member-mrc-targz-grid-i760

Reads a **CSV table of particle centres that is a member of a tar.gz archive** as a label on the grid of the
**MRC micrograph** the particles were picked on, where that micrograph is **a member of a second, large tar.gz**.
A table holds positions, not pixels, so `read` paints its plane: `zyx` `(1, ny, nx)` `uint16`, 0 for background
and, at each particle's centre pixel, the particle's **1-based row number** in the table (ids restart in every
file). The axes are the ones `mrc-targz-member-krokicki-161` gives a single-section micrograph, so the label pairs
with the raw that reader opens.

It makes the label `csv-points-targz-member-mrc-grid-i630` makes (same columns, `member`, `archive`, `y_axis`,
`radius` and refusals; on synthetic tables the two return equal planes). What is new is where the micrograph is.
That snippet takes the grid from a plain MRC url, and CryoPPP has none: each micrograph is
`<EMPIAR>/micrographs/<stem>.mrc` inside a 14 to 232 GB `<EMPIAR>.tar.gz` on `calla.rnet.missouri.edu`, while the
tables are in the small labels-only `<EMPIAR>.tar.gz` of Zenodo 7934683.

- **Two archives, read in two ways.**
  - *The table archive* is small (Zenodo's `10005.tar.gz` is 441,414 bytes, 63 files). It is staged whole with
    `io.fetch` and walked once per job: that pass records every regular member's name and size and keeps the
    bytes of each member up to 1 MiB (256 MiB in all), and every label of the job that names the archive takes
    its table from it. An archive over 1 GiB is refused before any of it is asked for: it is not a labels
    archive.
  - *The micrograph archive* is not small, and only 1024 bytes of it are wanted: the micrograph's MRC header,
    for `nx`, `ny` and `nz`. A gzip stream inflates only from its first byte, so the archive is inflated forward
    with `zlib` from compressed bytes that come through `io.open` (range requests in `io`'s 1 MiB blocks, cached
    by `io` and counted against the job's cap), as `mrc-targz-member-krokicki-161` reads it, **up to the header
    of the member named and no further**. What is inflated is passed to the tar reader and forgotten: no pixel
    is read, nothing of the archive is held, and no index of inflater states is kept. Reads are sized by how far
    the next tar header is, up to 32 MiB (four 8 MiB range requests side by side), so a member further in is
    reached in few requests and a near one is not overshot by more than a block.
- **One walk per job.** The walk notes, for every member it passes, its size, the compressed offset it was met
  at and the first 216 bytes of its MRC header. A later label of the job that names the same archive takes a
  member behind the walk from those notes (no request, no inflation) and one ahead of it by walking on from
  where the last label stopped. So N labels of one archive cost the archive once, up to the furthest micrograph,
  and the raws that read those micrographs fetch the same blocks, which `io` caches: the labels add no bytes to
  a job that reads their raws.
- **URLs and `archive`: one of two forms.** No globs in either, and each archive's url is its plain url (never
  `<url>::<member>`, which `io` reads as a zip member). Both give the same label.
  - `urls: [<micrograph archive>]` with `archive: <the table archive's url>` in the params. The one url is the
    url of the raw the label pairs with.
  - `urls: [<table archive>, <micrograph archive>]`, in this order, without `archive`.

  **Which of the two to bind:** a binding's urls must be on the record's hosts, and the worker refuses one that
  is not (it refused a CryoVirusDB binding whose label url was on `zenodo.org`). Where the table archive's host
  is one of the record's, bind the two urls. Where it is not and the job is granted the host all the same, bind
  the micrograph archive alone and name the table archive in `archive`, with the reason. The snippet reads it
  through `io` either way, so the job's host allowlist and byte cap hold for it.
- **`archive` (optional).** The table archive's url, for the first form. Anything that is not a url, a url with
  `::`, `archive` together with two urls, one url without it, or the same url for both archives is refused, the
  error saying which forms there are. **How it is chosen:** it is the url the record or the issue gives for the
  labels archive (`https://zenodo.org/api/records/7934683/files/<EMPIAR>.tar.gz/content`); nothing in a file
  chooses it.
- **`member` (needed).** The table's full name in the table archive, e.g.
  `10005/ground_truth/particle_coordinates/stack_0002_2x_SumCorr.csv`. `./a/t.csv` and `a/t.csv` are one name.
  No pattern: one table is one micrograph's. It is not marked `required` in `snippet.yaml` so that the snippet's
  own error can answer when it is missing. **How it is chosen:** from that error. Open the label without
  `member`, or with a name the archive does not hold, and the error lists what it holds: the names nearest the
  one asked for, then per folder the number of files and the first three, e.g. (asked for `stack_0003`, which
  has no table)

  ```
  https://zenodo.org/api/records/7934683/files/10005.tar.gz/content has no member '10005/ground_truth/
  particle_coordinates/stack_0003_2x_SumCorr.csv'. Nearest names: ['10005/ground_truth/particle_coordinates/
  stack_0090_2x_SumCorr.csv', ...]. Set params.member to the full name (folder/file) of one of its 63 files, by
  folder: 10005/ground_truth/ (4 files): empiar-10005_particles_excluded.csv, ...; 10005/ground_truth/
  false_positives/ (29 files): ...; 10005/ground_truth/intermediate_data/ (1 file): ...;
  10005/ground_truth/particle_coordinates/ (29 files): stack_0002_2x_SumCorr.csv, stack_0004_2x_SumCorr.csv, ...
  ```

  This error costs the table archive only; the micrograph archive is not asked for before the table is found.
- **`micrograph` (needed).** The full name, in the micrograph archive, of the MRC the table was picked on, e.g.
  `10005/micrographs/stack_0002_2x_SumCorr.mrc`: the member the paired raw reads. No pattern; of a name the tar
  holds twice, the first (as the raw reader takes it). **How it is chosen:** CryoPPP names a micrograph after its
  table, so it is `<EMPIAR>/micrographs/<the table's file name with .mrc>`; left out, the error says exactly
  that name for the table bound, at no cost to the micrograph archive. A name the archive does not hold cannot be
  answered without walking the archive, and a tar.gz of 15 GB is not walked for an error: see `search_gib`.
- **`search_gib` (optional, default 2).** How far into the micrograph archive, in GiB of compressed bytes, the
  member is looked for. The walk stops at the first member it meets past that and the error lists what was met,
  by folder **in archive order** with the compressed offsets, which is the order of what a member costs:

  ```
  https://calla.rnet.missouri.edu/cryoppp/10005.tar.gz has no member '10005/micrograph/stack_0002_2x_SumCorr.mrc'
  in its first 1105058934 bytes (of 15406917951; the walk stops at the first member met past params.search_gib =
  1 GiB). Nearest names: ['10005/micrographs/stack_0002_2x_SumCorr.mrc']. Set params.micrograph to the full name
  (folder/file) of the MRC the table was picked on, one of the 24 files met so far, by folder in archive order:
  10005/micrographs/ (24 files, met at compressed bytes 219134..1105058934): stack_0002_2x_SumCorr.mrc,
  stack_0003_2x_SumCorr.mrc, stack_0004_2x_SumCorr.mrc, stack_0005_2x_SumCorr.mrc, stack_0006_2x_SumCorr.mrc,
  stack_0010_2x_SumCorr.mrc, stack_0014_2x_SumCorr.mrc, stack_0016_2x_SumCorr.mrc, .... A member further in costs
  every compressed byte before it, for this label and for the raw it pairs with; to look further, set
  params.search_gib higher (a reason is required).
  ```

  (Raised on the real archive with `search_gib: 1`, in 156 s.) An archive that ends before the limit is walked whole and the error
  says so. The answer is kept for the job: asking again costs nothing. **How it is chosen:** leave it out; raise
  it only for a micrograph known to lie further in, which the raw that reads it pays for as well. In
  `10005.tar.gz` the micrographs are stored in name order (as far as its first 5.8 GB were listed) and the 29
  that have a table are among the first 32, all within the first 1.45 GB.
- **The table.** Comma-separated text with a header line that has exactly one `X-Coordinate` and one
  `Y-Coordinate` column, in micrograph pixels; one row per particle. This is CryoPPP's
  `ground_truth/particle_coordinates/*.csv`: `X-Coordinate, Y-Coordinate, Diameter, Angle-Psi, Origin X (Ang),
  Origin Y (Ang), Defocus U, Defocus V, Defocus Angle, Phase Shift, CTF B Factor`. Only the two coordinate
  columns are read. A BOM, CRLF line ends and blank lines are accepted; a table with only its header is an
  all-background plane.
- **The micrograph's header.** Parsed by the snippet: either byte order (MACHST), modes 0, 1, 2, 6, 12, one
  section, axis order 1 2 3. Micrographs of one archive differ in size (`10005.tar.gz` holds 3838x3710 and
  3710x3710 ones), so each label takes its own member's grid.
- **`y_axis` (required): `up` or `down`.** Columns are `X`. Rows are counted against the MRC as stored, i.e. as
  `mrc-targz-member-krokicki-161` returns it: `down` is `row = Y`; `up` is `row = ny - 1 - Y`, Y counted from
  the last stored row (the bottom-left origin many cryo-EM programs use). **The table does not say which, and a
  wrong choice still gives a label that passes every shape check**, mirrored top to bottom. So the binding must
  decide it on the data and say how: average the raw around the centres both ways (see the example); the right
  way shows the particle, the other is flat.
- **Coordinates are pixel indices**: column `floor(X)`, and `floor(Y)` before the flip. All coordinates in the
  29 tables of EMPIAR-10005 are whole numbers.
- **`radius` (optional, default 0).** 0: a particle is its centre pixel and nothing else. `N` (1..2048): every
  pixel whose distance to a centre pixel is `<= N` gets that particle's id; a pixel in reach of several
  particles goes to the nearest centre, the lower id on a tie; discs are clipped at the image border. It is the
  size of a mark that a binding chooses so the points can be seen or trained on, **not the particle's extent**.
- **The `Diameter` column is not used.** It is 142 in every row of the 29 EMPIAR-10005 tables: a picking
  parameter, not a per-particle size.
- **Refused, at open**, naming the archive, the member and the row:
  - the urls: neither of the two forms above; a url with `::`; an `archive` that is no url; one url for both
    archives;
  - the table archive: over 1 GiB; a file that does not start with the gzip magic; a gzip stream that holds no
    tar, ends early or fails its CRC;
  - the table: `member` missing or not in the archive (with the names, as above); a link, a sparse file or a
    directory; a name the tar holds more than once; a member over 16 MiB; a centre outside the micrograph; two
    rows on the same pixel (one particle would be lost); a row without numbers or with a non-finite coordinate;
    a header without the two columns; bytes that are not text; more than 65,535 rows;
  - the micrograph archive: a file that is no gzip stream (the error gives its first bytes), a gzip stream that
    holds no tar or is cut short;
  - the micrograph: `micrograph` missing, or not met (as above); a link or a sparse file; a member shorter than
    an MRC header; a header that is not MRC modes 0, 1, 2, 6, 12 (a TIFF or EER micrograph: the error gives its
    first bytes); several sections; another axis order.
- **Several gzip members.** A gzip file that is several streams one after another is read as their
  concatenation, in both archives; zero padding behind the last one is ignored.
- **A server without Range.** The table archive is fetched whole in any case. A micrograph archive whose
  `io.open` or range read raises `NeedsFetch` is staged whole with `io.fetch` and inflated from the staged file.
- **Access.** `file`: `open_array` reads the table and the header and no pixels. The plane is painted at the
  first `read` and kept (28 MB for 3710x3838); later reads cost no bytes.
- **dtype** `uint16`. **Voxel size** `None`: the table has none.

## Binding it

One label per micrograph, `pairs_with` its raw (`mrc-targz-member-krokicki-161` on the same archive url, its
`member` naming the same micrograph), `segmentation_type: instance` (each particle its own id; the binding schema
has no points type). Every label names the same two archives, so the job fetches the table archive once and walks
the micrograph archive once. With `radius` 0 a 256x256 crop holds at most a few marked pixels; the harness finds
them for its annotation-aimed crops, but an overlay shows single pixels.

## Known limits

- **A micrograph further in costs every compressed byte of the archive before it**, once per job, for the label
  as for its raw: a gzip stream cannot be entered anywhere else. The 29 tables of EMPIAR-10005 reach 1.45 GB into
  its archive. Through `io` the archive came at 1 to 5 MB/s while this was written (a plain stream of it at
  60 MB/s), so a deep micrograph is minutes of fetching; `io` keeps the blocks it fetched in the job's staging
  directory, so the job needs disk for the part of the archive it read.
- **`search_gib` bounds a search, it is not exact**: the walk stops at the first member met past it, so one
  member's length more may be read (57 MB in CryoPPP's 10005). The offsets an error gives are the compressed
  bytes read when a member's tar header was met, which runs up to 256 kB of inflated bytes ahead of it.
- **An error that ends the walk ends it for the job**: the byte cap, a request that failed for good or a broken
  stream leaves the tar reader between two members, so later labels of the job that need a member past that point
  fail with the same error. Members already passed still open.
- **With `archive`, the table archive is not one of the binding's urls.** What the harness does with a binding's
  urls alone leaves it out: `harness fetch` stages the micrograph archive and not the table archive, and the
  worker's check of a binding's hosts sees the micrograph archive's only.
- **It cannot tell whose table a member is.** Any member with the two columns is read on the micrograph bound
  with it: the binding pairs them (same stem). The Zenodo archive also holds `false_positives/` tables with the
  same columns, which would be read, and tables of all micrographs' particles
  (`empiar-10005_particles_selected.csv`). Only the rows of the table bound are in the label, and only a centre
  outside the micrograph or two rows on one pixel give a wrong pairing away.
- **The table and the micrograph must be in two archives.** A table inside the micrograph archive (calla's
  tarballs hold `ground_truth/` too) is not read from it: the table archive is staged whole.
- **MRC micrographs only.** Other EMPIAR tarballs of CryoPPP hold TIFF and EER micrographs (record notes); a
  label on those needs a new snippet. One table and one single-section MRC per array; no stacks, no globs.
- Whether `up` means `ny - 1 - Y` or `ny - Y` (and whether X/Y are pixel indices or pixel edges) cannot be told
  from particles 142 pixels wide; the mark may be one pixel off.
- Column names are fixed. A table with other names, tabs or semicolons, or a STAR file, needs a new snippet.
- gzip only: a `.tar`, `.tar.bz2`, `.tar.xz` or `.tar.zst` is refused. The gzip CRC of the micrograph archive is
  never checked: the walk does not reach the stream's end.
- Only positions: `Angle-Psi`, the origin offsets and the CTF columns are dropped.
- The notes of the walk (a name and 216 bytes per member) and the kept members of the table archive (at most
  256 MiB) stay in memory for the job. The cache is per `io`; a harness whose `io` cannot be a weak-reference key
  would have each label walk the archive from its first byte (`io`'s blocks are still fetched once).
- `radius` and `search_gib` were tested on synthetic archives, not in a published binding.

## Example

`examples/zenodo-7934683-cryoppp-particle-picking.yaml`: CryoPPP (Zenodo 7934683), EMPIAR-10005. Two micrographs,
`stack_0002_2x_SumCorr` and `stack_0004_2x_SumCorr`, members of
`https://calla.rnet.missouri.edu/cryoppp/10005.tar.gz` (15,406,917,951 bytes), read as raws by
`mrc-targz-member-krokicki-161` (`(1, 3710, 3838)` float32), and their coordinate tables, members
`10005/ground_truth/particle_coordinates/<stem>.csv` of
`https://zenodo.org/api/records/7934683/files/10005.tar.gz/content` (441,414 bytes; 63 files, 29 of them in
`particle_coordinates/`), 88 and 58 particles, `y_axis: up`. They are the first two micrographs of the archive
that have a table (`stack_0003` has none), met at compressed bytes 0 and 96 MB. Each label's url is the
micrograph archive and the table archive is its `archive`.

How `up` was decided: the raw (read through `mrc-targz-member-krokicki-161`) was binned 4x, z-scored and averaged
in a window around every centre, with the label read both ways through this snippet. Mean by distance from the
centre, minus the mean at 144-240 px:

| micrograph | y_axis | particles | r < 16 px | 16-32 | 32-48 | 48-64 | 64-96 | 96-144 |
|---|---|---|---|---|---|---|---|---|
| `stack_0002` | up | 88 | -0.067 | -0.130 | -0.104 | +0.070 | +0.010 | +0.006 |
| `stack_0002` | down | 88 | -0.012 | -0.020 | -0.014 | -0.005 | -0.008 | +0.000 |
| `stack_0004` | up | 58 | -0.021 | -0.109 | -0.104 | +0.084 | +0.023 | +0.010 |
| `stack_0004` | down | 58 | +0.037 | -0.006 | +0.000 | -0.018 | +0.001 | +0.002 |
| `stack_0005` | up | 68 | -0.057 | -0.120 | -0.088 | +0.068 | +0.020 | +0.002 |
| `stack_0005` | down | 68 | -0.026 | -0.002 | -0.004 | -0.004 | +0.000 | -0.013 |
| `stack_0006` | up | 65 | -0.054 | -0.123 | -0.102 | +0.075 | +0.024 | +0.003 |
| `stack_0006` | down | 65 | -0.034 | +0.002 | +0.014 | +0.001 | +0.002 | -0.001 |

`up` shows a dark particle within 48 px of the centre inside a bright fringe at 48-64 px on all four micrographs;
`down` has no such profile. (Particles near the border, whose window leaves the image, are not in the averages:
50 to 76 per micrograph are.) It is the answer `csv-points-targz-member-mrc-grid-i630` found for CryoVirusDB, from
the same group.

Tested while it was written:

- `harness smoke` of the example (2 raws, 2 labels), the job granted `calla.rnet.missouri.edu` and `zenodo.org`:
  ok, every array `(1, 3710, 3838)`, no errors, 97,958,982 bytes; the only warnings are the dtypes (the record
  gives the sample movie's `uint16` for the raw and `unknown` for the label). With the first pair alone:
  4,635,718 bytes. Granted `calla.rnet.missouri.edu` only, the label fails with `HostNotAllowed` naming
  `zenodo.org`.
- `harness crop --n 4`: 4 crops made, none rejected, no errors, 104,857,600 bytes; `harness verify` found
  nothing wrong with them but the licence, which the test's record file lacked.
- The labels of `stack_0002`, `0004`, `0005` and `0006` read whole through the snippet equal a direct parse of
  their members (`tarfile` + `csv`, id k at row `3709 - Y`, column `X`), with as many ids and marked pixels as
  the table has rows (88, 58, 68, 65), in both url forms. The first label cost one 1 MiB block of the micrograph
  archive; each later one the blocks from the last label's micrograph to its own (96.5, 47.2 and 48.2 MB), 193 MB
  for the four. `radius: 40` on `stack_0006`: 65 ids, 2.3 % of the plane.
- The errors quoted above were raised on the real archives: a table that is not there (`stack_0003`), `member`
  and `micrograph` left out (no byte of the micrograph archive asked for), and a micrograph name that is not
  there with `search_gib: 1` (912 MB more fetched, 24 members listed); `stack_0062`, which that walk had passed,
  then opened from its notes in no time and no bytes.
- Over a local range server, on synthetic archives, tables and MRC headers (24 tests): both `y_axis` values and
  `radius`; both url forms; equal planes to `csv-points-targz-member-mrc-grid-i630` on the same table with the
  micrograph as a plain file; members of different sizes and byte orders in one archive; three labels of one
  micrograph archive walking it once, the later ones resuming and a member behind the walk costing no request;
  one GET of the table archive; the search limit (with the GiB lowered to a MiB) and its answer kept; a name not
  in an archive walked whole; long (pax and GNU) and `./` member names; a gzip file of two streams with padding;
  a server that ignores Range; the byte cap ending the walk for the job while passed members still open; every
  refusal listed above but a sparse member, the 16 MiB table and the 65,535 rows.
- `ci/check_pr.py` passes on the commit that adds the snippet, and the repository's harness tests pass.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
