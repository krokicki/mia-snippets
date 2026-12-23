# dragonfly-orssession-zip-inflate-i1690

Reads one object of a Dragonfly (Object Research Systems) `.ORSSession` file, on the grid the session holds it on:

- a volume ROI (`CxvVolume_ROI`) as a `zyx` uint8 mask, 1 inside the ROI and 0 outside;
- an image channel (`CxvChannel`, uint16) as a `zyx` volume, which is what the session's ROIs are paired with.

Exactly one URL per array: the session, as a plain URL, a stored zip member, or a **Deflate zip member**, which is
inflated in order through range reads of the zip and never staged (`io.fetch` of the 7.1 GB member it was written
for would pass a job's byte cap). A binding has one array per object, all with the same URL; the arrays of one job
share one walk of the file.

The format is not published. What follows is the layout of `FIB-SEM/Mecoptera_20260220.ORSSession` of Zenodo
record 24819877 (Dragonfly 2025.1.0.14177, 7,149,972,989 bytes), worked out from its bytes: the whole file parses
this way, 792 records ending on its last byte. Nothing here comes from Dragonfly or its documentation, and it is
not the `ORSD` layout of a single `.ORSObject`, which `dragonfly-ors-roi-i448` reads.

## The file

All integers are little-endian.

| offset | size | content |
|---|---|---|
| 0 | 7 | `CAIFZ\0\0` |
| 7 | 5 | the build number in ASCII (`14177`) |
| 12 | 8 | u64 `L`, the length of the XML region (4,257,842) |
| 20 | `L` | `<XVision_Objects>`: every object of the session (1,358 here), padded with NUL |
| 20 + `L` | to the end | the records |

A **record** is `u64 n`, its length when decoded, then one or more Zstandard frames whose content sizes add up to
`n`. Each frame is cut into chunks: `u64 length`, then that many bytes (131,591 at most, the size of zstd's
stream output buffer). A frame ends where a chunk ends.

The records carry no name and the XML no offset (every `RecordOffset` and `DataOffset` is 2^64 − 1). The records
come in the order of the XML elements that have a `_dataRecordCount` attribute, in document order, one each. So
record k is reached by going through the k records before it. Nothing is decoded on the way: a frame's header
gives its content size, and its blocks are stepped over by their 3-byte headers.

- **`CxvChannel`**: one record, the voxels, 2 bytes each (`DataType` 2: uint16), linear index
  `i + ni * (j + nj * k)`. It is **one Zstandard frame** (6,730,473,750 bytes decoded, 2.32 GB stored).
- **`CxvVolume_ROI`**: two records, the element's and its `UserInfo` child's: UTF-16BE property strings (about
  200 bytes, not used), then the **runs**: pairs `(u32 first, u32 last)` of linear voxel indices, both included,
  sorted, never touching. The runs are 14 kB to 9 MB per ROI here.

`i`, `j`, `k` count along `direction0`, `direction1`, `direction2` of the object's `orientationBox`, whose
`direction{d}Size / direction{d}Spacing` is the number of voxels and whose spacing is in metres.

## What it returns

- **`axes`** `zyx` with `x = direction0`, `y = direction1`, `z = direction2`, nothing reversed or resampled:
  the voxels as stored. **`voxel_size_nm`** from the box spacing.
- A ROI: **`dtype`** uint8, values 0 and 1 (`segmentation_type: binary`). A channel: uint16.
- **`access`** `file`. A ROI's runs are decoded once (a few MB) and a read builds its rows from them. A channel
  is decoded whole on its first read and kept for the job, because one Zstandard frame can only be decoded from
  its start: 6.7 GB of memory for the channel here, plus its 2.3 GB of stored bytes while it is decoded (9.0 GB
  at the peak, measured). One channel is kept at a time.
- **`title`**, **`kind`** (the object's class) and **`grid`** as attributes of the array.
- `open_array` reads the header and the XML only. Of a deflated member it asks the zip for its directory and
  for the member's first 32 MB, the size of every read-ahead of the walk (`io` sends it as four requests side
  by side), so opening is not free: tens of MB.

## Params

- **`title`**: the object's title as the XML gives it, compared exactly (`cuticula`, `resliced from Box21043`).
- **`number`**: the object's number, from 1, counting the session's channels and ROIs in XML order. Only needed
  where two objects have one title; given together with `title`, both must name the same object.

How to choose without any other tool: bind the session with `params: {}` and run `harness smoke`. The error lists
what the file offers: every channel and ROI by number, class and title, the grid and box of each (size in voxels,
voxel size, the three direction vectors), and the classes of object this snippet does not read. Pick the ROIs by
their titles, which are the only class names such a file has, and pair them with a channel of the same grid. A
title or number that names no object raises the same list.

A ROI whose grid is not that of the image it is paired with cannot be bound to it: smoke then says the shapes
differ, and this snippet never resamples. That is the case for this dataset's TIFF stack (below).

## The session of Zenodo 24819877

22 objects with voxels, all on one grid: 1875 × 2119 × 847 voxels (zyx 847 × 2119 × 1875) of
12.41 × 12.54 × 21.36 nm (x, y, z), box directions (0.806, −0.381, −0.453), (0.535, 0.797, 0.280),
(0.255, −0.468, 0.846). The box is oblique to Dragonfly's world axes and its spacings are not the acquisition's
10 × 10 × 20 nm: the session holds a **reslice** of the FIB-SEM stack, not the stack of the deposit's
`slice-NNN.tif` files (615 × 1760 × 2207). The original channel and the box it was resliced from (`Box21043`)
are not in the session, so no ROI can be put on the TIFF grid from what the file says. The ROIs are therefore
paired with the session's own channel.

| number | class | title | stored bytes of the zip member read to reach its end | ROI voxels | planes z |
|---|---|---|---|---|---|
| 1 | CxvChannel | `resliced from Box21043` | 2.32 GB | | |
| 2 | CxvVolume_ROI | `res_tubular_body1` | 2.32 GB | 69,826 | 136..278 |
| 3 | CxvVolume_ROI | `res_tubular_body2` | 2.32 GB | 66,394 | 333..372 |
| 4 | CxvVolume_ROI | `res_gniazdo` | 2.32 GB | 1,256,706 | 264..393 |
| 5 | CxvChannel | `Inference GenericDenoising_v_1.0` | 4.70 GB | | |
| 6 | CxvVolume_ROI | `otoczka` | 4.70 GB | 596,820 | 497..551 |
| 8 | CxvVolume_ROI | `otoczkaUO` | 4.70 GB | 31,690,025 | 152..673 |
| 10 | CxvVolume_ROI | `box` | 4.70 GB | 309,087,350 | 152..846 |
| 11 | CxvVolume_ROI | `res_membrana1` | 4.71 GB | 2,568,366 | 155..285 |
| 12 | CxvVolume_ROI | `res_membrana2` | 4.71 GB | 2,489,437 | 116..297 |
| 13 | CxvVolume_ROI | `(otoczkaUO - res_gniazdo)` | 4.71 GB | 35,876,574 | 149..676 |
| 15 | CxvVolume_ROI | `podstawa_wlosa` | 4.71 GB | 34,999,080 | 0..300 |
| 19 | CxvVolume_ROI | `cuticula` | 4.74 GB | 40,505,215 | 0..385 |
| 21 | CxvVolume_ROI | `maska_odj` | 4.75 GB | 524,264,403 | 0..846 |
| 22 | CxvChannel | `Inference GenericDenoising_v_1.0-CLAHE` | 7.12 GB | | |

Numbers 7, 9, 14, 16, 17, 18 and 20 are ROIs titled `undoROI<guid>CxvVolume_ROI`, Dragonfly's undo copies of
other ROIs. The session also holds two meshes (`podstawa_wlosa (as Mesh)`, `cuticula (as Mesh)`), paths, lookup
tables and display objects, which are not read.

Checked against the channel (number 1), read through this snippet: the voxels of `res_gniazdo` returned over
z 260..399 are the 1,256,706 of its runs; on z = 300 the channel under it has mean 19,048 against 30,563 over the
rest of the image; on z = 200 `cuticula` (219,669 voxels) lies wholly on image, none of it on the zero padding
that is 57 % of the plane on z = 300, with mean 36,749 against 31,979; `maska_odj` on z = 200 is 88 % padding.
So channel and ROIs share the index order `i + ni * (j + nj * k)`.

## Known limits

- **Cost.** A Deflate member has no index and the records no offsets, so an object costs every stored byte
  before its end (table above): 2.32 GB for the first channel and the three ROIs after it, 4.7 GB for the others.
  Marks kept while inflating (the place in the zip and a copy of the inflater, every 7 MiB here) mean that a job
  inflates nothing twice, and `io`'s block cache that it fetches nothing twice; another job starts again. The
  third channel ends 7.12 GB into the member, past a 5 GB job cap: reading it raises `BudgetExceeded`.
- **A channel is decoded whole**, into memory: one Zstandard frame of 6.7 GB here, with 9.0 GB held at the peak,
  under the harness's default limit of 10 GB by about 1 GB. A larger channel is a `MemoryError`. A reader that
  decodes a region of the frame needs a Zstandard decoder that can stop and resume, which `imagecodecs` (the
  only one on the allowlist) does not offer.
- Only `CxvVolume_ROI` and `CxvChannel`, of one time point (`TSize` 1). A channel must be `DataType` 2 with one
  record of 2 bytes per voxel; a ROI must have its two records and a grid below 2^32 voxels (a larger grid would
  need the 64-bit runs that `.ORSObject` files have, and where a session keeps them is not known). Multi-ROIs and
  meshes are not read.
- The layout is inferred from one file of one Dragonfly version. A file that departs from it is refused where the
  snippet can tell: the magic, the XML length, a chunk or a frame that is not where the walk expects it, a
  record whose frames do not add up to its length, a channel record of another size, runs that are not sorted
  stretches of the grid.
- The grid is returned as stored. The box's direction vectors and origin are reported in the error list and not
  applied: the snippet does not rotate or resample a ROI onto another image.

## Example

`examples/zenodo-24819877-panorpa-mechanosensilla-fib-sem.yaml`: the four TIFF stacks through
`tiff-single-plane-glob-i540` as the match agent drafted them (no label lies on their grids), the session's
channel `resliced from Box21043` as a fifth raw, and nine ROIs as binary labels paired with it.

`harness smoke` of it reads a 256 × 256 patch of the channel and of each of the nine ROIs: ok, 4,819,299,955
bytes fetched of a cap of 5,000,000,000 (the zip up to the end of `cuticula`), 15 minutes at Zenodo's rate, 9.2 GB
resident at the peak. The only warnings are that the record gives the labels' dtype as unknown. A job that reads
the nine labels has about 180 MB of its cap left for the other raws.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
