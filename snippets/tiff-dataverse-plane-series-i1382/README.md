# tiff-dataverse-plane-series-i1382

A z stack whose planes are the files of a Dataverse dataset: one single-page TIFF per plane, named with the
plane's number, in a deposit that has no zip and no HTTP directory index, only a JSON file listing. The planes
are ordered by the number in their names. A colour page gives `zcyx`, a grey page `zyx`, and a palette page
`zyx` with the stored indices (a label).

Written for `harvard-dvn-hnls4b-tpfm-vasculature-manual-seg` (issue #1382): two two-photon stacks of mouse brain
vasculature and their manual segmentations, four flat deposits on Harvard Dataverse of one TIFF per z plane.

| deposit | files | a file |
|---|---|---|
| `doi:10.7910/DVN/MMAGMC` | `gel-BSA-FITC_TPFM0000.tif` to `0499` (500) | RGB 512 x 512 x 3 `uint8`, 786,787 B |
| `doi:10.7910/DVN/HNLS4B` | `gel-BSA-FITC_manual_segmentation0000.tif` to `0499` (500) | PALETTE 512 x 512 `uint8`, 263,840 B |
| `doi:10.7910/DVN/JIUYTQ` | `Lectin_TPFM0000.tif` to `0286` (287) | RGB, as above |
| `doi:10.7910/DVN/THWOKH` | `Lectin_manual_segmentation0000.tif` to `0127` (128) | PALETTE, as above |

No snippet read them. `tiff-http-tree-glob-samples-c-i962` and `tiff-palette-stored-values-glob-i902` take a
folder index, a path list or plain urls, and a Dataverse deposit has none: its files are served under ids that
only the listing gives. `tiff-dataverse-folder-class-canvas-lazy-i1281`, whose reading of the listing this one
takes over, reads grey pages only, in name order, and none of the three presents a part of a stack, which the
lectin raw (287 planes) needs against its label (128).

## What it reads

- **url**: one, the dataset's JSON file listing, on any Dataverse host:
  `https://<host>/api/datasets/:persistentId/?persistentId=<doi>` (the latest version; the files are at
  `data.latestVersion.files`), `.../versions/<n.m>?persistentId=<doi>` (one version, `data.files`) or
  `.../versions/<n.m>/files?persistentId=<doi>` (`data`). It is fetched whole with `io.fetch`, once per job: the
  API states no length for it, so it cannot be read by range (here 91 to 353 kB a deposit).
- **the files**: each entry of the listing gives a file's name (`label`), its folder (`directoryLabel`, absent
  for a file in no folder), its id (`dataFile.id`) and its length (`dataFile.filesize`). `glob` matches them by
  `folder/name`. File `<id>` is read from `https://<host>/api/access/datafile/<id>` of the listing's host, which
  redirects to a signed storage link (here on `dvn-cloud-iqss.s3.amazonaws.com`; the job needs both hosts). A
  matched file that is `restricted` raises at open.
- **the order of the planes**: by number, not by name. The matched names must be one series: alike but for
  one run of digits, and that run, read as a number, is the plane's number (`gel-BSA-FITC_TPFM0137.tif` is
  plane number 137; `t2_z7.tif` under the glob `t2_z*.tif` is number 7). The listing's own order is not used
  (Dataverse gives none), and neither is the order of the names as text (`z10` before `z2`). Raised at open,
  each with what was matched: matches of several series, a name without a number, names that differ in two
  numbers, two files of one number (`s1.tif` and `s01.tif`). One matched file is one plane, numbered by the
  last number in its name.
- **no gaps**: the numbers of the planes must be evenly spaced (in steps of 1, or of any other one step). A
  missing file would move every plane after it against the partner array, so it raises with the runs of numbers
  that are there; `planes` then binds each run as an array of its own.
- **`planes: [first, last]`**: the array holds the files numbered `first` to `last` only, both included;
  plane z is the file numbered `first + z` (times the step). Without it every matched file is a plane.
- **a plane's file**: a TIFF of a single page whose samples are whole bytes (`uint8`, `uint16`, `float32`, ...),
  in any compression `tifffile` decodes, of one of three kinds:
  - **colour** (photometric RGB, MINISBLACK with several samples per pixel, or the YCBCR of a JPEG page, which
    is decoded to RGB): `zcyx`, `(planes, samples, height, width)`, every stored sample a channel in file order
    (RGB: `c` 0 red, 1 green, 2 blue; an alpha sample is a fourth). With `sample`, that one sample as `zyx`;
  - **grey** (MINISBLACK, one sample): `zyx`, the stored values;
  - **palette** (PALETTE with a ColorMap, unsigned): `zyx`, the stored indices. The colormap is never applied:
    a segmentation saved with a colour LUT stores its class ids as the indices.

  Values are the file's, in the native byte order (the files here are big-endian). Anything else raises with
  what the file is: not a TIFF, several pages (an ImageJ stack behind one IFD too), MINISWHITE, 1-bit, CMYK.
