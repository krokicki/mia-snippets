# tem-simulator-points-mrc-targz-i896

A label only. Marks the particle positions that **TEM-simulator** was given on the grid of the tomogram that was
reconstructed from the simulated tilt series, where the coordinate tables and the tomogram are members of **one
tar.gz archive**: a `zyx` instance label of the tomogram's shape. Written for the TomoTwin simulations (Zenodo
6637357, 12 archives of 0.2 to 2 GB), whose archives look like this (`tomo_simulation_gen.tar.gz`, in archive
order):

```
tomo_simulation_gen/pdbs/*.pdb                                        the proteins simulated (7 files, 29 MB)
tomo_simulation_gen/files_filament/2zwh.pdb, 2zwh.json
tomo_simulation_gen/gen_01.2022-05-17T082627+0200/tiltseries_rec.mrc  the tomogram: 512 x 512 x 200, float32
tomo_simulation_gen/gen_01.2022-05-17T082627+0200/coords/random_seed
        .../coords/vesicle_coords.txt      4 particles
        .../coords/2df7_coords.txt         100 particles; and 1fpy, 1jz8, 1oao, 1e9r, 1avo, 1fzg: one per protein
        .../coords/fiducial_coords.txt     10 particles
        .../coords/occu_map.json           {"2": "vesicle", "3": "2df7", ..., "10": "fiducial"}
        .../coords/occupancy.mrc           int8, 512 x 512 x 200: the class id of every voxel
```

`tomo_simulation_round_4.tar.gz` holds eight such folders, `tomo_01.<timestamp>/` to `tomo_08.<timestamp>/`, one
after another. The record and the issue expected `.coord` files; there are none. One table is one kind of
particle.

## The table

A TEM-simulator particle coordinate file: text, lines that start with `#` are comments, the first other line is
`N C` (particles, columns), and N rows of C numbers follow. The first three columns are **x y z in nm from the
centre of the sample**; the others (three Euler angles in the tested files, `C` = 6) are not read. A BOM, CRLF
line ends and blank lines are accepted.

```
#
  100 6
#
-67.60333286993006 76.69339597951421 -18.637496219067337 266.08916014845255 77.23878895373763 333.25696189181207
```

## Where a particle goes

Fixed by the snippet, not a param, because it is a property of the pipeline that wrote the files and was measured
on them (below):

```
column  x = floor(nx / 2 - Y / voxel)
row     y = floor(ny / 2 + X / voxel)
section z = floor(nz / 2 + Z / voxel)
```

`X Y Z` are the table's columns, `voxel` is the tomogram's own voxel size in nm (MRC header: cell / m, 1.0204 nm
for the tested files), and rows and sections are those of the MRC as stored, i.e. of the array
`mrc-targz-member-krokicki-161` returns. The table's x runs along the rows and its y against the columns: the
reconstruction is turned a quarter against the simulator's frame. A voxel `i` covers `[i, i + 1)` of an axis that
starts at the volume's face, so the coordinate is floored, not rounded.

## The array

- **Axes** `zyx`, shape `(nz, ny, nx)` of the volume's MRC header. `uint16` (`uint32` when a number passes
  65,535). Access `plane`: a plane costs no bytes once the tables are read, so the harness can search a whole
  plane for a particle. `read` paints the region it is asked for and keeps nothing.
- **Values.** 0 for background; a particle holds its **1-based number**: its row in the table, the rows of
  several tables (a pattern) counted on in the order of the tables' names. Background means "no particle centre
  here": with `radius` 0 every voxel of a particle but one is background.
- **Voxel size**: the MRC header's, as the raw's snippet reports it.

## Url and params, and how each is chosen

One url: the archive's plain url (no `::`). None of the params needs `harness describe`.

- `table`: **needed** (the loader does not require it, so that the snippet can answer its absence with a list).
  The coordinate table, named relative to the folder that holds the volume (`coords/1avo_coords.txt`), or an
  `fnmatch` pattern for several (`coords/[0-9]*_coords.txt` for the proteins of the tested data; `*` crosses
  `/`; `._` files are passed over). How it is chosen: bind once without it. The error lists what the folder
  holds: `... from its 9 coordinate tables: coords/vesicle_coords.txt (4 particles), coords/2df7_coords.txt (100
  particles), ... Its other files: coords/random_seed (3 B), ...`. A coordinate table is a file that reads as
  one.
