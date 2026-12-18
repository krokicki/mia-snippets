# tiff-shaped-axes-i1043

Reads one plain multi-page TIFF at an HTTP(S) URL that tifffile wrote with a shaped description
(`{"shape": [39, 47, 320, 320]}`) and no axis names: a stack whose pages are z planes, channels, time points
or several of these. The binding names the axes of the stated shape (`axes`) and, where one of them is time,
the time point to read (`t`). The array is what remains, in the file's own dtype.

It was written for Zenodo record 18686988 (the Aydin denoising examples): 17 zstd-compressed stacks of 3.7 to
854 MB, uint16 and uint8, as zyx, zcyx (channels as pages, and channels as the samples of a page), tzyx and
tyx (movies of 8000 and 20000 pages). Each page's IFD lies between the compressed pages, so the readers that
find a page by walking IFDs by range ask for the whole file in 1 MiB requests before the first pixel
(`tiff-zip-member-timepoint`: 11 min 40 s for a 57 MB file), and `tiff-shaped-pages-i676`, which opens such a
file from its first IFD, reads only `[z, y, x]` stacks of grey pages.

## What it does

**Open** costs one HEAD and the file's first 1 MiB block, whatever the file holds: the first IFD and its
description. The shape is the description's, the dtype page 0's. No other IFD is read and nothing is staged.

**A page** holds the last axes of the stated shape, and the axes before them count the pages in file order,
the last one fastest (page `z * 2 + c` of a `[46, 2, 1024, 1024]` file read as `zcyx`):

| page 0 | a page holds | stated shape | `axes` |
|---|---|---|---|
| grey, `(y, x)` | y, x | `[164, 128, 128]`, `[46, 2, 1024, 1024]`, `[8000, 320, 320]` | `zyx`, `zcyx`, `tyx` |
| samples as separate planes, `(3, y, x)` `SYX` | the samples, y, x | `[294, 3, 768, 768]` | `zcyx` |
| interleaved samples, `(y, x, 3)` | y, x, the samples | `[5, 40, 30, 3]` | `zyxc` |

tifffile stores any `[..., 3 or 4, y, x]` stack of uint8 or uint16 as pages of separate sample planes when it
is not told otherwise, whatever those 3 or 4 are, so `axes` names the samples like any other axis (`c` for
the files here).

**A read** finds its pages in one of two ways.

- **By range**, when the pages lie at the start of the file: a page whose number is in the first eighth of
  the stated pages and whose IFD the walk then finds in the first eighth of the file, and any page whose IFD
  lies in the block the open read. The IFD chain is walked from the first IFD, and what the walk needs
  beyond the first block is asked for 8 MiB at a time, one request, not one request per IFD. Time point 0
  of a movie and the first planes of a stack are read so and cost their own bytes; a file of up to 1 MiB is
  never staged.
- **From the whole file**, staged with `io.fetch` (8 MiB pieces, several at once) on the first read that needs
  a page further in. The copy's pages are counted and compared with the stated shape, and every later read,
  and a later job with the same dataset cache, costs no bytes.

The first eighth is where reading by range costs fewer requests than staging: 8 MiB a request either way.
A page further in by its number is not looked for by range at all, so a far read costs the file and nothing
more; a job that reads near pages first and far ones later asks for at most an eighth of the file twice.

Only the strips a read covers are decoded (by tifffile's decoder for the page: zstd, deflate, LZW, raw, with
or without a predictor), and of a page with separate sample planes only the samples asked for. A page that is
not stored in such strips (tiles, JPEG) is decoded whole. Every page read must have page 0's shape, dtype and
sample layout.

`access` is `file`: a far read costs the whole file once, so a job's crops of one array belong together.

## Params

Neither needs `harness describe`: `harness smoke` on a binding that names the snippet prints the error, and
the error states what the file offers.

- **`axes`**: one letter of `tczyx` for each number of the stated shape, each once, with `y` and `x` where the
  page has them (last; before the samples of an interleaved page). The file does not say which axis is z, c or
  t (tifffile calls them `Q`): that comes from the record (its `arrays[].axes` and description), and the
  binding's `reasons` say so. Without `axes`, or with a value that does not fit, open raises with the stated
  shape, page 0 and every value that fits:

  ```
  ValueError: https://…/Hyman_HeLa.tif: params.axes is needed: the shaped description states shape [39, 47, 320, 320] and page 0 (320, 320) 'YX' uint16, compression ZSTD, and names no axes. It takes one letter of 'tczyx' for each of the 4 numbers, each once, with y and x last, the axes of a page: 'tzyx' or 'tcyx' or 'ztyx' or 'zcyx' or 'ctyx' or 'czyx'. Which it is comes from the record; with t, params.t picks the time point
  ```

  `axes` may be left out for a stated shape of two numbers (`yx`) and for a description that names its axes
  itself (`{"shape": …, "axes": "TZYX"}`, as tifffile writes when it is given them).
