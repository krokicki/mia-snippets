# tiff-roi-pages-instance-ids-i931

Reads one multi-page TIFF whose pages are binary masks, one region of interest (ROI) per page, and presents
it as one `yx` plane of instance ids: **the id of a ROI is its 1-based page number**, `0` is where no page is
set. One URL per array, a zip member (`<zip url>::<member>`) or a plain URL.

It was written for the ground truth of the HPC2 voltage-imaging videos (Zenodo 10020273): each
`HPC2_GT/<name>.tif` holds the neurons of the video `HPC2/<name>.tif` as a tifffile shaped stack `QYX`
(`{"shape": [6, 124, 314]}`), uint8 with the values 0 and 255, one page per neuron, on the video's pixel grid.
The page count (1 to 12) and the yx size differ from file to file, and **the ROIs overlap** in 6 of the 13
files: two neurons that lie one above the other in a widefield image share pixels.

Why it exists: `tiff-zip-member-channel` with `axes: cyx` and `channels: onehot` reads the same layout as
class ids and raises at `read` on a pixel that is set in several pages (`39 pixels are set in more than one
channel` for `02_01`). Binding each page as its own label with `channel` does not fit either: the number of
ROIs differs per video, and all of them are one label (`manual_gt-neuron-instance`).

## What it does

**Open** reads headers only. The file must be one series of one-sample pages along at most one axis, of an
integer or boolean type, and every page of the file must belong to it (see Refusals). The array is

- `axes` `yx`, `shape` the pages' own, so it is the file's and may differ between the files of one dataset;
- `dtype` `uint16` whatever the file stores: the ids are page numbers, not the stored bytes (255 here);
- `voxel_size_nm` from an OME `PhysicalSizeX/Y` or an ImageJ `unit` with `X/YResolution`, else `None` (the
  HPC2 files state none: a shaped description has no calibration, and plain resolution tags describe print
  size);
- `access` `plane`: the array is one plane and any box of it costs every page.

**The first read** decodes every page once, in page order, and keeps the merged plane; a read returns the
region asked for as a copy, and later reads cost nothing. A pixel is set in a page where the page is not 0.
Every page is needed even for a small box, because the default rule goes by each ROI's whole area.

**Pixels set in several pages** go to one ROI, by `overlap`:

| `overlap` | the pixel goes to |
|---|---|
| `smaller` (default) | the ROI that covers the fewest pixels in its whole page; of ROIs of one size, the later page |
| `first` | the earliest page that is set there |
| `last` | the latest page that is set there |

With `smaller` a small ROI that lies on a large one stays whole and the large one loses the shared pixels, so
of two overlapping neurons the one that would suffer most from the loss keeps its outline. The plane is a
function of the file and the rule only, never of the region read or the order of reads.

What the plane cannot say: a pixel has one id, so the ROI that loses a shared pixel is smaller in the plane
than in its page, and a ROI all of whose pixels go to others (or a page with no pixel set) has no pixel and
its id is in no crop. Ids are page numbers and stay so: they are not renumbered when one is missing.

## Params

- `overlap` (optional): `smaller`, `first` or `last`, as above. Leave it out unless the dataset gives its ROIs
  an order (a z order, a priority, "later annotations replace earlier ones") that `first` or `last` states;
  it changes nothing in a file without overlap. Any other value raises an error that lists the three with
  their meaning.

Nothing else is chosen. That the pages are ROIs and not z planes, time points or channels is the binding's
statement, made by choosing this snippet, and its `reasons` say where it comes from (here the record:
"each page is one neuron ROI as a binary mask"); tifffile names the page axis of these files `Q` (unknown),
and the snippet takes an `I`, `Z` or `T` page axis the same way. None of this needs `harness describe`:
`harness smoke` on a binding that names the snippet opens the file or prints one of the errors below.

## Refusals

Each error names the url and what the file holds:

- several series (pages of more than one shape or dtype): the axes, shape and dtype of each series;
- pages with samples (RGB), a channel axis or more than one page axis (`ZCYX`): tifffile's axes and shape;
- a page that tifffile leaves out of the series (a second page of another size): the page count and each
  page's shape and dtype;
- float pages: the dtype;
- more than 65,535 pages;
- at read, a page that holds more than one value beside 0 (a label image of ids, a grey image): the page
  number and its values. Such a file is not one binary mask per page; a stack of ids is read by
  `tiff-zip-member`.

## Access and cost

- A stored zip member or a plain URL with Range is opened with `io.open`; a deflated member (the HPC2 masks),
  or a server without Range, raises `NeedsFetch` and is staged whole with `io.fetch`.
- `open_array`: the headers and the IFDs. tifffile counts the pages, so a file read by range costs the 1 MiB
  blocks that hold its IFDs.
- first read: the whole file, once (a ROI mask file is small: 39 kB to 804 kB here, 0.3 to 1.7 kB deflated).

## Known limits

- **Every page is decoded for any region**, and the merged plane is kept in memory, 2 bytes a pixel per opened
  array. That is right for ROI masks of a field of view and wrong for a stack of thousands of large pages.
- **One id per pixel.** Overlap is resolved, not kept; a consumer that needs each ROI's full outline reads the
  pages themselves. How many pixels a rule moved is not reported by the array (see the table below for HPC2).
