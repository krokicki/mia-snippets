# mrc-zip-cmm-traces-krokicki-129

Reads a tomogram and the filament traces picked in it. Written for Zenodo 12702199 (denoised cryo-ET tomograms
of F-actin under myosin-generated forces, with Chimera marker files of the traced filaments):

```
denoised_tomos.zip   27 members, all DEFLATED: tension_01..17.mrc, compression_01..10.mrc
                     MRC mode 2 float32, e.g. tension_04.mrc zyx 375 x 926 x 959, 1,332,052,024 B (18.5 MB deflated)
cmm_files.zip        128 members in 17 folders, one file per filament and version:
                     <tomo>/<tomo>_fil<N>.cmm            the picked markers  (13 to 140 a file, 3 to 52 voxels apart)
                     <tomo>/<tomo>_fil<N>_smoothed.cmm   the same trace resampled along a spline (124 to 1,487 markers)
```

A marker file is XML, one marker a line, with no `<link>` in any of the 128:

```
<marker_set name="marker set 1">
<marker id="1" x="173.54" y="225.07" z="137.16" r="1" g="1" b="0" radius="1"/>
...
</marker_set>
```

One snippet reads both arrays, because the label needs the tomogram's grid and the tomogram is a deflated zip
member that no other MRC snippet reads. What the `urls` hold decides which array is opened.

## Urls

Plain URLs, zip members (`<zip>::<member>`) or globs (`<zip>::<glob>`, `io.expand`), in any order. The files are
told apart by their first bytes: text that starts with `<` is a marker file, anything else is read as an MRC.

- **Raw**: exactly one MRC volume and nothing else. A glob must match one file: tomograms differ in shape
  (`compression_08.mrc` is 314 x 1001 x 960), so each is its own array.
- **Label**: the same MRC volume and one or more marker files of its filaments, normally by a glob over file
  names: `denoised_tomos.zip::tension_04.mrc` and `cmm_files.zip::*/tension_04_fil*_smoothed.cmm`.

## The raw

`zyx`, shape `(nz, ny, nx)`, read as `mrc-http-3` reads an MRC (without its `mode0` param): modes 0, 1, 2, 6 and
12, either byte order, an extended header skipped, mode 0 as uint8 under the IMOD stamp, `mapc/mapr/maps` 1 2 3
only. Voxel size from the header's cell (`None` when it is 0, as in the tested files: the record gives 0.96 nm).

- A plain URL or a **stored** member is read by range: one request for the rows of a plane a read asks for.
  Access `chunk`.
- A **deflated** member (or a server without Range) cannot be read by range. It is staged whole with `io.fetch`
  at open, which inflates it into the cache and checks its CRC, and rows are read from the staged file. Access
  `file`. For the tested dataset that is about 24 MB from Zenodo and 1.2 to 1.3 GB on disk per tomogram, at open,
  for every tomogram a binding names.

## The label

`zyx` instance ids on the grid of the MRC, whose header alone is read (through the cache when the raw has staged
it). `uint16` (`uint32` for a filament number above 65,535). Access `plane`: a plane costs no bytes once the marker
files are read, so the harness can search a whole plane for a trace. `read` paints the region it is asked for.

- **Ids.** Filament N of the file name `_fil<N>` holds id N; 0 is background, "no traced centre line here".
  Ids are the files' own numbers, so `compression_08_fil10` is 10 whatever the order of the urls.
- **Pairing by name.** Every marker file must be named `<tomogram>_fil<N>.cmm` or
  `<tomogram>_fil<N>_<version>.cmm`, `<tomogram>` being the MRC's file name without its extension. A file named
  for another tomogram is refused: the zip's folder `tension_16/` holds `tension_17_fil1.cmm` and
  `tension_17_fil1_smoothed.cmm`, which are traces of `tension_17.mrc` (below). So bind by name
  (`*/tension_17_fil*...`), not by folder.
- **Where a marker goes.** Chimera places voxel i of an axis at i times the voxel size it shows the map with,
  so a whole number is a voxel's centre:

  ```
  column  = floor(x / marker_units_per_voxel + 0.5)
  row     = floor(y / marker_units_per_voxel + 0.5)     y_origin last_row:     ny - 1 - that
  section = floor(z / marker_units_per_voxel + 0.5)     z_origin last_section: nz - 1 - that
  ```

