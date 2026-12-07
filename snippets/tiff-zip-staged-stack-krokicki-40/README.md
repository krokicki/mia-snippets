# tiff-zip-staged-stack-krokicki-40

Reads one TIFF stack (multi-page or single page; ImageJ, OME or plain) that is a member of a zip whose server
sends no `Content-Length`, and presents it with the TIFF's own axes: a z-stack is `zyx`.

The other zip snippets reach a member through `io.open` or `io.fetch` on the `<zip url>::<member>` url. Both
need the zip's central directory by range, and so the zip's size from a HEAD request. A DSpace bitstream
(`api.repository.cam.ac.uk`) answers HEAD without `Content-Length`, and `io.open`, `io.fetch`, `io.list` and
`io.expand` of a member all raise `NeedsFetch` (`tiff-zip-member-krokicki-17`, and `harness list`).
`io.fetch(<zip url>)` of the zip itself does work there. This snippet stages the whole zip that way and reads
the member from the local file with `zipfile` and `tifffile`. `tiff-zip-staged-instance-masks` stages a zip
the same way but reads 2-D planes only.

## What it reads

- **URL.** Exactly one, `<zip url>::<member>` or `<zip url>::<glob>` (`fnmatch` syntax: `*`, `?`, `[...]`;
  `*` also crosses `/`). A glob must match exactly one member. The snippet matches it itself against the
  staged zip's member names, because `io.expand` cannot list such a zip.
- **What the zip offers is in the errors**, since `harness list` cannot say it:
  - a name or glob that matches nothing: the files of the folder the url names (when the zip has it), then
    every folder of the zip with its number of files, how many are TIFFs and one file name as an example;
  - a glob that matches several: the matching members, so `<zip url>::<folder>/*` lists a folder;
  - a member that is not a TIFF: says so, and how to list its folder.

  A list is cut after 120 names and says how many were left out; a narrower glob lists the rest.
- **Axes.** tifffile's `series[0].axes`, mapped to `czyx`: `Z`/`Q`/`I` → `z`, `C`/`S` → `c`, `Y`, `X`.
  Size-1 axes other than y/x are dropped; the native order is kept (an RGB `YXS` file is `yxc`). An ImageJ
  `ZYX` stack and a plain multi-page TIFF (`IYX`: its pages are taken as z) are both `zyx`. Any other axis
  (`T`, ...) or two letters that map to the same axis raise, naming the file's axes, shape and dtype and
  asking for `params.axes`.
- **dtype.** The file's.
- **Voxel size.** OME `PhysicalSize{X,Y,Z}` (with units), or the ImageJ calibration: `X/YResolution` (pixels
  per unit), `spacing`, and `unit` when it is a length (nm, µm/um/micron, mm). An ImageJ file whose unit is
  `pixel` or missing has no voxel size unless the binding sets `unit`. Otherwise `None`: plain TIFF resolution
  tags describe print size, not voxels.