- **`t`**: the time point to read, from 0, when `axes` has `t`; an `Array` has no time axis, so one array is
  one time point and a binding lists the time points it wants as separate raws. A missing or wrong `t` raises
  with the number of time points (`axes 'tzyx' of shape [10, 15, 729, 729] have 10 time point(s); give t from
  0 to 9`), and a `t` for axes without time raises too. `t: 0` is read by range; a time point past the first
  eighth of the file stages it. A label gets the `t` of the raw it pairs with.

The array's axes are `axes` without `t`, in the file's order: `zcyx` stays `zcyx`, `tzyx` becomes `zyx`,
`tyx` becomes `yx`.

A file the snippet does not read raises at open and says what the file holds instead: no shaped description
(an ImageJ or OME TIFF: the error quotes the description and the software tag and names
`tiff-zip-member-i566`), a stated shape that does not end in what page 0 holds, pages with a depth, or an
Orientation tag other than top-left.

**Voxel size:** `None`. A shaped description states none, and the resolution tags (1/1 here) describe print
size. Take it from the record.

## Known limits

- **A far page costs the whole file**, whatever its size. That is right for the files here (at most 854 MB)
  and wrong for a stack of many GB; an uncompressed `[z, y, x]` stack of that size is
  `tiff-shaped-pages-i676`'s, which reads rows by range.
- **One time point per array.** A movie of 8000 frames is 8000 possible raws; the example binds frame 0 of
  each, which costs the first block. Any frame past the first eighth costs the file.
- **The description is believed.** Pages are counted only once the file is staged. By range, a description
  that states more pages than the file has raises when the walk meets the last IFD, and one that states fewer
  goes unnoticed.
- A file whose IFDs do not follow each other from the start (an uncompressed tifffile stack keeps them behind
  the planes) is not found near and is staged at its first read beyond page 0.
- A host that gives no size or ignores Range raises `NeedsFetch` at open, and the file is then staged whole at
  open. Tested on local files only.
- An error that a range read raises while tifffile parses a page is raised as it is (tifffile alone would log
  it and go on with half a page); the snippet adds no retries to `io`'s own.
- No zip members, no pyramid levels, no voxel size, and no check of content: `io` checks the length of every
  body, and these files carry no checksum.

## Example

`examples/zenodo-18686988-aydin-denoising-example-datasets.yaml`: the 17 microscopy stacks of the record as 21
raws, no labels (the record has none).

| raws | files | stated shape | page 0 | `axes`, `t` | array |
|---|---|---|---|---|---|
| 0-5 | C2-DrosophilaEggChamber-small, fixed_pattern_noise, Myers_Tribolium, SPC0, Leonetti_OC-FOV ×2 | `[164, 128, 128]` … `[108, 1352, 532]` | grey uint16 | `zyx` | zyx |
| 6 | Royer_confocal | `[75, 3, 444, 331]` | `(3, 444, 331)` SYX uint16 | `zcyx` | zcyx |
| 7-9 | Leonetti_p1H8, p4B3, p1H10 | `[46, 2, 1024, 1024]`, 35 and 36 planes | grey uint16 | `zcyx` | zcyx |
| 10 | Flybrain_3ch_mediumSize | `[294, 3, 768, 768]` | `(3, 768, 768)` SYX uint16 | `zcyx` | zcyx |
| 11-13 | Hyman_HeLa | `[39, 47, 320, 320]` | grey uint16 | `tzyx`, t 0, 19, 38 | zyx |
| 14-16 | Maitre_mouse blastocyst | `[10, 15, 729, 729]` | grey uint8 | `tzyx`, t 0, 5, 9 | zyx |
| 17-20 | Cognet_1-100fps, -200fps, -400fps, Cognet_r03 | `[8000, 320, 320]`, `[20000, 80, 80]` | grey uint16 | `tyx`, t 0 | yx |

Tested against `zenodo.org` when this was written (2026-12-16). During the smoke Zenodo answered `429` to
nine in ten requests of the harness's client (329 of 363: `x-ratelimit-remaining: 0` for that client name,
while the same request from `curl` was answered at once with 132 of 133 left), so its time is that of 2 to
4 answered requests a minute; the later jobs got 7 to 15 a minute. The requests a read makes are what
decides its time on this host.

