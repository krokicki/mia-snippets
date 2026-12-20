# png-tar-frames-glob-i1220

Reads a **time series kept as one PNG per frame in a plain, uncompressed tar** (`.tar`) as one array with a `t`
axis: the members a glob over their names takes are the frames, in the order of the frame number in each name.
Grey frames give `tyx`, frames with samples (RGB, alpha) `tcyx`.

Written for `zenodo-24080700-hesc-amniotic-organoid-bf-fate`: 266 brightfield time-lapse sequences of 193 frames
each, `sequences/<fate>/<sequence_id>/<sequence_id>_tNNN.png` in `amniotic_sequences_full.tar`.
`image-tar-glob-krokicki-135` reads the same members but stacks them along z (`zyx`) in the text order of their
names, which a record with time may not be read as (SPEC §2); it stays the reader of a tar of independent images
and of JPEG members, so this snippet supersedes nothing.

## Binding

- **URL.** Exactly one per array: the tar's plain URL. The members are named by a param, not by `<url>::<glob>`,
  because `io` reads `::` as a zip member.
- **`members`** (always needed): a glob over the full member names in the tar (`fnmatch` syntax, case-sensitive:
  `*`, `?`, `[...]`; `*` also crosses `/`) that takes the frames of **one** series, e.g.
  `sequences/cavity_formation/heldout_cavity_formation_01/*_t[0-9][0-9][0-9].png`. One array is one series; a
  record of many series is as many arrays, each with its own `members` (they share one walk of the tar, see
  below). A leading `./` is dropped from the member names and from the glob. Only regular files match; folders
  and links are passed over, and of a name the tar holds twice the later entry is read, as `tar -x` leaves it.
- **Choosing `members`.** Left out, or matching nothing, `open_array` raises an error that lists what the tar
  holds: its files grouped by folder and extension, each group written as the glob that selects it, with its
  number of files, e.g. `'seq/a/*.png' (193)`. A tar of more than 200 folders is listed by the folder above them
  instead: `'sequences/cavity_collapse/*/*.png' (114 folders, 22002 files, e.g.
  'sequences/cavity_collapse/cavity_collapse_01/*.png')`. A `members` that takes all of such a group
  (`sequences/cavity_collapse/*`) is refused because it holds several series, and that error lists its folders
  one by one. `harness smoke` on a binding shows these errors; nothing else has to read the tar.
- **`frame`** (optional): a regular expression searched in each chosen member's full name whose first group (its
  whole match when it has no group) is the frame number, digits only, e.g. `_t([0-9]+)\.png$`. Left out, the
  number is **the last run of digits of the file name before its extension** (`002` of `..._01_t002.png`). Set
  it where that run is something else, e.g. a channel after the frame (`f_t012_c1.png`): the default then gives
  every member of a channel the same number, and the error says so.
- **`allow_gaps`** (optional): `true` presents a series whose numbers are not consecutive. Left out, a gap is
  refused with the missing numbers. Only where the record says the series has those gaps.

No param needs `harness describe`: `members` is chosen from the snippet's own listing, `frame` from the names in
it, and `allow_gaps` from the gap error.

## The array

- **Axes.** `tyx` for grey frames, `tcyx` for frames with samples, `c` in the file's sample order (grey, alpha;
  R, G, B; R, G, B, A). The `t` axis is always there, also for a glob that takes one member: this reader presents
  a series.
- **Frame order.** Frame `i` of the array is the member with the `i`-th smallest frame number, the numbers
  compared **as numbers** (`t2` before `t10`, padded or not). The order comes from the names alone: neither the
  order of the members in the archive nor the text order of the names is used. `open_array` raises unless every
  chosen member has a number, no two members share one, and the numbers are consecutive (they may start at any
  number, so frame `i` is time point `first + i`). The time between frames is not in the files; the array says
  nothing about it.
- **Shape and dtype** come from the PNG header (IHDR) of **every** chosen member, read at open: all frames of an
  array must have one width, height, bit depth and colour type, and a series that mixes them is refused with the
  kinds and an example of each. 8 bit is `uint8`, 16 bit `uint16`. Different series of one tar may differ (they
  are different arrays).
- **Values** are the decoder's (`imagecodecs`), unchanged. A palette PNG and a grey PNG of 1, 2 or 4 bits are
  refused: the decoder would turn palette indices into colours and rescale low bit depths to 0..255.
- **Voxel size:** `None`. A PNG's `pHYs` is a print size, and time has no entry.
- **Access.** `plane`: one member is one frame, and a PNG has no part that can be decoded alone, so any region of
  a frame costs its whole member; `read` decodes it and cuts the region out. `t` arrives as an index, one frame
  a read (a slice of `t` is answered too, frame after frame). The last decoded frame is kept, so the `c` planes
  of one colour frame are decoded once. Opening decodes no pixels.

