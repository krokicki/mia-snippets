# mrc-priism-series-zip-member-i1277

Reads **a time series of z-stacks held in one MRC file of the Priism/IVE dialect** (a DeltaVision `.dv`) as **one
array with a `t` axis**, from a member of a zip or a plain URL. One URL per array: `<zip url>::<member>`, a file's
own URL (https, `s3://` public buckets), or a glob (`<zip url>::<glob>`, `<dir url>/::<glob>`) that matches
exactly one file.

It was written for `dataverseno-11lltw-h9c2-stable-mito-brightfield` (DataverseNO 11LLTW: OMX time-lapses of
mitochondria in H9c2 cells), for two reasons:

1. **The record is 3D+t and the series is one array.** The sample's 1200 sections are 4 wavelengths x 5 z
   positions x 60 time points, presented as `tczyx` (60, 4, 5, 1024, 1024). The readers of the dialect before
   this one (`mrc-priism-timepoint-zip-member-i818`, `mrc-priism-timepoints-zip-member-i812`) return one time
   point per array and no `t` axis; this snippet supersedes both and reads every file they read, as a series.
2. **The member cannot be fetched whole from this host.** It is deflated (1.1 GB packed), and the gateway before
   `dataverse.no` refuses an address that asks it often (403 Forbidden): the whole fetch that the earlier readers
   make at open failed three times. This snippet reads a deflated member in place, by range, and waits where the
   gateway refuses (below).

## What it reads

- **The dialect.** A file is taken for Priism/IVE by the int16 `-16224` (`0xC0A0`) at byte 96, which also gives
  the byte order (`a0 c0` little-endian, `c0 a0` big-endian). A file without the stamp is refused, saying what
  is at bytes 96-99 and whether the file is MRC2014 (`MAP ` at 208), which the `mrc-zip-member` readers read.
  Where byte 96 does not hold the stamp and byte 98 does, the header's int16 words are taken to be swapped in
  pairs (the BioTISR `SIM_gt.mrc` files that i818 was written on) and each is read from its partner's place.
- **Header.** Parsed by the snippet from the first 1024 bytes: `nx`, `ny`, the number of sections and the pixel
  type (bytes 0-15), the spacing (40-51), the axis order (64-75: 1 2 3, or 0 0 0 for unset), the size of the
  extended header (92), the time points (int16 at 180), the image sequence (182), the wavelengths (196) and
  their values in nm (198-207). Data starts at `1024 +` the extended header, which is skipped. A file shorter
  than its header says is refused at open.
- **The order of the frames comes from an index in the file**, nothing from a name. The sections are z positions
  x time points x wavelengths, and the image sequence says how they interleave, the fastest first: 0 `ZTW`,
  1 `WZT`, 2 `ZWT`. In the sample (sequence 1) section `w + 4 * (z + 5 * t)` is wavelength `w` of z position `z`
  of time point `t`. Frame `t` of the array is time point `t` as stored, which is the order of acquisition.
- **Axes.** `tczyx`, without the axes the file has one of: `t` the time points, `c` the wavelengths in the
  header's order, `z` the positions of one stack. A projection series of 4 wavelengths x 40 time points is
  `tcyx`; a file of one time point is `czyx` or `zyx`; one section is `yx`. The array also carries
  `wavelengths_nm`, the header's wavelengths in the order of `c` (not part of the harness API).
- **Pixel types.** 0 → uint8 (unsigned in this dialect), 1 → int16, 2 → float32, 6 → uint16, returned in native
  byte order with no value changed. Others (complex 3 and 4, 5, 7) are refused with this list.
- **Voxel size.** x, y and z in nm: the header's micrometres per pixel times 1000, to the 7 significant digits a
  float32 holds (`0.08` → 80.0, `0.5` → 500.0). `None` when x or y is not a positive number; z is left out
  when it is not, and where the array has no z. The time step is not reported.
- **Reads.** `read` returns the region it is asked for (`t` an index, as the harness asks; a slice works too).
  For each section it reads rows `y0..y1` and cuts `x` locally; sections whose rows follow one another in the
  file within 1 MiB (whole planes) are one read of at most 64 MiB. Sections are read in file order. Ints, slices
  with steps and negative steps are taken as numpy takes them; an int outside the array is an `IndexError`, an
  axis the array does not have a `ValueError`.

## Transport

- **A plain URL or a stored member** is read by range requests (`io.open`): opening costs the header's block, a
  read the rows it asks for. `access: chunk`.
