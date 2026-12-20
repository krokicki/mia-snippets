# png-zip-series-frames-tzyx-i1431

Reads **many 2D time series of one frame size, one grey PNG per frame**, as **one array `tzyx`**: `t` is the time
point and `z` is the series (one specimen each). The files are the members of a zip that a glob names, member
urls, or plain urls.

Written for `zenodo-19373112-gastruloid-euploid-aneuploid-timelapse`: `gastruloids.zip` holds 9,252 flat members
`250224_green_array<1|2>_<sample>_<t>.png`, 128 × 128 grey 8 bit, 1,028 gastruloids imaged at 9 time points
(every 6 h for 48 h). It opens as `tzyx [9, 1028, 128, 128] uint8`.

`png-zip-grey-glob-krokicki-92` and the other PNG glob readers present the same members as `zyx
[9252, 128, 128]`, every file a z plane in the text order of the names, which a record with time may not be read
as (SPEC §2). They stay the readers of PNGs of a record without time, so this snippet supersedes nothing.

## Urls

A zip member glob, `<zip url>::250224_green_array*_*_*.png` (it takes globs: `io.expand` resolves them), member
urls or plain urls; several urls are taken together. (A glob over an HTTP directory index expands to plain urls
through `io.expand` too; that was not tried on a real index.) The glob chooses which
series the array holds: `…::250224_green_array1_*.png` is the 518 series of array 1 alone, and
`…::250224_green_array1_002_*.png` one gastruloid (`[9, 1, 128, 128]`: the `z` axis is always there).

A glob that matches nothing is answered with what the zip holds, its PNG names grouped by the pattern they share
(every number written `#`), with the number of series and frames and one series of each pattern:
`'#_green_array#_#_#.png': 1028 series of 9 frames, e.g. '250224_green_array1_002_#.png' (frame numbers 0..8)`.

## Where a file goes: the name alone

- **Frame.** The frame number is **the last run of digits of the file name before its extension**, compared as a
  number: `_2` comes before `_10`, padded or not. Here it is `<t>`, 0..8, one digit.
- **Series.** The rest of the name, folders included, is the series, written with `#` where the frame number
  stood: `250224_green_array1_002_#.png`. Here that is the array (1 or 2) and the sample number.
- **Order along z.** The series in the order of their names, the numbers in them compared as numbers (`s2`
  before `s10`). Here: the 518 gastruloids of array 1 at z 0..517 by sample number, then the 510 of array 2 at z
  518..1027. Sample numbers have gaps (array 1 has no 001 or 004), so z is a position in that order, not the
  sample number.
- **Order along t.** Frame `i` is the `i`-th frame number, the same one in every series. Neither the order of
  the members in the zip nor the text order of the names is used.

The opened array carries `series` (the series names in z order) and `numbers` (the frame numbers in t order).

The files are **not presented**, with an error that says why, when the names do not give every series the same
frames:

- a series lacks a frame number that another has: the error lists those series with the numbers each lacks
  (`2 of the 3 series lack frames others have: 'exp_s1_#.png' lacks 11, 'exp_s10_#.png' lacks 9..10`). A series
  is never presented with its later frames moved up; a glob that names only complete series reads those;
- no series has a number inside the run (0, 1, 3): `no series has frame 2`;
- two files are the same frame of one series (`_1.png` and `_01.png`);
- a file has no number in its name.

## Params

None. Which files are read is the urls' choice, and their places come from the names. Nothing about this reader
needs `harness describe`: a glob that does not fit is answered by `harness smoke`'s error, as above.

## The array

- **Axes** `tzyx`, always. `z` is the series, **not depth**: neighbouring z are different specimens, and nothing
  along z is a distance. One array for all series means one raw in a binding, and a stage cuts its splits along
  z (the axis with the most footprints), so every time point of a gastruloid falls into one split. A rule that
  gives crops a size along z, or scales z, would join different specimens: this array is for plane crops and
  crops with a size along t.
- **Shape and dtype** from the PNG header (IHDR) of the first file (frame 0 of series 0): 8 bit is `uint8`, 16
  bit `uint16`. Every other file is checked against it when it is read: a file of another size or bit depth is
  refused by name.
