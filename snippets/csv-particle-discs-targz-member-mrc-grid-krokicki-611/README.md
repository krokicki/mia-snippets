# csv-particle-discs-targz-member-mrc-grid-krokicki-611

Reads a **CSV table of particles that is a member of a gzip-compressed tar archive** as a label on the grid of
the **MRC micrograph** the particles were picked on, each particle drawn as **the disc its row describes**: its
centre (`X-Coordinate`, `Y-Coordinate`, micrograph pixels) and its `Diameter`. The array is `zyx` `(1, ny, nx)`
`uint16`, 0 for background and the particle's **1-based row number** in the table inside its disc (ids restart in
every file). The axes are the ones the `mrc-http` readers give a single-section micrograph, so the label pairs
with it.

It supersedes `csv-points-targz-member-mrc-grid-i630`, which read the two coordinate columns only: a particle was
one pixel of a 4096x4096 micrograph (or a disc of a size the binding made up), and a reviewer rejected the crops
of `zenodo-10397742-cryovirusdb-virus-particles` made that way ("figure out the annotations"). The annotation is
a particle with a stated size, and the table and its archive say what the size is. Everything else (the archive,
`member`, `archive`, `y_axis`, `radius` without `diameter`, the refusals) is as it was there, and without
`diameter` the two return the same plane.

- **URLs and `archive`: one of two forms.** No globs in either, and the archive's url is always its plain url
  (`.../10033.tar.gz`, never `<url>::<member>`: `io` reads that as a zip member). Both give the same label.
  - `urls: [<micrograph>]` with `archive: <the archive's url>` in the params, for a record whose hosts do not
    include the archive's while the job is granted it (a binding's urls must be on the record's hosts).
  - `urls: [<archive>, <micrograph>]`, in this order, without `archive`, where the archive's host is one of the
    record's.

  **How `archive` is chosen:** it is the url the record or the issue gives for the archive; nothing in a file
  chooses it.
- **`member` (needed).** The table's full name in the tar, e.g.
  `10033/particle_coordinates/FoilHole_10675815_Data_10669764_10669765_20140411_224301_SumCorr.csv`. **How it is
  chosen:** from the snippet's error. Open the archive without `member`, or with a name it does not hold, and the
  error lists the names nearest the one asked for and, per folder, the number of files and the first three. The
  table of a micrograph has the micrograph's file name with `.csv`.
- **`y_axis` (required): `up` or `down`.** Columns are `X`. `down` is `row = Y`; `up` is `row = ny - 1 - Y`, Y
  counted from the last stored row. **The table does not say which, and a wrong choice still passes every shape
  check**, mirrored top to bottom: lay the centres over the micrograph both ways; one way they lie on particles.
- **`diameter` (optional): `angstrom` or `pixel`**, the unit the `Diameter` column counts in. Set, every pixel
  whose distance to a particle's centre pixel is `<= Diameter / 2` (in pixels) gets the particle's id. A pixel in
  reach of several particles goes to the nearest centre (the lower id on a tie), so particles that touch or
  overlap are cut along the line halfway between them and keep one id each; discs are clipped at the border.
  **How it is chosen:** the table does not name its unit, so decide it on the data and say how: with the right
  unit the discs end at the particles' edge (see the example). `angstrom` needs the pixel size:
  - **`optics`**: the full name of a RELION STAR file in the same archive. Its `data_optics` block states the
    pixel size (`_rlnMicrographPixelSize`, else `_rlnImagePixelSize`, Å; a loop or `_label value` lines). Every
    optics group of the file must state the same size. **How it is chosen:** from the snippet's error. Set
    `diameter: angstrom` with neither `optics` nor `angstrom_per_pixel` and open fails with the table's
    `Diameter` values and the archive's `.star` files, each with the pixel size it states:

    ```
    params.diameter: angstrom needs the micrograph's pixel size (... member 10033/particle_coordinates/
    FoilHole_..._234508_SumCorr.csv has Diameter 350): params.optics, a STAR member of the archive whose
    data_optics block states it, or params.angstrom_per_pixel. Its 3 .star files:
    10033/empiar-10033_particles_excluded_exported.star (1.14 Å per pixel);
    10033/empiar-10033_particles_selected_exported.star (1.14 Å per pixel);
    10033/intermediate_data/10033_manual_picked_particles.star (1.14 Å per pixel). Set params.optics to one
    whose particles are this micrograph's, or params.angstrom_per_pixel to the pixel size.
    ```

    A name the archive does not hold, or a member without the block, fails with the same list.
  - **`angstrom_per_pixel`**: the pixel size as a number, where no STAR file of the archive states it; from the
    record or the deposit's documents. Not together with `optics`.

  `pixel` takes the column as it is and accepts neither. A row without a positive `Diameter`, a table without
  the column, or a disc of more than 4096 pixels radius (a wrong unit) is refused.
