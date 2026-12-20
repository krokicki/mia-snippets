# png-zip-folder-lists-series-class-canvas-tzyx-i1591

Reads **the 2D time series of the folders that text lists name, one grey PNG per frame**, all members of one zip,
as **one array `tzyx`**: `t` is the frame and `z` is the series (one listed folder each). With `classes` it is
the label instead: the class of each folder's list on the same (t, z) planes.

Written for `zenodo-7888072-bacteria-species-phase-contrast-traps`: `replication_package.zip` holds 3,397 trap
folders `data/img/Cropped-png-<exp>/Pos###/trap-##_id-###-##/`, each one phase-contrast time-lapse of 16-bit grey
frames `phase-NN.png`, and 35 text lists `data/img/selections/selected_traps_<exp>/single_species_loc_{488,CY3,
cy5,txr,empty}` that name trap folders, one path per line; the list a trap is in is its class.

`png-zip-folder-lists-class-canvas-i1110` reads the same lists and frames as `zyx`, the frames of all traps one
after the other as z planes, which a record with time may not be read as (SPEC §2). It stays the reader of
listed folders of a record without time, so this snippet supersedes nothing. `png-zip-series-frames-tzyx-i1431`
presents series as `tzyx` but takes its series from a glob over the frames, needs one frame size and makes no
label.

## Urls

Each url is one list, `<zip url>::<member>`, or a glob over such members (it takes globs: `io.expand` resolves
them); several urls are taken together. A list is a text file with one folder path per line (blank lines and a
closing `/` are dropped), relative to one prefix of the zip (`root`). **The file name of a list is the class** of
every folder it names, so `…/selected_traps_A/single_species_loc_488` and `…/selected_traps_B/
single_species_loc_488` are one class. The lists of one array are members of one zip, the one that holds the
folders.

The urls choose the series: only folders that a list among the urls names are read, and a folder no list names
is left out.

## Where a file goes

- **Series.** A listed folder is one series. Its frames are the files directly in it whose name matches
  `frames` (here `phase-[0-9][0-9].png`, which leaves out the five `fluor-*.png` of each trap: end-point FISH
  images, not frames of the time-lapse).
- **Frame.** A frame's number is **the last run of digits of its file name before the extension**, compared as a
  number (`phase-07.png` is 7; `_2` comes before `_10`, padded or not). A matching name without a number, and two
  names of one folder with the same number (`f1.png`, `f01.png`), are refused.
- **Order along t.** Frame `i` of the array is the `i`-th frame number, **the same number in every series**.
  Neither the order of the members in the zip nor the text order of the names is used.
- **Order along z.** The series in the order of their listed paths, the numbers in them compared as numbers
  (`trap-16_id-43-16` before `trap-11_id-843-11`). z is a position in that order.

The opened array carries `series` (the listed folder paths in z order) and `numbers` (the frame numbers in t
order).

### Series of different lengths do not share an array

Every series of one array must hold the same frame numbers, a run without a gap. Folders that hold other frames
are **refused**, and the error gives the groups: the frame numbers, the number of folders and the lists that
name them (lists in one folder as `<folder>/*`). For this record, with all 35 lists as urls:

```
the listed folders do not hold the same frames, so they are not the series of one array: frame i of an array is
one frame number in every series, and a series is neither padded with planes it does not have nor presented with
later frames moved up. 30 frames (numbers 0..29): 1261 folders, named by 'selected_traps_EXP-20-BV6128 AST FISH
201117/*' (483), 'selected_traps_EXP-20-BV6134 AST FISH 201126/*' (778); 31 frames (numbers 0..30): 958 folders,
named by … Give each array urls that name the lists of one group, e.g. a glob over the lists of one folder, and
bind one array per group
```

So a record whose series differ in length is **bound as several arrays, each with the lists of series of one
length**, and nothing is added along t and no frame is moved. Here the length is the experiment's (all traps of
one `selected_traps_<exp>` folder have the same frames), so the binding has one raw and one label per
experiment, each with the glob `…/selections/selected_traps_<exp>/single_species_loc_*`.

Frame numbers that all series share but that leave a gap (0, 1, 3) are refused as well: t would hide the missing
frame.

## Params, and how each is chosen

