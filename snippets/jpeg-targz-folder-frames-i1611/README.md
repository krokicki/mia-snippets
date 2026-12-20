# jpeg-targz-folder-frames-i1611

Reads a **time series kept as one JPEG per frame in a gzip-compressed tar** (`.tar.gz`), one folder per series,
as one array with a `t` axis: the members of one folder that a glob over their names takes are the frames, in the
order of the frame number in each name. Grey frames give `tyx`, colour frames `tcyx`.

Written for `zenodo-6390798-human-embryo-time-lapse-phases`: 704 EmbryoScope videos of a few hundred 500x500 grey
frames each, `embryo_dataset/<video>/D<date>_S<slide>_I<id>_WELL<n>_RUN<frame>.jpeg` in `embryo_dataset.tar.gz`
(12.1 GB). `image-targz-glob` and `jpeg-targz-size-glob-i1168` read such members but stack them along z in name
order, which a record with time may not be read as (SPEC §2); they stay the readers of a tar.gz of independent
images, so this snippet supersedes nothing. `png-tar-frames-glob-i1220` reads a series from a plain tar of PNGs.

## Binding

- **URL.** Exactly one per array: the archive's plain URL. The members are named by a param, not by
  `<url>::<glob>`, because `io` reads `::` as a zip member.
- **`members`** (always needed): a glob over the full member names in the tar that takes the frames of **one**
  series and **names the series' folder before its first wildcard**, e.g. `embryo_dataset/RI382-2/*.jpeg`.
  Case-sensitive. Unlike the other tar readers here, `*`, `?` and `[...]` match **inside one folder only** (no
  `/`): `embryo_dataset/RI382-2/*.jpeg` takes the folder's own files and not those of
  `embryo_dataset/RI382-2/F0/`, a second copy of the frames that some videos of this record carry. `**` matches
  any run of characters, `/` included. A leading `./` is dropped from the member names and from the glob. Only
  regular files match; folders and links are passed over, and of a name the tar holds twice the later entry is
  read, as `tar -x` leaves it. One array is one series; a record of many series is as many arrays, each with its
  own `members` (they share one scan of the archive, see below).
- **Choosing `members`.** Left out, `open_array` raises an error that lists what the scanned start of the archive
  holds: its files grouped by folder and extension, in the archive's order, each group written as the glob that
  takes it, with its number of files, e.g. `'embryo_dataset/RI382-2/*.jpeg' (561),
  'embryo_dataset/RI382-2/F0/*.jpeg' (561), 'embryo_dataset/BC254-1/*.jpeg' (561)` (the first 40 folders). A glob
  whose folder the scan does not find gets the same list, and one that takes nothing in its folder gets the list
  of that folder. `harness smoke` on a binding shows these errors; nothing else has to read the archive.
- **`frame`** (optional): a regular expression searched in each chosen member's full name whose first group (its
  whole match when it has no group) is the frame number, digits only, e.g. `_RUN([0-9]+)\.jpeg$`. Left out, the
  number is **the last run of digits of the file name before its extension** (`34` of `..._WELL2_RUN34.jpeg`).
  Set it where that run is something else, e.g. a channel after the frame (`f_t012_c1.jpeg`): the default then
  gives every member of a channel the same number, and the error says so.
- **`allow_gaps`** (optional): `true` presents a series whose numbers are not consecutive. Left out, a gap is
  refused with the missing numbers. See *Gaps* below.
- **`scan_bytes`** (optional): the most compressed bytes of the archive's start the scan may inflate for this
  array, rounded up to 1 MiB; 268,435,456 (256 MiB) when left out. See *What a job fetches*.

No param needs `harness describe`: `members` is chosen from the snippet's own listing, `frame` from the names in
it, `allow_gaps` from the gap error and `scan_bytes` from the error that names the number a series needs.

## The array

- **Axes.** `tyx` for grey frames (one component), `tcyx` for colour frames (three components), `c` = R, G, B as
  the decoder gives them. The `t` axis is always there, also for a glob that takes one member: this reader
  presents a series.
- **Frame order.** Frame `i` of the array is the member with the `i`-th smallest frame number, the numbers
  compared **as numbers** (`RUN2` before `RUN10`). The order comes from the names alone: neither the order of
  the members in the archive (which stores a folder in no order: `RUN34`, `RUN106`, `RUN283`, ...) nor the text
  order of the names is used. `open_array` raises unless every chosen member has a number and no two members
  share one (a glob that takes two series, or a folder and a copy of it, is refused with what it takes).
