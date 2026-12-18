# jpeg-targz-xlsx-class-canvas-i1173

Colour JPEG images of differing height and width inside a gzip-compressed tar archive, one image per z plane on
a canvas, and the class that a table gives each image as a label on the same planes. The table is one sheet of an
Excel workbook (`.xlsx`) that is a member of a second tar.gz.

Written for [zenodo-165514-planktonic-foraminifera-atlantic](examples/zenodo-165514-planktonic-foraminifera-atlantic.yaml):
`edf_images.tar.gz` (8.43 GB) holds 124,230 JPEGs `edf_images/<slide>_obj<NNNNN>_edf.jpg`, and
`metadata_tables/Table3.xlsx` inside `metadata_tables.tar.gz` (2.5 MB) gives each object an Object Type, one of 16
categories or `withheld`.

## What it returns

| array | params | axes | dtype | planes |
|---|---|---|---|---|
| images | no `classes` | `zcyx`, c = R, G, B | uint8 | one per image, the image at the top left of `canvas`, 0 beyond |
| label | `classes` | `zyx` | uint8 | the image's class id over its own height x width, 0 beyond |

- z is the order of the member names as strings, not depth: a stack of independent 2D images.
- A one-component (grey) JPEG among the others is given as R = G = B. Only 8 bit JPEGs are read.
- `voxel_size_nm` is None: the files state no pixel size (a JFIF density is a print size).
- `access` is `plane`: a region of a plane costs inflating and decoding that plane's one member.
- The label id covers the whole picture, background included. It is a class of the image, not an outline of the
  object.

## How the archives are read

A tar.gz has no index and cannot be read by range, so the image archive is inflated from its first byte once, at
open, through `io.open` (range requests, cached in 1 MiB blocks, counted against the job's byte cap), up to the
`count`-th match or the archive's end. It is never fetched whole. That pass reads the first 8 KiB of every
matched member for its JPEG frame header, which gives height and width without decoding anything, and keeps a
copy of the inflater's state at every 1 MiB step in which a member starts. `read` re-enters the stream there: a
plane costs its own member and at most 1 MiB of compressed bytes before it, from the block cache.

An image array and its label that name the same archive, `members` and `count` share one pass in a job, and the
table is read once.

The table archive is inflated up to the `.xlsx` member, which is unzipped in memory and parsed with the standard
library's XML reader: `xl/workbook.xml` for the sheets, the shared strings, and the sheet's rows.

## Choosing the params

Every choice can be read from the snippet's own errors; bind step by step and `harness smoke` shows them.

1. **`members`** (needed). Without it the error lists the folders of the archive's first 1000 files with their
   file counts by extension. Use a glob over full member names (`edf_images/*_edf.jpg`; `*` also crosses `/`).
2. **`count`**. The first N matches in archive order; the scan stops there. Needed where the archive is larger
   than the job's byte cap, as here (8.43 GB against 5 GB): without it open ends with `BudgetExceeded`. A glob
   that matches nothing also reads to the archive's end or the cap before it can say so.
3. **`canvas`** (needed). Without it the error states the range and median of the images' heights and widths,
   how many fit 256x256, 512x512, 768x768, 1024x1024 and so on, the tallest and the widest member and the
   smallest canvas that holds them all. An image larger than the canvas raises at open, or is left out with
   **`skip_larger: true`**.
4. **`caption_rows`**. Rows at the bottom of every image that are not given. The snippet does not detect a
   caption: decode a few images, measure it, and state the measurement in the binding. Sizes in the `canvas`
   error are those left after it. An image exactly `caption_rows` high is a caption with no picture and is
   left out (the `canvas` error says how many, with an example); a lower one raises at open.
5. **The table** (with `classes` or `leave_out`; its tar.gz is then the second url):
   - `table`: without it the error lists the files of the table archive.
   - `id_column`, `class_column`: without them the error lists the sheet names and the cells of the sheet's
     first 8 rows. The header row is the first row that holds both names, so title rows above it need no param.
   - `sheet`: only where the table is not the workbook's first sheet.
   - `image_name`: the member's base name with `{id}` where the table's id stands (`{id}_edf.jpg`). An image
     that is not named so, or has no row, raises with the ids its names give beside the table's first ids.
6. **`classes`** makes the array the label. A mapping that lacks a name (`{x: 1}`) raises with every class name
   and its number of images, among the images bound and in the whole table. Ids are 0 to 255; 0 leaves a class
   unlabelled; an empty class cell is 0.
7. **`leave_out`**: class names whose images are no planes at all. Give it to the image array and the label
   alike (the image array then takes the table's url and params too), so both have the same planes.

An image array and its label take the same urls and params, the label with `classes` added.

## Tested on

zenodo-165514-planktonic-foraminifera-atlantic, through `harness smoke` and `harness crop --n 4` on the real
archives (`count: 15562`: 12,178 planes, 1.18 GB fetched in 13 minutes), and against an independent reading of the first 300 MiB of the
image archive (Python's `gzip` and `tarfile`, `imagecodecs.jpeg_decode`) and of the table:

- the first member, `edf_images/IP.307625_obj00001_edf.jpg` (892x640), and the second,
  `edf_images/IP.307625_obj00002_edf.jpg` (488x641), read as planes 0 and 1, equal to their decoded pixels with
  0 beyond them; 40 more planes drawn at random from the first 1200 likewise;
- with the binding's params on those 1200 images: the planes are the images whose class is not `withheld` and
  that fit the canvas (930), 64 planes compared whole and by 6 random regions each (integers, slices, steps) with
  the decoded pixels less the last 160 rows, and the label with the table's class id over the same rectangle;
- the table's 124,230 rows parsed equal to a separate parse of the sheet's XML;
- through the harness's own `io` on zenodo.org, with the binding's params: 32 planes of the first slides equal
  to that independent decoding, pixels and label, and 13 planes drawn through the whole array read with a
  picture in the image's rectangle and 0 beyond it.

What was found in the files:

- Every JPEG is 8 bit, three components, baseline, with a 3 KB ICC profile before its frame header.
- Every image looked at (500, evenly spaced through the first 4,500) ends in a caption block of exactly 160
  rows, white with black text and a scale bar, under the photograph, which has a black frame of 10 pixels and
  black beside it where the caption is wider than the photograph. No image of the 15,562 scanned is narrower
  than 639 pixels for that reason. The binding leaves the 160 rows out (`caption_rows: 160`).
- One image of the 15,562, `edf_images/IP.307643_obj00940_edf.jpg`, is 160x640: the caption alone (91% white).
- The caption of the images looked at reads "1.00 microns per pixel", and its 100 micron scale bar is 100 pixels
  long. That is printed in the pixels, not stated in the file, so the array reports no voxel size.
- The archive's order is the order of the names and of the table's rows, as far as it was scanned: the 15,562nd
  member is the last object of the table's 20th slide.

## Limits

- The archive must be scanned from its start in every job that has no cache of it: about 75 KB per image here,
  so `count: 15562` costs 1.18 GB and 13 minutes from zenodo.org. The whole archive does not fit a 5 GB job; a bound part is always its start.
- A copy of the inflater's state (about 50 KB) is held for every 1 MiB of archive scanned.
- `.xlsx` only: no `.xls`, no formulas evaluated (a formula cell is its stored value), no dates converted. A
  number is the text the file stores for it.
- One class per image, from one column. The table's other columns (here `Certainty`) are not read.
- Label ids are 0 to 255.
- gzip only: a plain `.tar`, a zip, or bzip2/xz compression is refused by its first bytes.
