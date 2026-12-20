# tiff-rgb-zip-name-class-canvas-i1207

The single-page 8-bit RGB TIFF members of one zip, of differing height and width, one file per z plane in the
centre of a canvas (`zcyx`, `uint8`, c = R, G, B), and the class that each file's **name** states as a label on
the same planes (`zyx`, `uint8`). It is for zips of very many small pictures that lie in one flat folder:
`open_array` reads the zip's directory and no member, and a plane costs its own member when it is read.

Written for `zenodo-4431509-vpr-plankton-dataset-shift` (issue #1207): `upload_zenodo.zip`, 10,136,203,330
bytes, 219,062 deflated TIFF members in the one folder `upload_zenodo/`, named `<set>_<class>_roi<k>.<id>.tif`
(sets `training`, `fs446`, `fs466`, `fs534`; 26 classes, some with an underscore, such as `zoea_larvae`). The
class readers of the catalog take the class from the folder above a file, which is the same for every file
here; `tiff-rgb-zip-sizes-glob-i412` reads these pictures and has no label.

## What it reads

- **urls**: one or more of `<zip url>::<member or glob>`, all of the same zip. A glob is `fnmatch` syntax over
  the full member names (`*` also crosses `/`), so it chooses a set: `...zip::upload_zenodo/training_*.tif`. The
  urls are expanded with `io.expand` in binding order, a glob's matches sorted by name as text; file k is
  plane k. z is a stack of independent pictures, not depth. A named member the zip does not hold, a file named
  twice, and a file not named `.tif` or `.tiff` (any case) raise at open; a glob that matches nothing raises in
  `io.expand`.
- **open** reads the zip's directory through `io` (the tail of the zip the first time, here 29 MB; the
  harness keeps it in the job's cache) and no member, whatever the number of files.
- **a picture**: a TIFF of a single page with three unsigned 8-bit samples per pixel, photometric RGB, chunky
  or planar, in any compression `tifffile` decodes. A member is fetched whole with `io.fetch` when its plane is
  first read (a deflated member cannot be read from its middle, and a file is one plane): one request of the
  member's packed length, checked by the harness against the directory's CRC-32. Anything else (not a TIFF,
  grey, palette, 16-bit, RGBA, several pages) raises at that read with the file's url and what it holds.
- **the raw** (no `pattern`, no `classes`): `zcyx`, `(files, 3, canvas height, canvas width)`, `uint8`. Plane k
  is picture k unchanged, at rows `(height - h) // 2` to `+ h` and columns `(width - w) // 2` to `+ w` of its
  plane, with 0 around it. All three samples are kept, also where a file stores grey as R = G = B.
- **the label** (`pattern` and `classes`): `zyx`, `(files, canvas height, canvas width)`, `uint8`. Plane k is
  the id of file k's class over the height x width that the file's header states, at the same place, and 0
  around it. The class is what `pattern` captures from the file's name, and its id is what `classes` gives it.
  A label read fetches the member too (its size is in it) and does not decode the pixels. A raw read checks
  that the decoded pixels have the header's height and width, so a label lies where its picture does.
- **the canvas**: every plane is `canvas` [height, width]. A picture higher or wider than it raises when its
  plane is read, with its url, its size and the canvas that holds it. Nothing is cut or scaled.
- `access` is `plane`. The plane built last is kept, so the three c planes of a picture cost one decode.
  `voxel_size_nm` is None: the files here carry no resolution tags.

The order and the place are those of `tiff-rgb-zip-sizes-glob-i412` with `canvas`, so a label of this snippet
also lies on the planes of a raw bound to that snippet with the same urls and canvas (compared on two members
of the deposit and on a test zip).

## Choosing the params

No param needs `harness describe`: each error lists what the zip offers.

- `canvas`: leave it out (or give `'sizes'`) and open raises with measured sizes. The zip's directory states
  each member's unpacked length, and an uncompressed TIFF is as long as its pixels and a header, so the longest
  files hold the most pixels: one file of each of the 8 longest lengths and of 8 lengths spaced through the
  rest is fetched and measured (at most 16 files), listed longest first with how many files are that long,
  with the largest height and width found. For the training set here: `1031 x 1379
  ('training_snow_roi3.4699097700.tif'; 1 of 4265460 bytes); 1031 x 1201 (...); ... The largest measured are
  1031 high and 1379 wide, so a canvas of [1031, 1379] holds every file measured` (3 min 20 s and 15 MB from
  Zenodo). This is a measurement of 16 files, not of all: two files of one length may differ in size, and a
  long narrow picture is not among the longest files. Sizes that stop at the same number several times (here
  1031 three times, 1379 three times) are the frame the pictures were cut from. The read checks every file and
  names one that is larger, with the canvas to give.
- `pattern`: a regular expression (Python `re`) that must match the **whole** file name (the part after the
  last `/`) of every file and capture its class, with its only group or, where it has several, with the group
  named `class`. `'[^_]+_(?P<class>.+)_roi[0-9]+[.][0-9]+[.]tif'` takes what stands between the first `_` and
  the last `_roi`, so `training_zoea_larvae_roi2.12345.tif` is `zoea_larvae`; one `_`-separated token would cut
  it to `zoea`. Give the pattern without `classes` and the error lists every captured class with its number of
  files. A file whose name the pattern does not match (or from which it captures nothing) raises at open with
  the names, the first 5 and how many more: here `training_eggs_roi2.7887807803).tif`, the one member with a
  stray bracket. Look at such a name, then widen the pattern to take it (`[)]?` before `[.]tif`) or leave the
  file out of the urls; a file is never given a class it does not state.
- `classes`: a mapping of the captured class names to ids from 1 to 255. 0 is "no class" to the harness and is
  the canvas around a picture. A captured class without an id raises at open, listing the classes that miss
  one and every captured class with its number of files. A name that no file of the array has is allowed, so
  one mapping serves the arrays of several sets and an id means the same class in each; two names may share an
  id. A class named by a number may be written quoted or not.
- A raw and its label take the same urls and the same canvas. The harness refuses a label whose shape differs
  from its raw's.

## Limits

- The size of a picture is not known before its plane is read, so a canvas smaller than some file fails at
  that file's plane, not at open. The canvas error measures 16 files; nothing at open measures all.
- A file that is not a single-page 8-bit RGB TIFF despite its name fails when its plane is read.
- The canvas adds pixels the files do not hold: a small picture fills little of its plane (here a 240 x 240
  picture fills 3% of a 1379 x 1379 plane), and the harness draws crops anywhere on it. The raw's 0 around a
  picture is not told apart from a picture's own 0 by the raw alone; the label says where the picture lies.
- The label is the class of the whole picture over its height x width, not the outline of anything in it.
- All urls are members of one zip. Each plane read is one request for its member, and every member read is
  kept whole in the job's cache (unpacked, 173 kB at the median here).
- The class comes from the file name only (the folder is not looked at), by one pattern for the whole array.
- An orientation tag is not applied (pixels are as stored; the files here say TOPLEFT or nothing).

## Tested on

`examples/zenodo-4431509-vpr-plankton-dataset-shift.yaml`: four raw arrays, one per set (124,114 / 55,302 /
7,798 / 31,848 planes; training on [1031, 1379], the three evaluation sets on [1379, 1379]), each with its class
label, 26 classes as ids 1 to 26.

- `harness smoke`: ok, 8 arrays opened and one patch read: 56 s and 29,016,391 bytes from a cold cache (the zip's
  directory and the first training member), 8.5 s and 37,125 bytes once the directory is cached.
- `harness crop --n 4`: 4 crops in 4 min 2 s, 203,493 bytes fetched, 19 draws rejected by the content test and
  2 for overlap; two crops were placed on an annotation. `harness verify` faults them only for `crop.json has
  no licence` (the record block of the issue states none). In each crop the label is nonzero on one box, the
  raw is nonzero on every pixel of that box and 0 on every pixel outside it.
- The issue's test, through the harness `io` on the deposit: an array of
  `training_noctiluca_roi3.3350375600.tif` (89 x 71) and then `training_eggs_roi2.7887807803).tif` (203 x 149).
  Both raw planes equal `tifffile`'s decode of the member in the centre of [1031, 1379] with 0 around it. With
  the plain pattern open raises on the second file by name; with `[)]?` the labels are id 15 and id 10 over
  89 x 71 and 203 x 149 at the same place. A mapping without `eggs` raises with `'eggs' (1), 'noctiluca' (1)`.
- Over all 219,062 members (`upload_zenodo/*.tif`) a label opens or raises in 0.6 s once the directory is
  cached: without `classes` the error lists the 26 classes with their files (`'snow' (143295)`, ...,
  `'eggs' (501)`), and the plain pattern names the one file it does not match.
- `fs446_blurry_roi1.3151149501.tif` (1379 x 1379) fills its plane and its label; on a canvas of [1031, 1379]
  it raises by name with [1379, 1379]. Its plane and that of `fs446_copepods_roi3.2919186500.tif` (240 x 240)
  equal the planes `tiff-rgb-zip-sizes-glob-i412` gives for the same urls and canvas.
- On a test zip over a local range server (stored and deflated members, chunky and planar, zlib-compressed
  TIFFs): every raw and label plane against the source arrays, sub-regions and z ranges, and each error above.
- From the zip's directory, for the binding's canvases: every one of the 94,948 evaluation members is 140
  bytes longer than 3 x n x n for a whole n from 240 to 1379 (square pictures; two measured), and every one of
  the 124,114 training members is 213 bytes longer than three times a pixel count that is a height x width
  within [1031, 1379] (the largest exactly 1031 x 1379). The headers of the other files were not read.
