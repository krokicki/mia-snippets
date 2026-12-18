# mrc-targz-glob-i862

Reads the MRC members of a gzip-compressed tar archive (`.tar.gz`) that a glob over their names matches as
**one array**, and the class each member's file name states as the **label** of that array.

It is for an archive of many small volumes, one per file: the 37×37×37 subvolumes cut around the particles of
simulated tomograms, `validation/round_1/tomo_08/round01_t08_6x9q_000.mrc`, about 123,000 of them in two
archives. `mrc-targz-member-krokicki-161` reads one member per array and pays every compressed byte before it,
so one array per subvolume is not workable; this snippet finds all the members of an array in one forward pass.

- **URL.** Exactly one per array: the archive's plain URL. The members are named by a param, not by
  `<url>::<glob>`, because `io` reads `::` as a zip member.
- **Raw** (no `classes`): the matched volumes one after the other along z.
- **Label** (`classes`): the same grid, every voxel of a volume holding the id of the member's class.

## What is returned

- **Axes and shape.** `zyx`, `[members × sections, rows, columns]`: the volumes are laid end to end along z,
  so with 37 sections each, plane `z` is section `z % 37` of member `z // 37`. The harness has no axis for
  "which volume", and a z plane of the array is a z plane of one subvolume, which is what a plane crop needs.
  y is the row and x the column as stored. Every matched member must have the first's shape, dtype and voxel
  size; the headers of all of them are read at open, so one that differs raises there, with each kind and its
  members by folder.
- **Order along z.** The members' full names in natural order: runs of digits compare as numbers, so `_9`
  lies before `_10`, whatever order the archive stores them in. The raw and its label name the same members
  (and the same `stop`), so they are in the same order.
- **dtype.** Raw: the file's, in native byte order (modes 0, 1, 2, 6, 12: int8, int16, float32, uint16,
  float16; an IMOD-stamped mode 0 file without IMOD's signed-bytes flag is uint8). Label: `uint8` for up to
  255 classes, else `uint16`.
- **Label values.** Class `classes[k]` is id `k + 1`. No voxel is 0: the label says what class a subvolume
  is, not where the particle is in it.
- **Voxel size.** The header's cell lengths over `mx, my, mz` (over `nx, ny, nz` where unset), Å to nm; `None`
  when a cell length is 0, as in the example's files. It is the size inside a volume; z across two volumes is
  no distance.
- **Access** is `plane`.

## Params

- **`members`** (optional): a glob over the full member names in the tar (`fnmatch` syntax, case-sensitive:
  `*`, `?`, `[...]`; `*` also crosses `/`), e.g. `validation/round_1/tomo_08/*.mrc`. A leading `./` of a stored
  name is dropped. A name without glob characters is one member, and the scan stops at it. Only regular files
  match; `._<name>` files (macOS AppleDouble records) match only by their exact name. Default: every member
  named `.mrc`, `.rec` or `.map`.
- **`stop`** (optional, only value `folder`): end the scan at the first file outside the folder that `members`
  names before its first wildcard (`validation/round_1/tomo_08/`), once a file inside it was met. A tar written
  from a directory tree holds a folder's files, its subfolders included, in one run, so this reads one folder
  for the compressed bytes up to its end instead of the whole archive. It is an assumption about the archive:
  files of that folder stored further in (an archive that was appended to) are not seen. Without it the archive
  is inflated to its end. Give the reason in the binding.
- **`classes`** (label only; needed for one): the class names the members' file names state, as strings, in the
  order of their ids. Every class the matched members hold must be named; a name no member has may be listed
  too, so several archives or folders can share one class list and one numbering.
- **`class_regex`** (label only, optional): a Python regular expression searched in each member's file name,
  the folder left off; the class is what its group named `class`, or else its first group, matches. Default
  `_([^_]+)_[0-9]+\.[^.]+$`, i.e. `<anything>_<class>_<number>.<suffix>`: `round01_t08_6x9q_000.mrc` is class
  `6x9q`.

## Choosing the params

Everything is chosen from this snippet's own errors; no other tool has to read a tar.gz or an MRC header.

