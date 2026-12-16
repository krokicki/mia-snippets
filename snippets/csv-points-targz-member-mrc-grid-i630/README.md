# csv-points-targz-member-mrc-grid-i630

Reads a **CSV table of particle centres that is a member of a gzip-compressed tar archive** as a label on the
grid of the **MRC micrograph** the particles were picked on. A table holds positions, not pixels, so `read` paints
its plane: `zyx` `(1, ny, nx)` `uint16`, 0 for background and, at each particle's centre pixel, the particle's
**1-based row number** in the table (ids restart in every file). The axes are the ones `mrc-http-3` gives a
single-section micrograph, so the label pairs with it.

It makes the label `csv-points-mrc-grid` makes of a table that is a plain file (same columns, `y_axis`, `radius`
and refusals; on synthetic tables the two return equal planes). What is new is where the table is: CryoVirusDB's
coordinate CSVs are left only inside Zenodo's `<EMPIAR id>.tar.gz`, and `io` reads `<url>::<member>` as a zip
member, so a tar member cannot be a url.

- **URLs and `archive`: one of two forms.** No globs in either, and the archive's url is always its plain url
  (`.../10033.tar.gz`, never `<url>::<member>`). Both give the same label.
  - `urls: [<micrograph>]` with `archive: <the archive's url>` in the params. The one url is the micrograph
    (`.mrc`) the table belongs to, normally the url of the raw the label pairs with.
  - `urls: [<archive>, <micrograph>]`, in this order, without `archive`.

  **Which of the two to bind:** a binding's urls must be on the record's hosts, and the worker refuses one that
  is not (`host 'zenodo.org' is not one of the record's hosts ['calla.rnet.missouri.edu', 'ftp.ebi.ac.uk']`).
  Where the archive's host is one of the record's, bind the two urls. Where it is not, and the record names the
  deposit all the same (CryoVirusDB's does, in `technical.inspected_urls` and its layout) and the job is granted
  its host, bind the micrograph alone and name the archive in `archive`, with the reason. The snippet reads it
  through `io` either way, so the job's host allowlist and byte cap hold for it: a job that is not granted the
  host fails with `host_not_allowed` naming it (tested: `zenodo.org`).
- **`archive` (optional).** The archive's url, for the first form. Anything that is not a url, a url with `::`,
  `archive` together with two urls, or one url without it is refused, the error saying which forms there are.
  **How it is chosen:** it is the url the record or the issue gives for the archive; nothing in a file chooses
  it.
- **`member` (needed).** The table's full name in the tar, e.g.
  `10033/particle_coordinates/FoilHole_10675815_Data_10669764_10669765_20140411_224301_SumCorr.csv`. `./a/t.csv`
  and `a/t.csv` are one name. No pattern: one table is one micrograph's. It is not marked `required` in
  `snippet.yaml` so that the snippet's own error can answer when it is missing. **How it is chosen:** from that
  error. Open the archive without `member`, or with a name it does not hold, and the error lists what it holds:
  the names nearest the one asked for (the same file name in another folder, else the nearest by spelling), then
  per folder the number of files and the first three, e.g.

  ```
  https://zenodo.org/records/10397742/files/10033.tar.gz has no member '10033/ground_truth/particle_coordinates/
  FoilHole_..._224301_SumCorr.csv'. Nearest names: ['10033/particle_coordinates/FoilHole_..._224301_SumCorr.csv'].
  Set params.member to the full name (folder/file) of one of its 1159 files, by folder: 10033/ (4 files): ...;
  10033/false_positives/ (157 files): ...; 10033/intermediate_data/ (1 file): ...;
  10033/particle_coordinates/ (997 files): FoilHole_..._224301_SumCorr.csv, ...
  ```

  The table of a micrograph has the micrograph's file name with `.csv`, so the folder is all that has to be
  learnt. The error is raised before the micrograph is asked for.
- **The archive is fetched once and inflated once per job.** A tar.gz has no index and inflates only from its
  first byte, so the archive is staged whole with `io.fetch` (one request for a small one, cached by `io`) and
  walked once: that pass records every regular member's name and size and keeps the bytes of each member up to
  1 MiB (256 MiB in all). Every later label of the job that names the same archive takes its table from what was
  kept: no request, no inflation. A table larger than 1 MiB (up to 16 MiB), or one past the 256 MiB, is read by a
  pass of its own that ends at it. For CryoVirusDB's `10033.tar.gz`: 4,390,042 bytes fetched, 23.7 MB inflated,
  5.1 MB of small members kept, and its 22 bound labels cost that once.
- **The table.** Comma-separated text with a header line that has exactly one `X-Coordinate` and one
  `Y-Coordinate` column, in micrograph pixels; one row per particle. This is the `particle_coordinates/*.csv`
  layout of CryoVirusDB (and of CryoPPP, from the same group): `X-Coordinate, Y-Coordinate, Diameter, Angle-Psi,
  Origin X (Ang), Origin Y (Ang), Defocus U, Defocus V, Defocus Angle, Phase Shift, CTF B Factor`. Only the two
  coordinate columns are read. A BOM, CRLF line ends and blank lines are accepted; a table with only its header
  is an all-background plane.
- **The micrograph.** Only its 1024-byte header is read (one range request of `io`'s first 1 MiB block), for
  `nx`, `ny` and `nz`; it must have one section and axis order 1 2 3. Either byte order.
- **`y_axis` (required): `up` or `down`.** Columns are `X`. Rows are counted against the MRC as stored, i.e. as
  `mrc-http-3` returns it: `down` is `row = Y`; `up` is `row = ny - 1 - Y`, Y counted from the last stored row
  (the bottom-left origin many cryo-EM programs use). **The table does not say which, and a wrong choice still
  gives a label that passes every shape check**, mirrored top to bottom. So the binding must decide it on the
  data and say how: average the raw around the centres both ways (see the example); the right way shows the
  particle, the other is flat.
- **Coordinates are pixel indices**: column `floor(X)`, and `floor(Y)` before the flip. All coordinates in the
  tested files are whole numbers.
- **`radius` (optional, default 0).** 0: a particle is its centre pixel and nothing else. `N` (1..2048): every
  pixel whose distance to a centre pixel is `<= N` gets that particle's id; a pixel in reach of several
  particles goes to the nearest centre, the lower id on a tie; discs are clipped at the image border. It is the
  size of a mark that a binding chooses so the points can be seen or trained on, **not the particle's extent**.
- **The `Diameter` column is not used.** In the EMPIAR-10033 tables it is 350 in every row, while
  `csv-points-mrc-grid` measured particles about 220-260 px across in these micrographs (the averages below agree:
  dark inside r 80 px, a bright fringe at r 120-160 px). It is a picking parameter in an unstated unit, not a
  per-particle size in pixels.
- **Refused, at open**, naming the archive, the member and the row:
  - the urls: neither of the two forms above (one url without `archive`, two with it, none, three);
  - the archive: a url with `::`, or an `archive` that is no url; a file that does not start with the gzip magic (a
    plain `.tar`, a zip, a bare CSV: the error gives its first bytes); a gzip stream that holds no tar, ends early
    or fails its CRC;
  - the member: missing or not in the archive (with the names, as above); a link, a sparse file or a directory;
    a name the tar holds more than once; a member over 16 MiB;
  - the table: a centre outside the micrograph; two rows on the same pixel (one particle would be lost); a row
    without numbers or with a non-finite coordinate; a header without the two columns; bytes that are not text;
    more than 65,535 rows;
  - the micrograph: several sections, another axis order, or a header that is not MRC (modes 0, 1, 2, 6, 12).
- **Several gzip members.** A gzip file that is several streams one after another is read as their
  concatenation.
- **A server without Range.** The archive is fetched whole in any case; a micrograph whose `io.open` raises
  `NeedsFetch` is staged whole with `io.fetch` for its header.
- **Access.** `file`: `open_array` reads the archive, the micrograph header and no pixels. The plane is painted
  at the first `read` and kept (32 MB for 4096x4096); later reads cost no bytes.
- **dtype** `uint16`. **Voxel size** `None`: the table has none.

## Binding it

One label per micrograph, `pairs_with` its raw, `segmentation_type: instance` (each particle its own id; the
binding schema has no points type). Every label names the same archive url (as `archive` or as its first url), so
the job fetches and walks it once. With `radius` 0 a 256x256 crop holds at most a few marked pixels; the harness
finds them for its annotation-aimed crops, but an overlay shows single pixels.

## Known limits

- **With `archive`, the archive is not one of the binding's urls.** What the harness does with a binding's urls
  alone leaves it out: `harness fetch` stages the micrographs and not the archive, so a job without the
  archive's host cannot read the labels from the cache; and the worker's check of a binding's hosts sees the
  micrograph's only. The form is for a record that names the deposit but does not list its host; correcting the
  record and binding the two urls is the other way.
- **The whole archive is fetched**, whatever the member: its size is what one label costs, once per job. That
  is right for an archive of coordinate tables (Zenodo 10397742's nine are 22 MB together); an archive of GBs
  that happens to hold a table is not what this is for (`mrc-targz-member-krokicki-161` shows how a large
  tar.gz is read by range).
- The kept members stay in memory for the job (at most 256 MiB), and the index of names with them. The cache is
  per `io`; a harness whose `io` cannot be a weak-reference key would have the staged archive walked for each
  label (still one fetch).
- **It cannot tell whose table a member is.** Any member with the two columns is read on the micrograph bound
  with it: the binding pairs them (same file name). CryoVirusDB's archive also holds one table of all
  micrographs' particles (`empiar-10033_particles_selected_exported.csv`) and `false_positives/` tables with the
  same columns; the first is refused only because two of its rows share a pixel, the second would be read. Only
  the rows of the table bound are in the label.
- Whether `up` means `ny - 1 - Y` or `ny - Y` (and whether X/Y are pixel indices or pixel edges) cannot be told
  from particles hundreds of pixels wide; the mark may be one pixel off.
- Column names are fixed. A table with other names, tabs or semicolons, or a STAR file, needs a new snippet.
- gzip only: a `.tar`, `.tar.bz2`, `.tar.xz` or `.tar.zst` is refused. One table and one single-section MRC per
  array; no stacks, no globs, no micrograph in another format or inside an archive.
- Only positions: `Angle-Psi`, the origin offsets and the CTF columns are dropped.
- `radius` was tested on synthetic tables and by reading one of the example's labels with it (`radius: 110` on
  `..._224301`: 69 ids, 15.6 % of the plane), not in a published binding.

## Example

`examples/zenodo-10397742-cryovirusdb-virus-particles.yaml`: the 22 EMPIAR-10033 micrographs of CryoVirusDB's
`sample_data/` (4096x4096 float32 MRC, read from EMPIAR with `mrc-http-3`; the authors' server answers 404) and
their 22 coordinate tables, members `10033/particle_coordinates/<stem>.csv` of
`https://zenodo.org/records/10397742/files/10033.tar.gz` (4,390,042 bytes; 1159 files, 997 of them in
`particle_coordinates/`), `y_axis: up`. Each label's url is its micrograph and the archive is its `archive`: the
record's hosts are `calla.rnet.missouri.edu` and `ftp.ebi.ac.uk`, and the test crops refused the binding that had
the Zenodo url first (`host 'zenodo.org' is not one of the record's hosts`). All 22 members are in the archive: 5
to 134 particles each, 1721 in all.

How `up` was decided, on the Zenodo tables against the EMPIAR micrographs: the raw was binned 8x, z-scored and
averaged in a window around every centre, with the label read both ways through this snippet.

| micrograph | y_axis | particles | r < 80 px | r 120-160 px | r 240-320 px |
|---|---|---|---|---|---|
| `..._224220` | up | 67 | -0.14 | +0.54 | +0.27 |
| `..._224220` | down | 67 | -0.11 | -0.16 | -0.15 |
| `..._234508` | up | 134 | -0.44 | +0.32 | -0.06 |
| `..._234508` | down | 134 | +0.03 | -0.01 | +0.03 |
| `..._224301` | up | 69 | -0.08 | +0.54 | +0.23 |
| `..._224301` | down | 69 | +0.04 | +0.01 | +0.03 |

`up` shows a dark particle inside a bright fringe on all three micrographs; `down` has no such profile (flat).
This repeats what `csv-points-mrc-grid` measured on the authors' copies of `..._224220` and `..._234508`.

Tested while it was written (the first three again with the example as it is now, urls `[micrograph]` and
`archive`):

- `harness smoke` of the example (22 raws, 22 labels), the job granted `ftp.ebi.ac.uk` and `zenodo.org`: ok,
  every array `(1, 4096, 4096)`, no errors, 31,653,018 bytes; the only warnings are the label dtype, which the
  record gives as `unknown`. Granted the record's two hosts only, it fails with `host_not_allowed: zenodo.org`.
- `harness crop --n 4`: 4 crops made, none rejected, no errors, 48,430,234 bytes.
- All 22 labels read whole through the snippet equal a direct parse of their members (`tarfile` + `csv`, id k
  at row `4095 - Y`, column `X`), with as many ids and marked pixels as the table has rows (1721 in all; label
  0, `..._224301`, the read the stage failed on: `(1, 4096, 4096)`, 69 ids). Label 0 bound the other way, urls
  `[archive, micrograph]`, is the same plane. The refusals of the url forms were raised on the real files.
- With the two urls (the first version of the example): `harness smoke` of raw 0 and its label ok, both
  `(1, 4096, 4096)`, 9,632,922 bytes; `harness crop --n 4` gave 16-bit label PNGs with one or two particle ids
  in each crop, and `harness verify` found nothing wrong with them but the licence, which the test's record
  file lacked.
- Over a local range server, on synthetic archives, tables and MRC headers: both `y_axis` values and `radius`;
  equal planes to `csv-points-mrc-grid` on the same table as a plain file; four labels of one archive cost one
  GET of it and one inflation; one request for the micrograph; a table over 1 MiB read by its own pass; long
  (pax) and `./` member names; a gzip file of two streams; a server that ignores Range; every refusal listed
  above but that of a sparse member (the 16 MiB bound with the bound lowered).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