- **all planes alike**: kind, height, width, samples, dtype and (palette) colormap are the first plane's file's,
  read at open. A file that differs raises when its plane is read, naming both files.
- **`voxel_size_nm`**: from an ImageJ calibration of the first plane's file, where it states one: y and x from
  the resolution tags when the ImageJ unit is a length (`micron`, `um`, `µm`, `nm`, `mm`, `cm`, `m`), and z
  from ImageJ's `spacing` where the file has it. Otherwise None, as for the files here (unit empty, resolution
  1 with no unit).
- **what a read costs**: `access` is `plane`: one file per plane, whatever the box. A file that the listing
  says is up to 8 MiB long (every file here) is taken whole with `io.fetch`, one request for the file, and then
  lies in the dataset cache for the next job. A longer file, or one of no stated length, is read by range: its
  header, then the rows a box covers where the pixels are stored raw in one run, else the strips or tiles that
  hold them (a JPEG page is decoded whole); a host that serves no ranges has it staged whole. The file read last
  stays open and its rows are kept, so the channels of a plane, asked for one by one, cost one read.

`open_array` fetches the listing and the first plane's file. Nothing else is asked for until a plane is read.

## Choosing the params

No param needs `harness describe`: each error lists what the listing or the file offers.

- `glob`: leave it out (or match nothing) and the error lists the listing's series as ready globs with their
  file counts and number ranges, e.g. `'Lectin_TPFM*.tif' (287 files, numbered 0 to 286)`. Take the glob of the
  one stack. `*` also crosses `/`, and a file in a folder is matched as `folder/name`.