- **A deflated member is read in place, never fetched whole.** `io.open` refuses it (`NeedsFetch`), so the
  snippet opens the zip itself by range, finds the member's packed bytes from the zip's directory and the
  member's local header, and inflates them forwards with `zlib`. The packed bytes are taken in runs that end on
  `io`'s 1 MiB blocks: up to 1 MiB where a pass starts (an open inflates the 1024-byte header and no more), then
  8 MiB at a time, one request of `io` each. A copy of the inflater's state (its 32 KiB window and its place in
  the stream) is kept every 4 MiB of inflated bytes, or more, so that a member keeps at most 1024 of them (about
  50 MB). A read ahead goes on from the cursor; a read behind it starts from the kept state before its bytes, and
  the packed bytes it needs again are in `io`'s block cache. The first pass to reach the member's end checks the
  inflated length and CRC-32 against the zip's directory. Neither the packed nor the inflated file is held in
  memory or written by the snippet.

  `access: file`: a deflate stream has no index, so a read costs the packed bytes from the last kept state up to
  the region's last section. In a new job that is the member from its start: frame 0 of the sample costs 27 MB,
  frame 30 another 537 MB, frame 59 the whole 1.1 GB. A job that reads several frames pays for the furthest one
  once.
- **A host that refuses requests.** The gateway before DataverseNO (`Server: Microsoft-Azure-Application-Gateway/v2`)
  answers 403 Forbidden, with no `Retry-After`, to requests of an address that has asked it often; every range
  read passes it, because `https://dataverse.no/api/access/datafile/<id>` redirects to a signed S3 link. `io`
  asks such a 4xx once more after 16 s and then raises it. The snippet waits and asks again: 20, 40, 80, 160,
  300 and 300 s (15 minutes in all for one read), for a 403 or 429 only. Nothing is lost by a wait: what was read
  is in `io`'s blocks and what was inflated in the kept states, so the pass goes on with the run that was
  refused. A refusal that outlasts the waits is raised as an `OSError` that carries the host's answer and says
  how long it lasted; any other error is raised at once. This is why the reader does not depend on one whole-file
  fetch: a fetch that is refused once starts again from nothing.
- **A server that does not serve ranges** (no length, or `Range` ignored): the file is staged whole with
  `io.fetch`, `access: file`.

## The file of this dataset