Every param is answered by `harness smoke`'s error when it is missing or does not fit; nothing needs `harness
describe`. The checks come in this order, so a binding is completed one error at a time.

| param | chosen from |
|---|---|
| `frames` | needed. Left out or matching nothing, the error lists the file names directly in the listed folders: a numbered run as one pattern with its numbers (`phase-#.png (# = 0..34; 106843 files in listed folders)`), other names with the number of folders that hold them (`fluor-488.png (3397 folders)`). The record's raw `path_pattern` names the same files. |
| the urls (series of one length) | the error above lists the groups of frame numbers and their lists. |
| `absent` | the number of listed folders without a frame. The error says how many there are, by list, and names the first three; the binding states the number, and a reason, to leave them out. |
| `conflicting` | the number of listed folders with frames that lists of different names name. The error names them with their lists; they are left out of raw and label alike (or a list is left out of the urls). |
| `classes` | makes the array the label: list file name → id (1..255). A list among the urls without an id raises with every list's number of lines and series; a name that is no list among the urls is ignored, so the arrays of a binding can share one mapping. |
| `canvas` | needed: `[height, width]` of every plane. Left out, the error gives the sizes of the first frame of at most 24 series, evenly spaced along z (`canvas [1483, 54] holds the first frame of 24 of the 139 series (every 6th along z): heights 1420 to 1483, widths 54 to 54`) and says that the others are not measured. |
| `root` | only when the listed paths lie under several prefixes of the zip; the error names the prefixes. |

`absent` and `conflicting` are counts so that leaving folders out is a stated decision: open fails on another
number.

## The array

- **Axes** `tzyx`, always. `z` is the series, **not depth**: neighbouring z are different traps and nothing
  along z is a distance. A stage cuts its splits along z (the axis with the most footprints), so every frame of
  a trap falls into one split. A rule that gives crops a size along z, or scales z, would join different traps:
  the array is for plane crops and crops with a size along t.
- **Canvas.** The frames differ in size between series, and an array has one shape: every plane is `canvas`,
  the frame **unchanged at its top left** and 0 beyond. Nothing is resampled or cropped: a frame larger than the
  canvas raises with its size when its plane is read (the first frame at open). A canvas with a margin moves no
  pixel.
- **Raw** (no `classes`): the stored grey samples as `imagecodecs` decodes them, `uint8` or `uint16` by the
  header of the first frame (t 0, z 0). Every other frame is checked against that type when it is read. Only
  grey PNGs (colour type 0) of 8 or 16 bit: palette, RGB and alpha PNGs, and a grey PNG that names a transparent
  value (`tRNS`, decoded with an alpha sample), are refused with what the file is.
- **Label** (`classes`): `uint8`. Plane (t, z) holds the id of the list that names series z over the height ×
  width of that frame, read from its PNG header, and 0 beyond; a series has one class on all its frames. It is
  a class per series spread over the frame, not an outline of anything in it. Raw and label are built from the
  same lists, folders and frame numbers, so plane (t, z) of the label is plane (t, z) of the raw.
- **`voxel_size_nm`** `None`: a PNG's `pHYs` is a print resolution and is not read, z is not depth, and time has
  no entry. The time between frames is not in the files.
- **`access`** `plane`: one file is one (t, z) plane and a PNG has no part that decodes alone, so any region of a
  plane costs its file. `read` takes `t` as an index and `z` as an index or a range, fetches each file with
  `io.fetch` (one request for a member, deflated or stored, checked against the zip's CRC and kept in the
  dataset cache), decodes it and cuts the region out. The last plane built is kept. The label reads the first 26
  bytes of the same fetched member, so a label plane costs nothing beyond its raw plane.
- **Opening reads no pixels**: the zip's directory, the lists, and for the raw the first frame, for its header.

## Measured on the example (zenodo.org, 2026-12-19)

- **The zip's directory.** 3,397 trap folders under `data/img/Cropped-png-<exp>/` hold 106,843 `phase-NN.png`,
  all deflated, 96 to 138 kB each. In every folder the numbers are a run from 0 without a gap, and its length is
  the experiment's: 34 frames in EXP-20-BV6126 (601 traps), 32 in BV6127 (438), 30 in BV6128 (483), 31 in BV6129
  (555), 31 in BV6131 (403), 35 in BV6133 (139), 30 in BV6134 (778).