- **Values** are the stored grey samples, as `imagecodecs` decodes them. Nothing is scaled or cast.
- **Only grey PNGs** (colour type 0) of 8 or 16 bit. A palette, RGB or alpha PNG, a grey PNG of 1, 2 or 4 bits
  (the decoder rescales those to 0..255) and a grey PNG that names a transparent value (`tRNS`, decoded with an
  alpha sample) are refused with what the file is.
- **`voxel_size_nm`** `None`: a PNG's `pHYs` is a print resolution, z is not depth, and time has no entry. The
  time between frames is not in the files.
- **`access`** `plane`: one file is one (t, z) plane, and a PNG has no part that decodes alone, so any region of
  a plane costs its file. `read` takes `t` as an index and `z` as an index or a range (a box of planes is one
  file per plane), fetches each file with `io.fetch` (a small zip member is one request, stored or deflated,
  checked against the zip's CRC and kept in the dataset cache), decodes it and cuts the region out. The last
  decoded file is kept.
- **Opening reads no pixels**: the zip's directory (`io.expand`) and the first file, for its header.

## Measured on the example (zenodo.org, 2026-12-18)

- **The names.** All 9,252 members are `250224_green_array<1|2>_<3 digits>_<1 digit>.png`; they form 1,028
  series (518 of array 1, 510 of array 2) and every series has exactly the frame numbers 0..8.
- **`harness smoke`** on the example binding, empty cache: ok, raw `[9, 1028, 128, 128]`, no warnings,
  1,423,868 bytes (the zip's directory, 916 kB, in 1 MiB blocks, and one member).
- **Every frame.** With the zip fetched whole once (63,280,434 bytes; `io` then serves its members from that
  copy), all 9,252 planes read through the snippet equal the member `<series with the frame number>` read with
  `zipfile` and decoded without a PNG library (zlib and the five row filters by hand). 7,603 members are stored
  and 1,649 deflated, 3.5 to 9.7 kB each. Boxes, a range of z in one frame and strided boxes equal the same cut
  of the planes. Values over the record are 1..255; frame t 0, z 0 (`250224_green_array1_002_0.png`, the file
  the record sampled) has its range 2..161.
- **The number order is the order in time.** The mean absolute difference between two frames of a series grows
  with their distance along t: 11.2 grey levels one frame apart, 13.1 two, 16.0 four and 20.9 eight apart, over
  all series, and in 1,022 of the 1,028 series for 1 < 4 < 8. Of 200 random orders of the 9 frames, none has
  a shorter path through its frames than the numbered order in 1,027 of the 1,028 series.
- **`harness crop --n 4`**, empty cache: 4 crops made (whole 128 × 128 frames at t 8, 5, 2, 6 of four
  gastruloids), 9 draws rejected as overlapping (a plane holds one whole-frame crop, and `access: plane` draws
  four on a plane), no errors, 1,453,077 bytes. `harness verify` on them reports one thing, `crop.json has no
  licence`: the record block of the issue, which the test ran with, has no `license`.
- **`harness describe --binding`**: ok; the plane t 4, z 514 has min 2, p50 3, p99 132, max 174.
- **Time.** Zenodo answered most requests of these runs with 429, which `io` waits out: the smoke took 2 min,
  the crop job 2 min, almost all of it waiting.
- Away from the host, over the harness's local range server: series and frames numbered without padding come
  in number order whatever the zip's order (`s1`, `s2`, `s10`; frames 8..11); 16 bit, folders, member urls and
  plain urls open; a missing frame, a number no series has, two files of one frame, a file without a number,
  a file of another size, an RGB file and a file that is not a PNG are each refused with the error described
  above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.

## Limits

- One frame is one 2D grey image, and all series have one frame size. Series of different sizes cannot be one
  array: a glob per size, each its own raw.
- The frame number must be the last number of the file name. A name with something numbered after the frame
  (`f_t012_c1.png`) would be read with the channel as the frame; there is no param to name another number.
- Every series must have the same frame numbers. There is no param to leave a series out or to allow a gap; the
  glob is the only choice.
- The condition (array 1 euploid, array 2 aneuploid) is in the series name and in the z range, not in a label
  array: no label is made.
- A read of many planes is as many files: a whole frame of this record (one t, every z) is 1,028 requests.