- **`members`.** A glob that matches nothing raises with what the archive holds, by folder, each with its first
  and last name and its number of files:

  `no member of <url> matches params.members 'nothing/*.mrc'; the archive holds 25 files, 23 of them named
  .mrc, .rec, .map: 'set/round_1/tomo_08/' {'round01_t08_1ss8_000.mrc' ... 'round01_t08_vesicle_011.mrc'} (18);
  'set/round_2/tomo_08/' {'._round02_t08_7b7u_000.mrc' ... 'round02_t08_7b7u_003.mrc'} (5); the others: 'set/'
  {'notes.txt'} (1); 'set/round_1/tomo_08/coords/' {'6x9q.coords'} (1)`

  (from a synthetic archive: on the example's archives this error costs gigabytes). It reads the archive to its
  end, and lists the first 12 folders. When the job's byte cap ends the scan first, the `BudgetExceeded` carries
  the same list for the part that was read (`the first N bytes of the archive, as far as it was read, hold ...`).
- A glob that matches a file that is no MRC, or an MRC that is not read (complex modes, an axis order other
  than 1, 2, 3, a file shorter than its header says), raises at that member, naming it and the reason.
- **`classes`.** Bind the label with `classes: []` (or leave `classes` out and give a `class_regex`): the error
  lists every class the matched members hold, with its number of members:

  `params.classes is needed for a label ... By the default class_regex '_([^_]+)_[0-9]+\\.[^.]+$' the file names
  of the 1513 members params.members 'validation/round_1/tomo_08/*.mrc' matches in <url> state 12 classes, each
  with its number of members: '0XXX' (x100), '1XXX' (x8), '1ss8' (x137), '4wrm' (x133), '6ahu' (x135), '6gy6'
  (x146), '6tps' (x145), '6vz8' (x144), '6x9q' (x150), '6zqj' (x141), '7b7u' (x137), '7s7k' (x137)`

  A list that leaves out a class the members hold is refused with the names it leaves out and the same list.
  Quote the names: YAML reads an unquoted `1234` as a number, which is refused.
- **`class_regex`.** Needed only when the default takes the wrong part of the name, which the list above shows.
  A member whose name it does not fit raises with those names by folder.

## How the bytes are read

A tar.gz has no index: its members are found, and a member is reached, only by inflating it from its first
byte. The compressed bytes come through `io.open` (range requests, cached on disk in `io`'s 1 MiB blocks and
counted against the job's cap); the archive is fetched whole only where the server answers no range requests
(`NeedsFetch`, at `io.open` or at the first read), where `io.fetch` stages it.

- **At open** the gzip stream is inflated once, forward, to the last member wanted (`stop`, or a plain member
  name) or to the archive's end. A tar cannot be listed otherwise, so the shape costs this pass. Nothing
  inflated is kept: the pass reads each file's tar header and the 1024-byte MRC header behind it, drops the
  rest 4 MiB at a time, and saves the inflate state (zlib's `copy()`, about 50 kB) every 8 MiB of inflated
  bytes. The first request is one block and the requests grow to 32 MiB (four of `io`'s range requests at
  once), so an array at the archive's start is cheap and a long scan is not one request per block.
- **A read** re-enters the stream at the saved state before its member: at most 8 MiB are inflated, from blocks
  already on disk. A member of up to 16 MiB of voxels is decoded whole and the last 64 MiB of them are kept,
  so the planes of one subvolume inflate once; a longer member is read a section at a time.
- **The arrays of one job share the archive**: the first `open_array` inflates it, the next ones (the label
  after the raw) inflate nothing again.

## Known limits

- **Bytes and time.** An array costs the archive's compressed bytes up to its last member, on every job, and
  the server's rate decides the time (zenodo.org served 1.3 to 1.7 MB/s to these jobs, whatever the number of
  requests at once). The example's float32 volumes deflate to about 0.9 of their size. A glob without `stop`
  inflates the whole archive: 3.4 GB for the example's `validation.tar.gz`, which fits a 5 GB cap and would
  take about 40 minutes at that rate (not run), and 20.2 GB for `training.tar.gz`, which is over the cap
  (`BudgetExceeded`). With `stop: folder` a folder
  costs the archive up to that folder's end, so folders deep in an archive cost nearly as much as all of it.
- **Disk and memory.** `io` keeps the compressed blocks in the job's staging directory, so a job needs disk for
  the part of the archive it read. One inflate state (some 50 kB) is held per 8 MiB of inflated bytes, and one
  small record per file of the archive.
- **z runs across volumes.** A box deeper than one plane can span the border between two subvolumes, which are
  not neighbours in any sample. A consumer that wants whole subvolumes takes z in steps of the section count.
- **The label is a class per subvolume**, painted over all of it, as `hdf5-patch-class-vector-i740` paints a
  patch's class over its patch: `harness describe --binding` measures `fraction_nonzero` 1.0 and one id on
  every plane, and the `labelled` filter of a stage passes every plane.
- **The class is read from the file name** and nothing checks it against the voxels. `classes` checks names,
  not meanings.
- One archive per array, `.tar.gz` only (no plain `.tar`, `.tar.bz2`, `.tar.xz`); the members of one array must
  have one shape, dtype and voxel size. Zero bytes behind a gzip stream are skipped, as `gzip` does; several
  gzip streams one after another are read as their concatenation.
- MRC: the header is parsed by the snippet; a file without the `MAP ` stamp is taken as MRC only when it is
  exactly as long as its header says. Extended headers are skipped, not parsed. Complex, RGB and 4-bit modes
  (3, 4, 16, 101) and axis orders other than `mapc, mapr, maps = 1, 2, 3` are refused. Links and sparse files
  are passed over.
- A name stored twice in the archive raises; which of the two is the volume is not said.
- The gzip CRC is checked only by a pass that reaches the stream's end. Reads are not thread-safe.

## Example

`examples/zenodo-6637456-tomotwin-simulated-cryoet.yaml`: the training and validation data of the TomoTwin
particle picking model (Zenodo 6637456). Two archives, `validation.tar.gz` (3.4 GB) and `training.tar.gz`
(20.2 GB), hold `<split>/round_<r>/tomo_<tt>/round<rr>_t<tt>_<class>_<NNN>.mrc`, each 203,636 bytes: a 1024-byte
MRC header (mode 2, `nx = ny = nz = 37`, `MAP ` stamp, little-endian, no extended header, cell 0 0 0, axis order
1 2 3) and 37³ float32. Each tomogram folder also holds `coords/<class>.coords`, text tables of positions in a
tomogram that is not in this record; they are not bound.

The binding reads the first tomogram folder of each archive, which is where each archive starts:

| array | members | shape |
|---|---|---|
| raw 0 | `validation/round_1/tomo_08/*.mrc`, 1513 members | `zyx [55981, 37, 37]` float32 |
| raw 1 | `training/round_1/tomo_01/*.mrc`, 1517 members | `zyx [56129, 37, 37]` float32 |
| label 0, 1 | the same members, `classes` of 12 names | the same shapes, uint8 |

The archives store a folder's members class by class in the order of its `coords` files (`6x9q`, `6gy6`, `1ss8`,
...), not by name; the array is in name order. The 12 classes of round 1 are ten PDB ids and the names `0XXX`
and `1XXX`. What those two stand for is not stated in the archive: the record speaks of vesicles, fiducials and
noise beside the proteins; `coords/1XXX.coords` is 260 bytes, about 8 rows, where there are 8 `1XXX` subvolumes; there is no
`0XXX.coords`; and `coords/vesicle.coords` has no subvolumes of its name. The other rounds hold other proteins
(the record counts 120), so a binding of more folders lists more classes.

Tested on the real archives, with `MIA_HARNESS_JOB_BYTES=5000000000 MIA_HARNESS_ALLOWED_HOSTS=zenodo.org`:

- `harness smoke`: `ok`, raw and labels `[55981, 37, 37]` and `[56129, 37, 37]`, 601,882,624 bytes fetched
  (300,941,312 of each archive, once for the raw and its label), 7.5 minutes, two warnings: `label 0: dtype
  uint8 is not the record's ['float64']` and the same for label 1. The record's label array is the coords
  tables, which are not bound.
- Every one of the 1513 + 1517 members read through the snippet, in scattered order (25 ms each), equals voxel
  for voxel what Python's `tarfile` and `mrcfile` read from the same compressed bytes, and the label over each
  member is the id of the class in its name; so do 200 random regions of each raw with steps, across member
  borders. Values of the two folders span -891.5 .. 1181.0 (the record's range is from two members). Members
  per class: validation folder 0XXX 100, 1XXX 8, 1ss8 137, 4wrm 133, 6ahu 135, 6gy6 146, 6tps 145, 6vz8 144,
  6x9q 150, 6zqj 141, 7b7u 137, 7s7k 137; training folder 100, 8, 140, 143, 136, 147, 144, 142, 150, 140, 139,
  128.
- `harness describe --binding --planes 5`: `ok`; the raws' middle planes span -247 .. 235 and -258 .. 268
  (medians -24 and -12); every label plane has `fraction_nonzero` 1.0 and one id in one component.
- `harness crop --n 4 --seed 1`: 4 crops, no errors, each a whole 37x37 plane (a raw smaller than the crop size
  is cropped whole): raw 0 planes 2899, 32427, 38236 and raw 1 plane 33196, i.e. members 78, 876, 1033 and 897.
  Their label PNGs hold one value each, 1, 8, 9 and 8, which are the classes of those members by name order
  (`0XXX`, `6vz8`, `6x9q`, `6vz8`). `harness verify` found one fault per crop, `crop.json has no licence`: the
  Record block of the issue, all this test had of the record, carries no `license`.
- On synthetic archives (members in shuffled archive order, a second folder, an AppleDouble file, three gzip
  streams with zero padding, modes 0, 1, 2, 6, 12, a big-endian file with an extended header, a member read by
  sections): 1200 regions of raw and label (ints, numpy ints, slices, steps, backward slices) equal to the
  reference arrays, `stop: folder` equal to the same glob without it, and every refusal named above.

The subvolumes are noise-dominated at this size: a plane shows no particle to the eye, so the crops confirm
the reading (values, order, class of the member), not the meaning of a class.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