- **The lists.** 35 lists, five per experiment, name 4,618 different folders, each only folders of its own
  experiment. 3,397 have frames (every trap folder with frames is in a list); 1,221 have none, all named by
  `single_species_loc_empty` lists alone (230, 290, 309, 308, 31, 51 and 2 by experiment); one folder with
  frames, `Cropped-png-EXP-20-BV6127 AST FISH 201117/Pos121/trap-01_id-1635-01`, is named by
  `single_species_loc_488` and `single_species_loc_empty`. The seven arrays of the example hold 3,396 series and
  106,811 planes.
- **`harness smoke`** on the example binding, empty cache: ok, raws and labels `[34, 601, 1500, 54]`, `[32, 437,
  …]`, `[30, 483, …]`, `[31, 555, …]`, `[31, 403, …]`, `[35, 139, …]`, `[30, 778, …]`, no errors, 26,193,098
  bytes (the zip's directory in 1 MiB blocks, the 35 lists and the frames of seven planes), 6 min 15 s, almost
  all of it waiting for the host. Its seven warnings are `label N: dtype uint8 is not the record's ['unknown']`:
  the record's label is text lists.
- **Planes against the members.** 117 planes (the first and last frame of six traps of each experiment, evenly
  spaced, and all 35 frames of one trap) read through the snippet equal the member decoded without a PNG library
  (zlib and the five row filters by hand) at the top left of the plane, with 0 beyond; the label plane holds the
  id of the trap's list over the same height x width and 0 beyond; a box of a plane equals the same cut. The
  frame number in each member's name is `numbers[t]`, and the series of each array are exactly the listed
  folders with frames of its experiment less the conflicting one, in natural order. Frame t 32 of
  `…BV6126…/Pos111/trap-11_id-843-11` (z 23 of raw 0), the file the record sampled, is 1478 x 50 with the
  record's range 2298..65535.
- **Sizes.** Those 117 frames are 1410 to 1489 high and 50, 52 or 54 wide: one width per experiment (50 in
  BV6126; 52 in BV6129 and BV6131; 54 in the others), heights by trap, the first and last frame of each of the
  42 traps of one size. The answer to raw 5 without `canvas` is quoted in the table above (24 fetches, 3.0 MB,
  1 min 36 s).
- **`harness crop --n 4`** (seed 3): 4 crops made, 54 x 54 at four places of one plane (raw 6, t 18, z 277), each
  with its label (id 3 everywhere), nothing rejected, no errors, 257,467 bytes. `harness verify` reports one
  thing for each, `crop.json has no licence`: the record block of the issue, which the test ran with, has no
  `license`.
- **Time.** zenodo.org answered about five requests a minute during most of these runs, which `io` waits out.
- Away from the host, over the harness's local range server (members stored and deflated, in a zip order that is
  not the name order): raw and label of one list folder plane by plane, boxes, a z range and an empty one; two
  list folders of different lengths refused with their groups, and each opened alone; lists of one folder with
  series of different lengths named by list; every param's error (`frames` missing or matching nothing,
  `absent`, `conflicting`, `classes`, `canvas`, `root`); a canvas too small at open and at a read, for raw and
  label; unpadded numbers from 8 to 11 in number order; a gap, a doubled number, a name without a number, an
  8-bit frame in a 16-bit array, an RGB frame and a list that is not text, each refused as described above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.

## Limits

- Series of different frame numbers are several arrays, chosen by the urls. A list that itself names series of
  different lengths cannot be split by urls; there is no param that picks series by length.
- The frame number must be the last number of the file name; there is no param to name another number.
- `canvas` is not measured over all frames at open (a header per frame is a request per frame). A frame larger
  than the canvas raises when its plane is read.
- The label is one class per series; where the class is not a property of the whole time-lapse it does not fit.
- A folder that lists of two names name has no class and is left out (`conflicting`) or one of the lists is left
  out of the urls; the snippet does not choose between them.
- The files of one array lie in one zip, directly in the listed folders (no sub-folders).
- A read of many planes is as many files.