`https://dataverse.no/api/access/datafile/186595` is a zip of 1,116,342,945 bytes with one member,
`20210330_H9c2-gluc_mito-mChGFP_LTRDR50nM_1522_dvt-5sTL_005_ALX.dv`, deflated: 1,116,342,681 bytes packed,
2,516,777,984 inflated (the record's "2.5 GB").

| header | value |
|---|---|
| byte order, stamp | little-endian, -16224 at byte 96 |
| nx, ny, sections, pixel type | 1024, 1024, 1200, 6 (uint16) |
| spacing (um) | 0.08, 0.08, 0.5 |
| extended header | 194,560 bytes (data from byte 195,584) |
| time points (180), image sequence (182), wavelengths (196) | 60, 1 (`WZT`), 4 |
| wavelengths in nm (198-205) | 683, 608, 528, 435 |

Read as `tczyx` (60, 4, 5, 1024, 1024) uint16, x = y = 80 nm (the record's 80), z = 500 nm. The record leaves z
`null`: its logs give 250 or 500 nm by folder, and the paper's table gives 8 planes at 250 nm for this series
where the header gives 5 at 500 nm. The snippet reports what the header says.

`c` is 683 nm (LysoTracker Deep Red), 608 nm (mCherry), 528 nm (EGFP) and 435 nm, which is the brightfield
channel the record names as the last one. Measured on the file through the snippet (frames 0, 1, 30 and 59 read
whole, the middle plane of each compared):

- **The channels are what the header says.** Mean of `c` 0..3 in frame 0: 80, 94, 148 and 859 (min 458): the
  last is a transmitted-light image, bright everywhere. `c` 1 and `c` 2 correlate at 0.974 in the same plane:
  mCherry and EGFP are on the same protein here (the double tag mCherry-EGFP-OMP25). Any other pair of channels
  correlates at 0.05 to 0.19.
- **z is the second index.** Neighbouring z positions of one channel and frame correlate at 0.93 to 0.97 in the
  three fluorescence channels (0.56 to 0.69 in brightfield), which planes 0.5 um apart do and planes of
  different wavelengths (0.05 to 0.19) do not.
- **t is the slowest.** The same plane and channel correlates at 0.91 to 0.96 between frames 0 and 1, 0.69 to
  0.71 between 0 and 30 and 0.58 to 0.70 between 0 and 59 (brightfield 0.60, 0.30, 0.27): the cell moves on as
  the frames do.
- **The bytes are the member's.** The pass to frame 59 inflated all 2,516,777,984 bytes, and their CRC-32,
  `87360cc4`, is the one in the zip's directory. A 256 x 256 box of three z positions read afterwards from frame
  30 (behind the cursor, from a kept state) equals the same box of the frame read whole.

## Params

Both optional, and neither is needed for this dataset. Neither needs `harness describe`: each is chosen from the
error the snippet raises, or from the record.

- `timepoints` (a whole number ≥ 1). How many time points the sections hold, for a file whose header does not
  say (0 or 1 at byte 180) and whose record does (`100 sections = 10 z x 10 time points`). Absent: the header's
  count. A count that does not divide the sections is refused with what the header says and the counts that do
  (`timepoints 3 x 1 wavelength do not divide this file's 20 sections ...; The counts of time points that divide
  them: 1, 2, 4, 5, 10, 20`).
- `sequence` (`ztw`, `zwt`, `wzt`, `tzw`, `twz` or `wtz`). The order in which z positions, time points and
  wavelengths interleave, the fastest first; the first three are the ones a Priism header can name. Absent: the
  header's image sequence. A header with another value there, whose sections run along more than one of the
  three, is refused with these choices. Set it only where the header does not say or a measurement like the one
  above contradicts it.

There is no `timepoint` param: the series is one array, and a binding that had one array per time point through
i818 or i812 has one array through this snippet.

## Errors that list the choices

- `timepoints` that does not divide the sections, or a header whose own count does not: `ValueError` with the
  counts that do and what the header names.
- A header that does not name the order (image sequence not 0, 1 or 2): `ValueError` with the six orders.
- A member that is not in the zip: `KeyError` naming the zip's members that end in `.dv`, `.mrc`, `.mrcs`,
  `.rec` or `.st`, the first 100 and their count.
- A glob that matches nothing: `ValueError` with the same list (of the zip, or of the directory index). A glob
  that matches several files: `ValueError` naming the matches.
- A file that is not of the dialect, or has a pixel type or an axis order this snippet does not read:
  `ValueError` with the header values it found and what is supported.

## Known limits

- **A deflated member costs its packed bytes up to the frame read, in every job**, and at this host a request
  for every 8 MiB of them, each of which the gateway may refuse. The runs below took 8 minutes for 1.1 GB, about
  half of that waiting. The other full3D zips of the record are 0.7 to 2.4 GB, and five are 22 to 39 GB, which
  no job's byte cap holds beyond their first frames. A refusal longer than 15 minutes fails the read.
- The wait is in the snippet because the refusal is this host's (SPEC §0: a quirk of one host is a snippet's);
  it applies to every host the snippet reads, where a 403 that will not pass costs 15 minutes before the error.
- `access` is `file` for a deflated member and `chunk` otherwise. An offline job that finds the member in the
  raw cache (extracted by a fetch) reads that copy and reports `chunk`.
- A zip packed by another method than stored or deflate (deflate64, zstd, ...) is refused, as is an encrypted one.
- The swapped header is recognised by the stamp at byte 98 and read on the one assumption that all its int16
  words are swapped alike (i818's finding on the BioTISR files; here tested on a synthetic file).
- The extended header is skipped, not parsed: per-section times, exposure and stage positions are not read, and
  the time step is not reported.
- Tested on real data: the one member above (little-endian, sequence 1, uint16, deflated). Sequences 0 and 2,
  the orders with time before z, `timepoints` on a header that names none, big-endian and swapped headers, pixel
  types 1 and 2, stored members, plain URLs, globs, the `tcyx`, `tyx`, `czyx`, `zyx` and `yx` shapes, a server
  that ignores `Range`, a wrong CRC and a refusal that passes or lasts were tested on synthetic files over the
  harness's range server (15 tests, not part of the pull request, which may add nothing outside this directory).
- The record's other arrays (`PRJ/*_PRJ.tif`, ImageJ TIFF projections) are not this snippet's. The `PRJ/*_PRJ.dv`
  projections are of this dialect (a plain URL, `tcyx`) and were not read here.
- One file per array; a glob must match one file. Axis orders other than 1 2 3 and the unset 0 0 0 are refused.

## Example

`examples/dataverseno-11lltw-h9c2-stable-mito-brightfield.yaml`: the sample member as one raw array, no params,
no labels.

`harness smoke`:

```
ok: true
shapes.raw: [[60, 4, 5, 1024, 1024]]
shapes.labels: []
warnings: []
errors: []
bytes_fetched: 1706657
```

`harness crop --n 4 --seed 1` made four crops (frames 2, 57, 14 and 5; `source_access: file`) with no warnings
or errors, 1,067,059,873 bytes in 8 min 15 s: the gateway refused requests several times on the way and the
reader went on after each wait. `harness verify` reported only `crop.json has no licence` for each, because the
record block of the issue carries no licence. An earlier run of the same crop job without the wait failed after
26,872,481 bytes with `HTTPStatusError: Client error '403 Forbidden' for url
'https://dataverse.no/api/access/datafile/186595'`, and the gateway then refused every request of the address
for at least four minutes (it answered again within ten).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