- **Lines** (`lines: true`). The voxels that the straight line between two joined markers passes through hold
  the id too (the line is cut at every voxel face it crosses, so the trace is connected face to face). Joined are
  the markers a file's `<link id1 id2/>` elements name; a file without links is a trace in file order, each
  marker joined to the next of its marker set. Marker ids need not be consecutive (picked files skip deleted
  markers: 1 .. 12, 14 ..).
- **Radius** (`radius: r`). Every voxel within r voxels of a marked voxel holds the id of the nearest one, the
  lower id of two equally near.
- Only `x`, `y`, `z` and `id` of a marker are read. Its colour and its `radius` (the size Chimera draws it with:
  1 in the picked files, 5 in the smoothed) are not.

## Params, and how each is chosen

All are for the label; a raw takes none and refuses them. None needs `harness describe`. The first three are
required for a label (the snippet's error says so and lists the choices; they are not `required` in
`snippet.yaml` because the raw has no use for them): a marker file states none of them, and a wrong choice still
gives a label of the right shape.

- `marker_units_per_voxel`: the length of a voxel edge in the markers' unit. `1` when the markers are in
  voxels, which is what Chimera writes when the MRC header has no voxel size (cell 0, as here); the voxel size
  in Å when they are in Å. Decide it by the markers' span against the volume (the error of a marker outside the
  volume gives both) and by the raw under the marks (below): both readings can lie inside the volume.
- `y_origin`: `first_row` or `last_row`; `z_origin`: `first_section` or `last_section`. Where y and z count
  from against the stored rows and sections. Decide it by the raw under the marks both ways: the right one is on
  the filament, the other is not.
- `lines` (default false), `radius` (voxels, default 0): above. The files give a centre line and no width, so a
  radius is the binding's choice of mark, not a measured extent. In the tested tomograms the filament's profile
  along x, y or z is about 10 voxels wide at half height, an upper bound on its width across the trace (F-actin
  is about 7 nm, 7 voxels).
- `traces`: only when the urls hold more than one version of the filaments (`*/tension_04_fil*.cmm` matches the
  picked and the smoothed file): the version drawn, `picked` (no suffix) or the suffix (`smoothed`). Without it
  such urls are refused and the error lists the versions with their files. A glob cannot select the picked
  files alone (`fnmatch` has no "digits only"), so `traces: picked` is how they are bound.

## Refused, at open

- Urls without exactly one MRC volume; a raw with label params; an MRC whose mode or axis order is not read, or
  that is shorter than its header says.
- A label without `marker_units_per_voxel`, `y_origin` or `z_origin`, or with a value that is not a choice.
- A marker file not named `<tomogram>_fil<N>[_<version>].cmm` for the bound volume; a filament number given
  twice; N = 0; two versions without `traces`, or a `traces` the urls do not have.
- **A marker outside the volume**: the error gives the file, how many markers, the first of them, the markers'
  span and the span the volume takes. The trace is of another tomogram, or the unit is wrong.
- A marker file that is not UTF-8 text, has no marker, a marker without `id`, `x`, `y`, `z` as finite numbers, a
  marker id twice in one set, a `<link>` to a marker that does not stand before it, an element that is not
  `<marker_set>`, `<marker>` or `<link>`, or text between elements. Each error names the file and the line.

## Known limits

- **Half a voxel is not measured.** The mapping centres voxels on whole numbers, Chimera's convention. The
  filament's profile is about 10 voxels wide and its peak lies within one voxel of the marks on every axis; that
  does not tell `floor(v + 0.5)` from `floor(v)`.