- `harness smoke` on the example binding: ok, the 21 raws with the shapes above (`[164, 128, 128]` …
  `[75, 3, 444, 331]`, `[46, 2, 1024, 1024]`, `[294, 3, 768, 768]`, `[47, 320, 320]` ×3, `[15, 729, 729]` ×3,
  `[320, 320]` ×3, `[80, 80]`), 17,825,792 bytes: 1 MiB for each of the 17 files, and the patch of raw 0 from
  the block its open read. 14 min 51 s for 17 HEADs and 17 GETs (363 requests sent, 329 answered `429`).
  Warnings `raw 14`, `raw 15`, `raw 16: dtype uint8 is not the record's ['uint16']`: Maitre is uint8, as the
  record's notes say.

- The files the issue names, in one job through the harness's `IO` and loader, each read compared with
  tifffile's own decode of the staged file: ok, 1,171,796,687 bytes in 20 min 30 s.

  | file, params | read | how | bytes | equal to tifffile |
  |---|---|---|---|---|
  | C2-DrosophilaEggChamber-small (3.7 MB), `zyx` | plane 0 whole | by range, the open's block | 0 | yes, once staged |
  | | z 80-83, a 90×100 box | staged, 164 pages counted | 3,680,564 | yes |
  | Maitre (57.5 MB), `tzyx` t 5 | z 7, 256×256; z 0-14, 64×64 | staged, 150 pages counted | 57,472,732 (+6 MiB, see below) | yes |
  | Maitre, `tzyx` t 0 | z 14, 256×256 | from the copy | 0 | |
  | Flybrain (525 MB), `zcyx`, samples as c | z 10, all 3 channels, 256×256 | by range, past 10 IFDs | 17,825,792 | yes, against the first 30 MB fetched apart |
  | | z 12, c 1, 256×256 | by range | 7,340,032 | yes, likewise |
  | Leonetti_p1H8 (146 MB), `zcyx`, channels as pages | z 23, both channels; z 40-42 of c 1 | staged, 92 pages counted | 146,173,298 (+16 MiB, see below) | yes |
  | Cognet_1-400fps (835 MB), `tyx` t 0 | the whole 320×320 frame | by range, the open's block | 0 | yes, once staged |
  | Cognet_1-400fps, `tyx` t 700 | 256×256 | by range, 9 requests of 8 MiB past 700 IFDs | 75,497,472 | yes, once staged |
  | Cognet_1-400fps, `tyx` t 7999 | 256×256 | staged, 8000 pages counted, 392 s | 835,495,245 | yes |

  Each open cost 1,048,576 bytes, and a second open of a file nothing. The Maitre and Leonetti reads ran
  before the snippet's last change and walked an eighth of the file by range (6 and 16 MiB) before staging
  it; a far page is no longer looked for by range, and the Cognet read of frame 7999, made after the change,
  cost the file's 835,495,245 bytes and nothing more.
- `harness crop --n 4` on the example binding, as the mia-data worker runs it (with the dataset cache of the
  job above): 4 crops made, none rejected, no errors, 539,101,940 bytes in 9 min 4 s: 1 MiB for each of the
  13 files not yet in the cache and Flybrain staged whole (525,470,452 bytes, 294 pages counted), which the
  sampler drew all four crops from (z 264 c 0, z 83 c 2, z 59 c 0, z 262 c 1: far pages, one sample plane
  each). The min, median and max in each `crop.json` are those of the same box in tifffile's decode of the
  staged file, and the PNGs show the tissue.
- On local files written by tifffile, over the harness's range server, 24 tests: zyx, tzyx (uint8, every `t`),
  tyx (300 pages), zcyx with channels as pages, as separate sample planes (default strips, 7 and 64 rows a
  strip) and interleaved (`zyxc`); zstd, deflate, LZW, raw, big-endian, BigTIFF, tiles, 5 rows a strip,
  float32, a `[y, x]` file without params and a description that names its axes. Whole arrays, boxes, single
  indices, stepped and reversed selections are all equal to the array written. Open of a 20 MB stack costs
  1 MiB and one GET; a read of its first planes one more request; a read of its last plane stages it, after
  which nothing more is asked for. Reading one channel of 8 rows decodes the two strips that hold them. A
  description that states more pages than the file has, a missing or misfitting `axes` or `t`, an ImageJ
  file, a host without Range and an error raised inside tifffile's parsing each behave as described above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