- `count`: the number of files the glob matches, from the same error (or from the record's listing). It is
  counted before `planes` chooses among the files, so two arrays over the two parts of one stack give the same
  count. A listing url without a version follows the dataset's latest version, and `count` is what notices a
  new one.
- `planes`: only for a stack of which another array covers a part. The harness refuses a label whose extent
  along z differs from its raw's, so the longer stack is cut to the run of planes that the shorter one lies on:
  `[first, last]` with `last - first + 1` the shorter array's number of planes. Which run that is, is the
  dataset's to say. Where the two deposits number their planes alike, it is the numbers of the partner's files
  (the error for its missing glob lists them); where a label lies a plane off its raw's numbers, as here, it is
  that run shifted (see below). An end that no file is numbered raises with the numbers the files have. The
  planes outside the run can be bound as another array, or left out.
- `sample`: only for a colour page that is one channel in an RGB wrapping, where the other samples are empty
  or copies: the number of the sample that holds the image, from 0. Any number the file does not have (say 9)
  raises with the samples it has. Which sample holds signal shows in the per-channel statistics of
  `harness describe --binding` on the array bound without `sample`.

## The lectin label lies one plane off its file numbers

The record pairs `Lectin_manual_segmentation<n>` with `Lectin_TPFM<n>` and says the pairing is assumed from the
names. Measured through this snippet, label file n lies on raw file n+1. For a label plane, the correlation of
its mask with the green sample of the raw planes around it:

| label file | n-3 | n-2 | n-1 | n | n+1 | n+2 | n+3 | n+4 |
|---|---|---|---|---|---|---|---|---|
| lectin 0003 | 0.274 | 0.413 | 0.549 | 0.657 | **0.695** | 0.645 | 0.550 | 0.402 |
| lectin 0020 | 0.292 | 0.409 | 0.553 | 0.679 | **0.725** | 0.691 | 0.562 | 0.405 |
| lectin 0040 | 0.388 | 0.532 | 0.665 | 0.759 | **0.786** | 0.739 | 0.628 | 0.489 |
| lectin 0060 | 0.282 | 0.403 | 0.548 | 0.672 | **0.740** | 0.704 | 0.581 | 0.436 |
| lectin 0080 | 0.259 | 0.351 | 0.464 | 0.561 | **0.615** | 0.578 | 0.481 | 0.364 |
| lectin 0095 | 0.232 | 0.342 | 0.461 | 0.566 | **0.592** | 0.520 | 0.409 | 0.299 |
| lectin 0110 | 0.233 | 0.320 | 0.418 | 0.499 | **0.534** | 0.476 | 0.365 | 0.260 |
| lectin 0124 | 0.231 | 0.317 | 0.409 | 0.472 | **0.482** | 0.418 | 0.314 | 0.232 |

The profile is symmetric about n+1 in all eight (n and n+2 agree, n-1 and n+3 agree), and the mean green inside
the mask peaks at n+1 too. The gel-BSA pair, measured the same way on label files 0030, 0100, 0250, 0330, 0400
and 0470, is symmetric about n in all six (file 0250: 0.619, 0.761, **0.819**, 0.759, 0.608 for n-2 to n+2). So
the example binding gives the lectin raw `planes: [1, 128]` against label files 0000 to 0127, and
`planes: [129, 286]` for the unsegmented rest; lectin file 0000 is left out. The snippet reads either pairing:
`planes: [0, 127]` is the one by name.

## Limits

- **The Dataverse gateway limits requests.** Every request for a file goes to the Dataverse host, which
  redirects it to storage, and a plane's first read is three such requests through the harness transport: its
  HEAD (the signed link refuses it), the one-byte GET for the file's size, and the file. While this snippet was
  tested, some 110 planes were read within about three minutes for the measurement above (some 300 requests),
  and the next request, for a listing, was answered 403, as was the transport's one retry of it; four minutes
  later the host answered again. `tiff-dataverse-folder-class-canvas-lazy-i1281` reports the same after about
  250 requests within a minute. A job that reads many planes in quick succession can be
  refused, whatever the snippet does: it sends the fewest requests the transport allows for a file. Planes
  that a job fetched lie in the dataset cache afterwards.
- One series per array, ordered by one number. A stack whose files differ in two numbers (a time point and a
  plane, a tile and a plane) is bound one glob per value of the other number, or needs another snippet.
- The files of one array are of one size and kind. Only the first file is looked at when the array is opened;
  a file that differs, or is not a TIFF despite its place in the series, fails when its plane is read.
- A palette file gives its stored indices whatever its colormap shows: a grey picture saved with a LUT that
  does not rise with the stored value would be read as its indices, not its greys.
- The z spacing is reported only where a file's ImageJ metadata states it; the files of a stack saved plane by
  plane usually do not. Here the files state no calibration at all.
- The listing has no ETag and no length, so the transport cannot tell a changed listing from the cached one;
  `count`, or a url that names the version, pins what is read. A draft or deaccessioned version is not served
  to an anonymous job.
- Not exercised on real data: grey pages, 16-bit and float samples, compressed, tiled and planar pages, files
  longer than 8 MiB and the ImageJ calibration. They are covered by the local tests below, on written files.

## Tested on

`examples/harvard-dvn-hnls4b-tpfm-vasculature-manual-seg.yaml`: the gel-BSA-FITC stack with its segmentation,
the lectin planes 1 to 128 with theirs, and the lectin planes 129 to 286 without a label.

- `harness smoke`: ok in 4.5 s from a cold cache, no warnings, 3,862,714 bytes fetched (the four listings,
  974,673, and the first plane's file of each of the five arrays); raws `[500, 3, 512, 512]`,
  `[128, 3, 512, 512]` and `[158, 3, 512, 512]`, labels `[500, 512, 512]` and `[128, 512, 512]`.
- `harness crop --n 4`: 4 crops in 7.5 s (6,562,869 bytes; 16 draws rejected by the content filter, the planes
  being mostly dark, and 5 for overlap), three of the gel-BSA stack and one of the lectin stack, each with its
  label. `harness verify` faults them only for `crop.json has no licence` (the record block of the issue states
  none).
- `harness describe --binding`: every label plane sampled holds the one id 1 (1.6 to 2.2 % of the pixels, in 26
  to 56 components); every raw plane sampled has signal in `c` 1 only (`c` 0 and 2: max 0).
- Through the loader and the harness `io`, 17 planes read whole and as a 256 x 256 box, channel by channel:
  gel-BSA raw and label 0000, 0137, 0250, 0499; lectin raw 0000, 0060, 0127 (under `planes: [0, 127]`) and
  0128, 0200, 0286 (under `planes: [128, 286]`, as planes 0, 72 and 158); lectin label 0000, 0060, 0127. Each
  equals an independent decode of the file of that number (`tifffile.imread`), whose bytes have the MD5 the
  listing states. The labels store 0 and 1 only; the raws are 0 in red and blue. `sample: 1` gives the green
  sample as `zyx`, equal to `c` 1.
- The errors, on the real listings: no `glob` lists `'Lectin_TPFM*.tif' (287 files, numbered 0 to 286)`; a wrong
  `count` states the 287 found; `planes: [0, 300]` states the numbers 0 to 286; `sample: 5` states the samples
  0 to 2.
- Local tests (24, through the loader over the harness's range server, on files written with `tifffile`): the
  order by number against a shuffled listing and names whose text order differs; `planes`, steps other than
  1, gaps, two files of one number, two differing numbers, several series, a name without a number, restricted
  files; RGB pages as strips, deflate and LZW strips (with predictor), deflate tiles, planar samples and JPEG;
  grey pages of `uint16`, `int16` and `float32` in both byte orders; a 16-bit palette; the ImageJ calibration; a
  file of another size or colormap, a non-TIFF, a multi-page file, MINISWHITE and 1-bit; the three listing
  forms, folders, a refused HEAD (one-byte GET, then the file, once for the three channels of a plane); a 9 MB
  file read by range (a box costs its rows' blocks, not the file); files of no stated length, and a host that
  serves no ranges.