- `smaller` compares whole-page areas, so it cannot be told from a crop alone which ROI was on top.
- An ImageJ stack over 4 GB that stores all its images behind one IFD is refused by the page count check.
  Not tried: tiled pages, multi-file series.
- The per-annotator ImageJ ROIs beside the masks (`HPC2_GT/Annotator?/*.zip`, `*.roi`) are not read.
- Nothing checks that the mask is on its video's grid beyond the harness's shape check of a label against
  its raw.

## Example

`examples/zenodo-10020273-hippocampus-voltage-imaging-hpc2.yaml` binds two of the 13 pairs: `02_02` (5 ROIs,
no overlap) and after it `02_01` (6 ROIs, 39 pixels set in two pages), each video read by
`tiff-zip-member-timepoint` (`axes: tyx`, `t: 0`: `02_01` is an ImageJ stack that states 15000 slices, `02_02`
20000 plain pages of the Hamamatsu camera software, and the record says the pages are time points) and each mask
by this snippet with no params. Every video is a deflated member that has
to be fetched whole for its one frame (0.82 to 1.99 GB a member, 16.7 GB for all 13), so the example stays
with two small videos that show both cases, 1.94 GB; the masks of all 13 were read without their videos.

The 13 masks, read through the loader and the harness `io` from Zenodo (all deflated members, staged), in
file order with `02_01` last; each plane, and a 60 x 200 box of it, compared with a pixel-by-pixel reference
for the three rules, and each id checked to lie only where its page is set:

| file | pages, y, x | pixels in two pages | `smaller`: ROI area -> pixels kept (the others keep all) |
|---|---|---|---|
| 00_02 | 3 x 116 x 498 | 0 | |
| 00_03 | 7 x 116 x 498 | 21 | 414 -> 405, 470 -> 458 |
| 01_01 | 3 x 124 x 398 | 0 | |
| 01_02 | 1 x 124 x 314 | 0 | |
| 01_03 | 7 x 124 x 310 | 26 | 309 -> 283 |
| 01_04 | 6 x 138 x 310 | 0 | |
| 01_05 | 1 x 138 x 310 | 0 | |
| 01_06 | 2 x 138 x 370 | 9 | 236 -> 227 |
| 02_02 | 5 x 124 x 314 | 0 | |
| 02_03 | 5 x 138 x 484 | 0 | |
| 02_06 | 12 x 138 x 484 | 24 | 162 -> 150, 235 -> 223 |
| 02_08 | 5 x 138 x 450 | 45 | 260 -> 215 |
| 02_01 | 6 x 124 x 314 | 39 | 235 -> 223, 219 -> 192 |

No pixel is set in more than two pages, every page holds 0 and 255 only, and every id 1..N is present in its
plane under each rule. Under `smaller` the ROI that loses most keeps 83 % of its pixels (`02_08`), under
`first` 74 % and under `last` 83 %.

Tested against `zenodo.org` when this was written (2026-12-16), in one workspace, in this order:

- `harness smoke` on the example binding: `ok`, raws and labels all 124 x 314, 1,936,173,674 bytes in 18.5
  minutes (the two videos, 1.57 and 1.17 GB inflated; Zenodo answered most requests with 429 and `io` waited).
  Warnings: `raw 0`, `raw 1: dtype uint16 is not the record's ['unknown']` and `label 0`, `label 1: dtype
  uint16 is not the record's ['uint8', 'unknown']`: the record gives the stored type of the masks, the array
  holds ids.
- `harness describe --binding`: `ok`, no further bytes. Label 0 (`02_02`): 5 ids, 1 to 5, 2.51 % of the plane
  non-zero. Label 1 (`02_01`, read after it): 6 ids, 1 to 6, 2.95 % non-zero, which is its 1,149 set pixels (the
  six areas add up to 1,188, 39 of them shared). Every id of both is one 4-connected component: the rule cut
  no ROI in two.
- `harness crop --n 4`: 2 crops made, none rejected, both 124 x 124 boxes of `02_02` (a raw lower than 256 is
  cropped at its own height), one placed on an annotation. `harness verify` finds each crop's PNGs, box and
  label in order; its one error is `crop.json has no licence`, which the record block of the issue does not
  carry. `harness preview` draws the ROI outlines on each crop.
- The grid: on the mean of 500 frames of each video the merged plane's ROIs lie on cell bodies. The mean
  inside the ROIs is 1385 against 968 outside for `02_02` and 1280 against 976 for `02_01`, each ROI's own
  mean is above the outside (1342 to 1412, 1137 to 1359), and the inside mean is lower for the plane shifted
  by 8 or 16 pixels along y or x (1195 to 1362, 1219 to 1269) or flipped (1225 to 1263, 1214 to 1235).

On local files written by tifffile, through the loader and the harness `io` over its range server: a zip of a
file without overlap and one with (a small ROI inside a large one, two ROIs of one size across each other, an
empty page), stored and deflated; boxes, single rows, columns and points, stepped and reversed selections and
a region without keys, all equal to the reference; a returned box written to and the plane unchanged; 12 random
rectangles under each rule; a single-page file, an ImageJ stack and an OME-TIFF with a calibration (voxel size
250 x 500 nm), an ImageJ stack stating `TYX`, plain deflate pages without a description, boolean and uint16
masks, 65,535 pages of one size (the last id is 65535). Each refusal above raises its error. Opening a stored
10 MiB member of 40 pages cost 1 MiB and the first read the rest.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