## How it reads

A tar has no index: each member is a 512-byte header followed by its bytes. The tar is opened with `io.open` and
its headers are walked from the first to the last, once, to learn each member's name, offset and size. Where the
members are long, the walk reads one 1 MiB block (`io`'s unit) at each header and steps over the member's bytes.
Where the next header lies less than 1 MiB on, the members are small and the tar is read through, in steps that
double up to 32 MiB (`io` asks for those in several requests at once). So a tar of many small frames costs all of
its bytes once, and a tar of long members costs about 1 MiB per member plus the frames that are read.

The table of members is kept for the job (per `io`): **every array of a job that names the same tar shares one
walk**, so 266 series of one tar open with one pass over it and one table lookup each. A frame is read from its
own byte range in the tar, served from `io`'s block cache where the walk has read it. The first bytes of each
member are taken from the walk where it has them, so the header check at open reads nothing more. The tar is
staged whole with `io.fetch` only where the server has no Range or Content-Length (`NeedsFetch`).

## Known limits

- Bytes and time: the walk goes through every header of the tar in every job (the block cache is per job), and
  where the members are small that is the whole tar, whichever series are bound. There is no param to stop the
  walk early, so a multi-GB tar of small files can pass the job's byte cap (`BudgetExceeded`).
- Only a plain tar: a `.tar.gz`, `.tar.bz2`, `.tar.xz`, `.tar.zst` or a zip raises, naming what the first bytes
  are. One tar per array: a series spread over several tars is not read. Sparse members are passed over.
- Only PNG. A member that is not one (by its first bytes) raises at open, naming it.
- One frame is one 2D image. There is no z: a series of volumes with a file per plane and time point is not read
  (the plane number and the frame number would both be in the name).
- A series whose frames differ in size cannot be one array.
- The frame number must be in the member's name. A series whose order is only in another file (a table of
  acquisition times) is not presented.
- Samples are exposed as stored: an RGBA series has 4 `c` planes, and grey stored as RGB has three equal ones.
  There is no param to pick or drop a sample.
- Each frame is read whole into memory, so this is for frames of ordinary size, not for whole-slide images.
- No labels are made: a class that the folder name or a table gives a whole series is not a pixel array.

## Example

`examples/zenodo-24080700-hesc-amniotic-organoid-bf-fate.yaml`: V3Cell, brightfield time-lapse of hESC-derived
amniotic-sac organoids (single-organoid crops, one frame every 15 min). `amniotic_sequences_full.tar`
(780,605,440 bytes) holds 51,338 grey 8-bit PNGs of 3 to 64 kB in 266 folders of 193 each, under
`sequences/cavity_collapse/` (114), `sequences/cavity_formation/` (31) and `sequences/non_cavity/` (121). The
binding reads three of them, one of each fate class, as `tyx` `uint8`: (193, 150, 144), (193, 111, 130) and
(193, 126, 169). The record's annotations are one fate class per sequence, so no label is bound.

Checked on the data while the snippet was written, on a downloaded copy of the tar:

- every one of the 266 folders opens as `tyx` with 193 frames, and all 51,338 frames read through the snippet
  equal the member `<sequence_id>_t<i, 3 digits>.png` read with `tarfile` and decoded with `pypng`, another
  decoder;
- every folder has the frame numbers 0..192, once each, and one frame size; the sizes differ between folders
  (260 distinct, 56..308 rows by 74..303 columns), and all PNGs are 8-bit grey, not interlaced;
- no folder is stored in frame order in the archive (`heldout_cavity_formation_01` starts `t002`, `t003`,
  `t005`), so the order must come from the names;
- the number order is the order in time: on every fifth series (54) the mean absolute difference between frames
  grows with their distance in the array, a median of 8.0 grey levels one frame apart, 16.8 ten frames apart and
  28.3 fifty frames apart, in each of the 54 series;
- a binding of all 266 folders, run through `harness smoke` and `harness crop --n 16` against a local server
  that holds the downloaded tar, passes in under half a minute each (780,605,440 bytes fetched, the tar once,
  with one walk of it for the 266 arrays); `harness crop --n 4` and `harness describe --binding` on the example
  binding pass there too.

Smoke on the example binding fetches 780,605,440 bytes, the tar once: its members are small, so walking its
headers reads all of it. Zenodo answered most of the range requests of these runs with 429, which `io` waits
out, so a smoke on this tar took 11 to 15 minutes. The example binding's `snippets_commit` is the commit
before this snippet's own (a binding can't name the commit that adds it); a binding written by the worker names
a commit that contains the snippet.