- The marker files are parsed as the tags Chimera writes (`<marker_set>`, `<marker/>`, `<link/>`, also
  ChimeraX's `<marker_sets>` wrapper, comments and an `<?xml?>` line), not as general XML: no entities, no
  CDATA. Several marker sets in one file are one filament, and sets are not joined to each other.
- File names carry the pairing and the id. Marker files named otherwise need another snippet.
- A deflated tomogram is inflated whole into the cache at open, for the raw and (when the raw has not staged
  it) for the label, which needs only its 1024-byte header: `io` cannot read the start of a deflated member.
- One convention for all files of a label, and no MRC origin: the tested headers have origin 0 and nstart 0.
- The marks are kept in memory and a read looks at each marked voxel near its region; a whole-volume read with a
  radius holds an int64 per voxel. Fine for planes and for the tens of thousands of marks a tomogram has.
- `mode0: uint8` of `mrc-http-3` is not taken over.

## Tested on

`examples/zenodo-12702199-actin-myosin-cryoet-traces.yaml`: `tension_04.mrc` as raw and its smoothed trace as
label, `marker_units_per_voxel: 1`, `y_origin: first_row`, `z_origin: first_section`, `lines: true`.

Three tomograms were staged through `io` (`tension_04`, `compression_08`, `tension_17`: 18.5 + 36.0 MB) and all
128 marker files (the zip whole, 1.46 MB). Headers: mode 2, cell 0, origin 0, nstart 0, `Created by mrcfile.py`.

- **Unit and frame.** Mean of the raw on the markers' voxels minus its mean on a ring 10 to 16 voxels around
  them, in standard deviations of the volume (the filaments are bright; the denoised background is 0):

  | read as | tension_04, 1,065 smoothed markers | its 74 picked | compression_08, 11,632 markers of 21 filaments |
  |---|---|---|---|
  | voxels, `first_row`, `first_section` | **+15.2** | **+19.2** | **+17.4** |
  | `last_row` (y mirrored) | +0.13 | +0.39 | +0.22 |
  | `last_section` (z mirrored) | +0.22 | +0.43 | +0.25 |
  | both | -0.10 | -0.01 | -0.02 |
  | x mirrored | +0.08 | +0.17 | +0.10 |
  | x and y swapped | +0.02 | +0.11 | +0.20 |
  | Å (9.6 a voxel) | 0.00 | 0.00 | 0.00 |
  | random voxels, 20 draws | -0.05 to +0.03 | -0.25 to +0.14 | -0.02 to +0.02 |

  Shifting the marks of tension_04 along one axis, the raw under them falls to half 4 to 6 voxels either
  side and peaks within one voxel of no shift on x, y and z.
- **All 128 files**: one marker set each, 43,740 markers with the same eight attributes, no `<link>`. Over all
  files x runs 1.1 to 945.2, y 0.07 to 968.1, z 2.0 to 287.7: voxels of volumes about 960 x 1000 x 375, not Å.
  Consecutive markers are 0.77 to 1.37 voxels apart in the smoothed files (median 0.94) and 3 to 52 in the
  picked, so file order is the order along the filament. By name 18 tomograms have traces (64 filaments):
  compression 02, 03, 06, 08, 09, 10 and tension 02, 04, 05, 06, 07, 08, 09, 10, 14, 15, 16, 17; the other 9 have
  none. Only the three staged tomograms were read against their traces.
- **The misfiled pair.** `tension_16/tension_17_fil1_smoothed.cmm` on `tension_17.mrc`: +12.5 (random -0.08 to
  +0.15). The two `tension_16_fil*` files on `tension_17.mrc`: +0.06.
- **Through the snippet**, each label read whole and compared with the raw read whole (raw on the marked voxels,
  in standard deviations above the volume's mean):

  | | tension_04 | compression_08 (ids 1 to 21) | tension_17 |
  |---|---|---|---|
  | smoothed markers | 973 voxels, +17.2 | 10,687, +18.7 | 342, +14.1 |
  | smoothed, `lines` | 1,490 on 104 sections, +17.0 | 14,704 on 198, +18.6 | 465 on 36, +14.2 |
  | picked markers | 74, +21.4 | 1,069, +22.1 | 37, +20.6 |
  | picked, `lines` | 1,531, +19.6 | 15,556, +21.2 | 504, +19.7 |
  | smoothed, `lines`, `radius: 4` | 57,163, +11.8 | 605,741, +12.2 | 19,668, +9.7 |

  Both versions lie on the filament. The straight lines through the picks sit on brighter voxels than the
  smoothed spline; which version to bind is the binding's choice (`traces`, or the glob).
- **Harness.** `smoke` ok from an empty cache: raw and label 375 x 926 x 959, 18,929,941 bytes fetched (the
  deflated tomogram, the two zip directories, one marker file), the one warning the label dtype, which the record
  gives as `unknown`. `crop --n 4`: 4 crops, 3 of them holding 4 to 9 marked pixels of id 1 (a one-voxel line
  crosses a section in a few pixels), on the filament in `preview`'s overlay. `verify` reports only `crop.json
  has no licence`: the issue's Record block has no licence field.
- **Synthetic files** over the harness's local range server (68 tests, not part of this directory since a snippet
  PR adds nothing outside it): the raw as a plain URL, a stored member, a deflated member and from a server
  without Range, in every mode and byte order; the label whole and by region (ints, slices, steps, reversed,
  empty) against an independent painting, for markers and lines, radius 0, 1 and 3 and the four frames; Å units;
  both url orders; links, several marker sets, a BOM, CRLF, comments; versions and `traces`; ids from file names,
  a shared voxel, an id above 65,535; and every error named above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