- **Gaps.** The numbers may start at any number. Where they are consecutive, frame `i` is number `first + i`.
  Where a number between the first and the last has no member, `open_array` raises and lists the missing numbers;
  the scan has then read the series' whole folder, so the archive holds no image for them. `allow_gaps: true`
  presents **the frames there are, in the order of their numbers**: nothing is filled in, frame `i` is then the
  `i`-th number present, and the time step across a gap is longer. The array carries `frame_numbers`, the number
  in each frame's name, frame by frame (plain data; the harness does not read it). A label made from annotations
  that are indexed by these numbers (this record's `<video>_phases.csv`) has to take the same members by the same
  rule to pair with this array; no such reader exists yet.
- **Shape and dtype** come from the JPEG frame header (SOF) of **every** chosen member, read by the scan: all
  frames of an array must have one height, width and number of components, and a series that mixes them is
  refused with the kinds and an example of each. The dtype is `uint8`. Different series of one archive may differ
  (they are different arrays). No pixel is decoded at open.
- **Values** are the decoder's (`imagecodecs.jpeg_decode`), unchanged; a three-component JPEG is decoded to RGB.
  Read are 8-bit baseline, extended sequential and progressive JPEGs of one or three components; 12-bit,
  lossless, arithmetic-coded and four-component JPEGs are refused at open.
- **Voxel size:** `None`. A JPEG's density (JFIF, EXIF) is a print size, and time has no entry.
- **Access.** `plane`: one member is one frame, and a JPEG is decoded whole, so any region of a frame costs its
  whole member; `read` decodes it and cuts the region out. `t` arrives as an index, one frame a read. Each
  decoded frame is checked against the shape its header stated.

## What a job fetches

A tar.gz has no index and cannot be read by range: a member is reached only by inflating everything before it.
This archive is 12.1 GB, more than a job may fetch, so the reader never reads it whole to learn what it holds:

- **The scan** inflates the archive from its first byte through `io.open` (range requests, cached in 1 MiB
  blocks, counted against the job's cap), reading each member's tar header and the JPEG frame header of every
  file, and keeping no pixels. It asks `io` for 1 MiB first and doubles up to 32 MiB (four requests side by
  side), so it fetches up to 32 MiB ahead of what it has inflated.
- **Where it stops.** The glob names the series' folder: its text before the first wildcard, up to the last `/`
  (`embryo_dataset/RI382-2/`). A tar written from a folder tree (`tar -c <folder>`) holds each folder's tree as
  one run of members, subfolders included. So the series is known whole when the scan meets the first member
  outside the folder after the members inside it, or the archive's end, and the scan stops there. A series is
  never presented in part: when its folder's run has not ended within `scan_bytes`, `open_array` raises.
- **One scan for all the arrays of a job.** The arrays that name one archive share the scan, which goes on from
  where it stopped when a later array's folder lies further in; nothing is inflated twice. A job therefore
  fetches the archive's start **up to the end of the last series it binds**, once, whatever the number of
  arrays: the example's three videos are the archive's first 81 MiB and cost 95 MiB. A video deep in the archive
  costs every compressed byte before it, so bind videos near the start, in the archive's order (the listing's
  order), and count the last one's end against the job's byte cap.
- **`scan_bytes`** is the bound on that cost for one array, not the cost: the scan stops at the folder's end. A
  series that ends beyond the bound is refused with the number that reaches it (`give a params.scan_bytes of at
  least ...`) where an earlier array has taken the scan that far, and with the list of the folders found
  otherwise. The bound holds for the array alone as in a job with others: an array whose bound lies before its
  series is refused even where the shared scan has passed it. A value of the archive's size or more allows a scan
  of the whole archive.
- **`read`.** For each member the scan keeps a copy of the inflater's state at the 1 MiB step of the archive the
  member starts in (about 40 KB per MiB scanned). A frame is read by re-entering the stream there and inflating
  to the member's end: its own bytes and at most 1 MiB before them, from the block cache, about 6 ms a frame
  here. No frame costs network bytes after the scan.
- A server without `Range` or `Content-Length` (`NeedsFetch`) has the archive staged whole with `io.fetch`, which
  serves small files only.

## Known limits

- **A folder's members are taken to lie together.** That is how `tar` writes a folder tree, and the scan checks
  what it can: a folder whose members the scanned part holds in two runs is refused, and so is a job in which a
  later array's scan meets more members of a folder an earlier array was opened on. An archive that was appended
  to, with members of a folder beyond the part any array of the job scans, is not caught; `scan_bytes` of the
  archive's size scans it whole and then relies on nothing.
- A glob that names no folder before its first wildcard (`*/RI382-2/*.jpeg`) can only be answered at the
  archive's end and is refused unless the archive ends within `scan_bytes`.
- The frames must be JPEG files of one size and kind; PNG members and series whose frames differ are not read.
- The time between frames is not in the files, and the array says nothing about it.
- Frames kept as hard links or sparse files in the tar are passed over (they would show as gaps).
- Each job scans again: the block cache is the job's own.

## Tested on

`zenodo-6390798-human-embryo-time-lapse-phases` (`examples/`): the archive's first three videos, `RI382-2` (561
frames, RUN 1..562 without 285, `allow_gaps`), `BC254-1` (561) and `SK308-7` (558), each `tyx` (frames, 500, 500)
`uint8`. All 1,680 frames equal the members of those numbers extracted from the archive apart from the snippet;
`harness smoke` fetched 99,614,720 bytes.