- `volume` (optional): the MRC member whose grid the particles are marked on. It is chosen exactly as
  `member` of `mrc-targz-member-krokicki-161` chooses the raw, so a binding gives both the same value: the
  member's full name, or an `fnmatch` pattern for it (`*/tomo_03.*/tiltseries_rec.mrc`), the first regular member
  in archive order that fits. Default: the first regular member ending in `.mrc`, `.rec` or `.map`. Leave it out
  where the raw's `member` is left out. A value that fits nothing fails with the names and sizes of the archive's
  MRC files (that error costs the whole archive).
- `radius` (optional, voxels, 0 to 512, default 0). 0: a particle is its one voxel. `r > 0`: every voxel within
  `r` voxels of a particle's voxel holds its number, a ball `2r + 1` voxels across cut at the volume's faces; a
  voxel in reach of several particles takes the nearest, the lower number of two equally near. The table gives
  a position and no size, so a ball is the binding's choice of mark, not a segmentation.

## How the archive is read

A gzip stream inflates only from its first byte and a tar is listed only by walking it. The archive is inflated
forward with `zlib` from compressed bytes that come through `io.open` (range requests in `io`'s 1 MiB blocks:
the same blocks the raw's snippet reads, fetched once), in reads of up to 32 MiB sized by the compression ratio
seen so far. A server without Range has the archive staged whole with `io.fetch`.

- The walk is **one per job**, shared by every label that names the archive. Of each member it passes it notes
  the size and the first bytes: all of a member up to 1 MiB (the tables), the 1024-byte MRC header of a larger
  one. Nothing else is kept, and no voxel of the tomogram is read.
- It goes on **to the end of the volume's folder**: the first entry outside the folder that follows the
  volume, or the archive's end (for a `table` given by name, only until that table is met). A later label takes
  a folder behind the walk from the notes and one ahead of it by walking on.
- So a label costs the archive up to the end of its tomogram's folder, since the tables lie behind the 210 MB
  tomogram: all 201 MB of the `gen` archive, 199 MB for the first folder of `round_4`, 1.56 GB for its last.

## Refused, at open

Each error names the archive and the member and says what the snippet reads.

- **A particle outside the volume**: the tables are not of this tomogram, or its header's voxel size is not the
  simulation's. The error gives the grid, what it reaches in nm, the range the tables have, how many particles
  are outside and the first of them.
- A table without the `N C` line, with another number of rows than it announces, or with a row that is not `C`
  numbers; a table that is not text or is over 1 MiB (about 9,000 particles).
- A volume whose header states no voxel size (cell 0): nm cannot be placed on its grid.
- A volume whose mode is not 0, 1, 2, 6 or 12, whose axis order is not 1 2 3, or that is shorter than its header
  says (what `mrc-targz-member-krokicki-161` reads); a member that is a link or a sparse file.
- More or fewer than one url, a url with `::`, a file that is not gzip, a gzip that holds no tar, a gzip stream
  that is cut short.

## Known limits

- **The frame is the tested pipeline's**: TEM-simulator tilt series reconstructed as the TomoTwin simulation
  scripts do (the tomogram's header carries IMOD's stamp). Files of the same table format made another way may
  be turned otherwise; nothing in the table says so, and a wrong frame gives a label of the right shape. Measure
  before binding another deposit.
- **A folder's files are taken to lie together in the tar**, as `tar` writes a directory. A table of the folder
  that the tar holds after an entry of another folder is not seen: a `table` name is then reported as absent,
  and a pattern matches only what came before.
- A fraction of a voxel: the averaged particle sits within 0.2 voxel of the centre of the voxel marked (Tested
  on). A table gives the origin of a protein's PDB frame, which need not be its centre of mass.
- Two particles in one voxel: the lower number keeps it. None in the `gen` archive (each of its 9 tables marks
  as many voxels as it has rows).
- `vesicle_coords.txt` is read like every table, and marks the centres of the vesicles (inside them, not on the
  membrane); it was not checked against the tomogram, 4 points being too few.
- `occupancy.mrc` is not read: it is a volume, which `mrc-targz-member-krokicki-161` reads with
  `member: "*/occupancy.mrc"` (not tested here as a label).
- A particle just outside the volume refuses the label; there is no param to drop it.
- The particles are kept in memory, and `radius` > 0 paints them in a Python loop: fine for the hundreds to
  thousands of a simulated tomogram.
- Reads are not thread-safe during `open_array` (the shared walk); `read` is.

## Tested on

`examples/zenodo-6637357-tomotwin-simulated-tomograms.yaml`: `tomo_simulation_gen.tar.gz`, the raw with
`mrc-targz-member-krokicki-161` and one label per protein (7 tables of 100 particles).

Both archives named below were downloaded whole for the measurements, and the members extracted with `tarfile`.
Standard deviations are the tomogram's (about 68).

- **The frame.** For each of the 16 ways to assign the table's x and y to columns and rows and to mirror the
  three axes (`gen` archive; the 677 of its 700 proteins and 9 of its 10 fiducials that lie at least 14 voxels
  from every face): the mean of the tomogram within 4 voxels of the
  particle minus the mean at 10 to 14 voxels, and how many particles have their own class id at their voxel in
  `occupancy.mrc`.

  | read as | proteins | fiducials | occupancy hits of 710 |
  |---|---|---|---|
  | column -Y, row +X, section +Z (the snippet) | **-0.348** | **-9.94** | **557** |
  | the same with z mirrored | -0.025 | -0.32 | 35 |
  | the 14 others | -0.014 to +0.010 | -0.43 to +0.07 | 0 to 19 |

  Proteins and gold are dark in the tomogram. The second archive agrees: in `round_4`, `tomo_02`, the tomogram
  inside balls of radius 3 around the snippet's marks is -0.130 sd for its 1,200 proteins and -9.96 sd for its
  fiducials, against -0.010 to +0.004 (proteins) with the label mirrored in x, y or z, transposed, or turned by
  180 degrees.
- **Floor, and the voxel size** (`gen` archive; x, y, z in voxels). The tomogram averaged around the voxels the
  snippet marks: the centroid of the averaged dark ball within 5 voxels lies (-0.07, -0.04, -0.05) from the
  centre of the marked voxel for the fiducials and (-0.13, +0.02, -0.12) for 667 proteins together (within 0.25
  for six of the proteins alone; the average of 2df7 is too faint to place). Rounding instead of flooring would
  move every mark half a voxel further on average. A second estimate, the centroid of the dark ball of each of
  the 10 fiducials minus `n / 2 + s / voxel` read as an index, gives (-0.57, -0.42, -0.30) ± (0.02, 0.05, 0.05):
  the density is (-0.07, +0.08, +0.20) from the floored mark's centre and (-0.57, -0.42, -0.30) from the rounded
  one's. That residual does not grow with the distance from the centre (slopes within ±0.0007 voxel per voxel),
  with the header's 1.0204 nm as with the record's 1.02 nm: over the volume's half width the two differ by 0.1
  voxel, less than this can tell, and the snippet takes the header's.
- **The marks.** Every label of the `gen` archive read whole through the snippet (9 tables, by name) equals an
  independent painting of the extracted table, voxel for voxel, as do 20 random regions with steps of each; each
  holds as many marked voxels as the table has rows. `coords/[0-9]*_coords.txt` gives 700 numbers, `coords/*`
  714. With `radius: 4` the 10 fiducials are 10 balls of 257 voxels in which the tomogram averages -653 (volume
  mean 21, sd 67).
- **A second archive, several folders.** `tomo_simulation_round_4.tar.gz` (1,559,088,012 B), one walk:
  the default volume and `coords/6mrc_coords.txt` stop at compressed byte 199,229,440; `volume:
  "*/tomo_02.*/tiltseries_rec.mrc"` walks on to 419,430,400; `tomo_03` to `tomo_08` on to the archive's end
  (614 to 1,214 particles a folder with `coords/*_coords.txt`); a label of `tomo_01` asked for afterwards
  reads nothing more. 12 s in all from a local file.
- **Harness**, on the example binding, from an empty cache: `smoke` ok, 201,326,592 bytes fetched, 2 minutes;
  the warnings are `record has no dtype for role 'label'`, once per label. `crop --n 6` made 6 crops on planes
  72, 104, 149 and 150, each with 1 to 3 particles in its box; every label PNG holds exactly the numbers the
  table puts in its box, at their pixels. `verify` reports only `crop.json has no licence`: the Record block of
  the issue has no licence field.
- **Synthetic archives** (not part of this directory, since a snippet PR adds nothing outside it): the whole
  array and regions (ints, negative ints, steps, reversed) against the expected voxels at the faces of the
  volume; two particles in one voxel; `radius` 1 with ties; several tables by pattern, a 3-column table with a
  BOM and CRLF; tables that precede the volume in the tar; a big-endian header with 2 nm voxels; more than
  65,535 particles; a server without range reads; several gzip members and zero padding behind the stream; and
  every error named above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