- **Access.** `file`. `open_array` stages the whole zip with `io.fetch` (its full size counts against the
  job's byte cap once; later arrays and later jobs with the same dataset cache cost one HEAD request), then
  parses the member's TIFF header. No network after that.
- **Reading a member.** A stored member is read in place: zipfile seeks within it. A deflated member can only
  be inflated from its start, so a read inflates from where the last one stopped up to the last byte it needs,
  and what was inflated stays in memory; reading back costs nothing. How far the open itself reaches depends
  on where the file keeps its IFDs: an ImageJ stack has those of its later pages at the end, so opening it
  inflates the whole member; a file with its IFDs at the front is inflated only as far as the planes read.
  The inflated bytes of all members together are held to 1 GiB: past that the least recently read members are
  dropped and inflated again when read next. zipfile checks a deflated member's CRC32 when its end is reached.
- **Pages.** `read` decodes each page it needs whole (`asarray(key=k)`) and cuts the region from it.

## Params

All optional. None needs `harness describe`'s format parsers: the record and the snippet's own errors are
enough.

- `background`: for an integer **label** file whose background is not 0. Set it to the id the record's
  `classes` name as background (here `id: 1, name: background`; the deposit's README says "The background is
  labelled 1"). Every voxel holding that id is returned as 0, which is what the harness takes for unlabelled
  (aimed crops, the `labelled` filter, the instance PNG). No other value is changed, ids are not renumbered,
  and a 0 the file itself holds stays 0, so a file that has both reads them as one background. Fails at open,
  naming the file's axes, shape and dtype, on a file that is not an integer type or cannot hold the id. The
  snippet does not check that the id occurs. `harness describe --binding` shows the result: with the right id
  `fraction_nonzero` falls below 1 and `id_min` is above it. Leave it out for raw images.
- `unit`: `nm`, `um` or `mm`, for an ImageJ file whose calibration names no length unit (`unit=pixel`, or
  none) although its `X/YResolution` and `spacing` are physical, and the deposit says in which unit. The voxel
  size is then the file's own numbers in that unit. A file that names the same unit itself reads the same
  with or without it. Fails at open, naming the file's calibration (unit, both resolutions, spacing), on a
  file that names another length unit, is OME, or has no calibration to give a unit to; the same message is
  how to find out what a file states: set `unit` to a unit the deposit does not use. Without the param such a
  file simply has `voxel_size_nm: None`.
- `axes`: one `czyx` letter per axis of tifffile's series after the size-1 non-y/x axes are dropped, in
  tifffile's order. Only when the file's own axes are wrong or do not map (a plain multi-page TIFF whose
  pages are channels: `axes: cyx`), with the reason in the binding. A wrong number of letters fails at open
  with the file's axes and shape.

## Tested on

`cambridge-17863-cam-7793-arabidopsis-sam-lineage`: `PNAS.zip`, 5,248,014,438 bytes, 586 files, every one
deflated, 458 of them TIFFs (the largest 207,900,861 bytes inflated). Staging it took one request and about
three minutes.

The example binds the record's sample pair, plant 4 at 20 h:

| member | TIFF | params | array |
|---|---|---|---|
| `processed_tiffs/20hrs_plant4_trim-acylYFP.tif` | ImageJ `ZYX`, 107 pages, uncompressed, `unit=pixel`, `spacing=0.26`, XResolution 4552758/1000000 | `unit: um` | `zyx [107, 367, 326]` uint8, voxel size z 260.0, y and x 219.647 nm |
| `segmentation_tiffs/20hrs_plant4_trim-acylYFP_hmin_2_asf_0_s_2.50_clean_3.tif` | plain, 107 pages (`IYX`), uncompressed | `background: 1` | `zyx [107, 367, 326]` uint16, no voxel size |

- Both members read whole through the snippet equal `tifffile.imread` of the member's bytes taken with
  `zipfile` directly, and so do a 256×256 box of one plane and a strided run of planes of one row.
- The label as stored holds 328 ids, 1 to 328, no 0, and 67.8% of its voxels are 1. With `background: 1` it
  holds 0 exactly where the file holds 1 and the stored id everywhere else (327 ids, 2 to 328, 32.2%
  non-zero).
- `unit: um`: `PNAS/plant4/plant4_tiff_resolutions.txt` gives `["20hrs", (0.2196471, 0.2196471, 0.26), 1.274]`
  as the (x,y,z)-resolution and z-stretching factor, the numbers the file's calibration holds. The z the
  snippet reports is that 0.26 µm, as the file states it; the deposit's README says to divide it by the
  stretching factor to measure cells (0.204 µm here), which a reader of one file cannot know.
- `harness smoke` passes with no warnings. `harness crop --n 4` makes 4 crops, two of them aimed at an
  annotation, and in `harness preview` the cell outlines lie on the membranes and the area outside the
  meristem is unlabelled. `harness verify` reports only `crop.json has no licence`: the issue's record block
  carries no `license`. `harness describe --binding` gives the label one 4-connected component for 94 of the
  99 ids of the middle plane.
- Every one of the 458 TIFF members was opened through the snippet and one plane read (every 8th plane of each
  segmentation), 84 s in all: all are `zyx`. 126 acylYFP and 125 clv3 stacks are uint8; 125 cell and 82 nuclear
  segmentations are uint16. Each clv3 stack and each segmentation has the shape of the acylYFP stack of its
  plant and time point. No segmentation plane read holds a 0, and each one's smallest id is 1. Of the acylYFP
  stacks 44 name the unit `um`, 75 `pixel` and 7 none; the nuclear segmentations name `micron`, with the
  stretched z (204.08 nm for plant 4 at 20 h, where the raw's calibration says 260).
- The first error a wrong member name gives lists the folder's 39 files and the zip's 29 folders.

Not from real data, on zips written for the purpose and served by the harness's range server: a stored member
(read in place, nothing held); globs and each error that lists the zip, a listing cut at 120 names; `axes`,
an RGB file, a `TZYX` file that raises; `background` on an integer, a float and an out-of-range id; `unit` on
a `pixel`, a `micron`, an OME, a plain and an uncalibrated ImageJ file; an empty run of planes; the 1 GiB limit
(lowered) dropping and re-inflating members; a damaged deflated member failing its CRC.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.

## Known limits

- The job's byte cap must admit the whole zip, even for one small member: 5,248,014,438 bytes here, which is
  more than the 5,000,000,000 of the test command in `CLAUDE.md`. The smoke run above had
  `MIA_HARNESS_JOB_BYTES=5400000000`. Because the server names no size, the harness cannot refuse the fetch
  beforehand: under a smaller cap the download runs up to the cap and then fails with `BudgetExceeded`.
- The zip comes in one request (no size, so no pieces); a dropped connection starts it again.
- Harness commands that resolve the member urls themselves still meet `NeedsFetch` on such a server:
  `harness list`, `harness describe <zip>::<member>` and `harness fetch` (which reports each url as `stream`).
  `smoke`, `crop` and `describe --binding` go through the snippet and work; `harness stage` opens the arrays
  through the snippet too, by its code, but was not run here.
- One member per array: no stack assembled from several members, no time axis. Each time point is its own
  raw with its own labels in the binding.
- Only `series[0]`; other series and pyramid levels are ignored. A stack with one IFD for all its planes
  (ImageJ over 4 GiB) raises at open.
- A deflated member is held in memory as far as it was read (the whole member for an ImageJ stack), and a
  member larger than what the job may allocate fails with `MemoryError`. A binding with many arrays re-inflates
  members once more than 1 GiB of them is in use at a time.
- `background` maps one id. A file with several ids that are not objects needs another reader.
- `unit` is the binding's statement, not the file's; the snippet cannot check it. It gives y, x and z one
  unit, and applies no correction a deposit keeps outside the file (the z-stretching factor here).
- `voxel_size_nm` units other than nm/µm/mm are treated as unknown.