- **`radius` (optional, default 0), without `diameter` only.** 0: a particle is its centre pixel. `N`
  (1..2048): a mark of that many pixels about every centre, cut between near centres like the discs. For a
  table whose `Diameter` is absent or says nothing; it is the size of a mark, not of the particle.
- **The table.** Comma-separated text with a header line that has exactly one `X-Coordinate` and one
  `Y-Coordinate` column and, for `diameter`, one `Diameter` column; one row per particle. This is the
  `particle_coordinates/*.csv` layout of CryoVirusDB: `X-Coordinate, Y-Coordinate, Diameter, Angle-Psi, Origin X
  (Ang), Origin Y (Ang), Defocus U, Defocus V, Defocus Angle, Phase Shift, CTF B Factor`. A BOM, CRLF line ends
  and blank lines are accepted; a table with only its header is an all-background plane. Coordinates are pixel
  indices: column `floor(X)`, and `floor(Y)` before the flip.
- **The archive is fetched once and inflated once per job.** A tar.gz has no index, so it is staged whole with
  `io.fetch` and walked once: that pass records every regular member's name and size and keeps the bytes of each
  member up to 1 MiB (256 MiB in all). Every later label of the job that names the same archive takes its table
  from what was kept. A larger table (up to 16 MiB) is read by a pass of its own; of a larger STAR file the first
  1 MiB is (`data_optics` is the file's first block), once per job.
- **The micrograph.** Only its 1024-byte header is read, for `nx`, `ny` and `nz`; it must have one section and
  axis order 1 2 3. Either byte order.
- **Refused, at open**, naming the archive, the member and the row: urls in neither form; an archive that is no
  gzip-compressed tar; a member that is missing, a link, stored twice or over 16 MiB; a centre outside the
  micrograph; two rows on the same pixel; a row without numbers; a header without the columns; more than 65,535
  rows; a micrograph with several sections or another axis order; `diameter` with `radius`, `optics` with
  `angstrom_per_pixel`, either of the two without `diameter: angstrom`.
- **Access.** `file`: `open_array` reads the archive, the micrograph header and no pixels. The plane is painted
  at the first `read` and kept (32 MB for 4096x4096); later reads cost no bytes.
- **dtype** `uint16`. **Voxel size** `None`: the label is on the micrograph's grid, and it is the raw's reader
  that states a voxel size. The pixel size read from `optics` is used for the discs only.

## Binding it

One label per micrograph, `pairs_with` its raw, `segmentation_type: instance`. Every label names the same archive
url, so the job fetches and walks it once.

## Known limits

- **The discs are the table's statement, not traced outlines.** Each is a circle of the stated diameter about a
  picked centre. In CryoVirusDB's EMPIAR-10033 tables the diameter is the same 350 in every row.
- **`_rlnImagePixelSize` is the pixel size of the extracted particle images.** It is the micrograph's only when
  the particles were extracted unbinned; `_rlnMicrographPixelSize` is preferred where the block has it. The
  binding checks the discs against the micrograph (below) and says so.
- **With `archive`, the archive is not one of the binding's urls.** `harness fetch` stages the micrographs and
  not the archive, and the worker's check of a binding's hosts sees the micrograph's only.
- **The whole archive is fetched**, whatever the member: right for an archive of coordinate tables (Zenodo
  10397742's nine are 22 MB together), not for one of GBs.
- **It cannot tell whose table a member is.** Any member with the columns is read on the micrograph bound with
  it. CryoVirusDB's archive also holds `false_positives/` tables with the same columns (316 rows in 157 files,
  none of them a row of `particle_coordinates/`): they would be read as given.
- Whether `up` means `ny - 1 - Y` or `ny - Y` cannot be told from particles hundreds of pixels wide; a disc may be
  one pixel off.
- Column names are fixed; gzip only; one table and one single-section MRC per array. Only positions and
  diameters: `Angle-Psi`, the origin offsets and the CTF columns are dropped.
- `diameter: pixel`, `angstrom_per_pixel` and `radius` were tested on the example's files, not in a published
  binding. Only the EMPIAR-10033 archive of the deposit was read; the unit of `Diameter` in the other eight is
  for their bindings to check.

## Example

`examples/zenodo-10397742-cryovirusdb-virus-particles.yaml`: the 22 EMPIAR-10033 micrographs of CryoVirusDB's
`sample_data/` (4096x4096 float32 MRC, read from EMPIAR with `mrc-http-float-ids-i778`, params `{}`) and their 22
tables, members `10033/particle_coordinates/<stem>.csv` of
`https://zenodo.org/records/10397742/files/10033.tar.gz`, with `y_axis: up`, `diameter: angstrom` and `optics:
10033/empiar-10033_particles_selected_exported.star`.

What the annotations are, as measured on the Zenodo tables against the EMPIAR micrographs:

- **`up`.** The centres drawn over `..._224220` (67 particles) and `..._234508` (134), binned 4x: with
  `row = 4095 - Y` every centre lies on a virus particle; with `row = Y` they lie on particles and background
  alike.
- **`Diameter` is Å.** It is 350 in every row of the archive's 997 tables. The archive's three STAR files state
  1.14 Å per pixel, so 350 Å is 307 px, a disc of radius 153.5 px. The raw of `..._234508`, z-scored and averaged
  around its 118 centres that are at least 260 px from the border, by distance from the centre:

  | r (px) | 0-80 | 80-120 | 120-130 | 130-160 | 160-180 | 180-260 |
  |---|---|---|---|---|---|---|
  | mean | -0.21 | -0.10 | +0.06 | +0.18 | +0.11 | +0.02 |

  The particle is dark to r about 120 px and its bright fringe peaks at r 130-160 px: a disc of radius 153.5 px
  ends on the fringe. Read as pixels the disc (radius 175) would end outside it. The discs laid over the
  micrograph cover the particles, one id each, with the background between them left 0.
- **False positives are not in these tables**: none of the 316 rows of `10033/false_positives/` is a row of the
  same micrograph's `particle_coordinates/` table.

Tested while it was written:

- `harness smoke` of the example (22 raws, 22 labels), the job granted the three hosts: ok, every array
  `(1, 4096, 4096)`, no errors, 31,653,018 bytes; the only warnings are the label dtype, which the record gives
  as `unknown`.
- `harness crop --n 8`: 8 crops made, none rejected, no errors, 65,011,712 bytes; `harness verify` finds nothing
  wrong with them but the licence, which the test's record file lacks. A 256x256 crop is smaller than a particle
  (307 px), so `harness preview` shows it as arcs of two to four discs and the cuts between touching ones.
- The label of `..._234508` read whole through the snippet: 134 ids for 134 rows, 56.5 % of the plane, each
  centre pixel holding its row's id, discs of 63,765 to 74,045 pixels (a full one is 74,023); equal on every
  fourth pixel to a direct computation from the CSV (nearest centre within 153.5 px, row `4095 - Y`); a
  256x256 region read equals the same region of the whole plane; `angstrom_per_pixel: 1.14` gives the same plane
  as `optics`. Without `diameter`: 134 marked pixels, as the superseded snippet gives.
- The refusals of `diameter`, `optics`, `angstrom_per_pixel` and `radius` listed above were raised on the real
  archive; the STAR block parser on synthetic blocks (a loop, `_label value` lines, CRLF, several groups,
  `_rlnMicrographPixelSize` beside `_rlnImagePixelSize`, no `data_optics`).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
