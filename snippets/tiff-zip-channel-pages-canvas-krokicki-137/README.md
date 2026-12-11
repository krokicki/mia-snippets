# tiff-zip-channel-pages-canvas-krokicki-137

Reads a set of small multi-page TIFF files that **differ in height and width**, members of a zip, as one array:
one file per z plane, the pages of a file as its channels (`zcyx`). It was written for single-cell crops saved
with tifffile as `[pages, height, width]` float64 arrays, one page per measured quantity (2 to 303 pixels high and 3 to 301 wide
in the example), which no snippet could bind without one entry per file.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). A file's pixels sit unchanged in the centre of its plane; the rest of the plane
is 0. Nothing is cropped or resampled, and stored values are returned as they are, NaN included.

It **reads the first image file directory (IFD) of every file at open** (the bytes that state height, width,
dtype and, in tifffile's description, the number of pages; no pixel is read). The sizes are therefore known
before any pixel is read:

- the canvas need not be measured with another tool, or guessed: without `canvas`, or with one that a file does
  not fit, open fails and states the sizes of the whole array and the smallest canvas that holds it;
- a file that does not fit, or has another number of pages or another dtype, is an error at open, not in the
  middle of a crop or stage job;
- a set can be bound as size classes (`skip_larger`, `skip_fitting`), which keeps the planes close to their
  files.

## What it reads

- **URLs.** Each URL names one zip: a plain `<zip url>`, or `<outer zip url>::<inner zip member>` for a zip
  nested in another (an outer member glob is expanded with `io.expand`). Several URLs are concatenated in binding
  order; a zip named twice raises. The file pattern is a param and not a `::<glob>` part of the URL so that the
  URL is the zip: the harness's `fetch` and `stage` fetch every binding URL, and one zip is a few requests where a
  member glob is one request per file (8,649 here, against a host that limits requests). A URL that names a
  member which is not a zip raises with that explanation.
- **Files** (`glob`). Members whose name matches, stored or deflated in the zip, sorted by member name as
  strings. Each must be a TIFF of one series whose pages are grey planes of one size: tifffile axes `QYX`, `IYX`
  or `CYX` (several pages), or `YX` (one page, an array with one channel). uint8/16/32, int8/16/32, float32 and
  float64, either byte order; pages may be compressed. All files of an array must have one number of pages and
  one dtype: open fails otherwise and says how many files have which, naming one of each. A file whose pages the
  file itself calls Z or T (an ImageJ or OME stack), an RGB picture and a file that is not a TIFF raise, naming
  the file and what it is.
- **Pages are channels.** That is this snippet's reading, not something the files state: tifffile calls the
  first axis of such a file `Q` (unnamed). Bind it only where the record or the dataset's documentation says the
  pages of a file are the quantities measured at one pixel, and say so in `reasons`. The order of the channels is
  the order of the pages.
- **A crop 3 or 4 pixels wide** (`samples: pages`). tifffile stores an array whose last axis has 3 or 4 entries
  as *one RGB page* (height = the array's first axis, width = its second, 3 or 4 samples per pixel) unless told
  otherwise, so in a set of `[pages, height, width]` arrays a crop that narrow is a file of another layout: one
  of the example's 8,649 files, `[6, 33, 3]`. Its description states the shape of the array that was saved, and
  tifffile returns that array. Open fails on such a file and names every one with its shape, unless
  `samples: pages` is given: the file is then read as the array that was saved, its first axis as the pages. The
  file alone cannot say whether it was an RGB picture; its number of pages must equal the other files', and an
  RGB file without tifffile's shape description raises.
- **Array.** Axes `zcyx`; `z` and `c` are there for one file and one page too. z is a stack of independent crops
  in name order, not depth. dtype is the files'. `access` is `plane`. Voxel size `None`: the example's files
  state a resolution of 1/1 with no unit, and the snippet reads no pixel size from any file.

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them).

- `glob`: the files of one array, anchored at their folder (`LUMINA_datasets/N*_M*/*.tif`; `*` also crosses
  `/`). Without it, or when it matches nothing, the error lists the zip's folders, each with its number of files
  and its first file; where a zip has more than 30 folders, the deepest are counted into their parents.
- `canvas`: bind without it once. The error states the sizes, for the example's main zip: `the 8649 files are 2
  to 303 pixels high and 3 to 301 wide (height x width; 24 fit 32x32, 2730 fit 64x64, 7950 fit 128x128, 8645
  fit 256x256, 8649 fit 512x512); the tallest is .../Mix6-1-241009-1__cell24_N1_M5.tif (303x182), the widest
  .../NTOM1-4-10-13-14-NLS-8-240618__cell5_N6_M1.tif (203x301); the smallest canvas that holds them all is
  canvas: [303, 301]; each file has 6 pages (the c axis) of float64`. A canvas smaller than the largest file
  gives the same statement and names one file that does not fit.
  - Where that canvas holds every file without most of every plane being fill, give it.
  - Where the sizes spread widely, it makes most planes almost entirely fill, and the harness's content filter
    drops a plane of which one value (the fill) is more than 95%. Bind size classes instead: one array with
    `canvas: [64, 64], skip_larger: true`, the next with `canvas: [128, 128], skip_fitting: [64, 64],
    skip_larger: true`, and so on, each class leaving out what the class before it holds. For the last class
    leave out `canvas` once more: with `skip_fitting` the error states the sizes of the files that are left. An
    array whose canvas is no larger than the crop size is cropped whole, one file and channel per crop.
- `skip_larger`, `skip_fitting`: as above. Say in the binding which array holds the files one leaves out, or
  how many none holds.
- `samples: pages`: when the error asks for it, and only then (it raises when no file of the array is stored as
  one RGB page). Only the array that holds such a file takes it.
- `count`: the number of planes, from a first open (smoke's `shapes`), so a changed zip fails at open instead of
  shifting z.

## What the fill means

- The fill is 0 and is not data. A file may hold 0 too (the example's crops are 0 outside the cell), so it cannot
  be told from data by its value; a file's extent on its plane follows from its height and width only (rows
  `(H - h) // 2` to `+ h`, columns `(W - w) // 2` to `+ w`).
- The harness draws crops anywhere on the canvas, one channel each. A crop that lies entirely on fill is
  constant and the content filter drops it, as it drops one of which more than 95% is one value or more than 5%
  is NaN.
- `harness crop` draws an array in proportion to its crop positions, and a plane no larger than the crop has
  one. An array on a canvas larger than 256x256 therefore gets nearly all crops, however few files it holds.
- The planes are independent crops. z is the order of the member names, and position on the canvas says nothing
  about where a cell lay in the image it was cut from.

## Known limits

- **Open costs the files' part of the zip.** A TIFF's size is in the file only, and a deflated member is read
  from its start, so `open_array` reads the start of every file the glob matches (the first 1024 bytes
  inflated; the whole member where they do not hold a first IFD with tifffile's shape description). `io` reads
  in 1 MiB blocks, so for small files stored one after another that is every block of their part of the zip: all
  1.0 GB of the example's main zip, once per job (blocks are cached; the arrays of one job, and the reads that
  follow, share them). Members closer together than 1 MiB are read in runs of up to 64 MiB, which `io` asks for
  in 8 MiB requests: about 120 requests for the example's main zip, not one per member. With the blocks cached,
  opening the 8,649 files takes about 3 seconds. Where one canvas of a known size is wanted for large TIFFs,
  `tiff-tiles-canvas-glob` opens without reading them (single pages only).
- Each file is inflated and decoded whole when a region meets it; the last one is kept, so the channels and
  patches of one file cost one decoding. A region that lies on the fill reads nothing.
- A deflated inner zip, or a server ignoring Range, is fetched whole at open.
- No labels, and no fill other than 0. A class given by a folder name or a table (`mapping.xlsx`) has no
  representation in the binding format; one array per folder (by `glob`) would keep classes apart, at one
  binding entry per folder and size class.
- The size classes are rectangles given by the binding, each leaving out one smaller rectangle; files no class
  holds are in no array.
- Pages as z planes or time points, RGB pictures, several series, and files of differing page count in one
  array are not read.
- tifffile-written float64 stacks of 6 pages in plain zip URLs with deflated members, and the one file stored
  as an RGB page, are the example's. Stored members, nested zips, a server without Range, big-endian and BigTIFF
  files, files without tifffile's description (read whole at open), compressed pages, single-page files, other
  dtypes and the error paths were exercised on synthetic data only.

## Example

`examples/zenodo-23216802-lumina-flim-cell-barcodes.yaml`: Zenodo record 23216802, single-cell crops of
fluorescence lifetime images for the LUMINA classifier, in `LUMINA_datasets.zip` (1,002,395,866 bytes; 8,649
TIFF files in 56 class folders `LUMINA_datasets/N{nu}_M{mito}/`) and
`LUMINA_pretraining_OMM_240528_delta_261008.zip` (75.7 MB; 967 TIFF files in 7 folders `N0_M{mito}/`).

Measured on all 9,616 files (the record's inspection could read none):

- Every file is a tifffile `shaped` TIFF of float64, uncompressed, deflated in its zip, holding an array `[6,
  height, width]`: 9,615 as six grey pages (tifffile axes `QYX`), and
  `LUMINA_datasets/N5_M2/NLS16-NTOM13-240929-2__cell1_N5_M2.tif`, a crop 33 high and 3 wide, as one RGB page
  (`YXS`, `[6, 33, 3]`).
- Main zip: 2 to 303 pixels high and 3 to 301 wide (medians 65 and 66); 2,730 fit 64x64, 7,950 fit 128x128, 8,645 fit 256x256. Four
  files are larger: 303x182, 283x107, 292x94 and 203x301. Delta zip: 20 to 221 high and 23 to 199 wide; 470 fit 64x64, 949 fit
  128x128, all 967 fit 256x256.
- In the files looked at, pages 0 and 1 hold values from 0 to 1 and are 0 at the same pixels, pages 2 to 4 hold
  ratios from 0 to 1 with NaN at 0.3% to 7% of their pixels, and page 5 holds whole numbers up to several
  hundred: the order in which the LUMINA README lists the six planes (phasor G and S, three spectral intensity
  ratios, intensity). About half the pixels of a crop are 0 (outside the cell).

Bound as six raws, three size classes per zip:

| raw | zip | canvas | files |
|---|---|---|---|
| 0 | main | 64x64 (`skip_larger`, `samples: pages`) | 2,730 |
| 1 | main | 128x128 (`skip_fitting` 64x64, `skip_larger`) | 5,220 |
| 2 | main | 256x256 (`skip_fitting` 128x128, `skip_larger`) | 695 |
| 3 | delta | 64x64 (`skip_larger`) | 470 |
| 4 | delta | 128x128 (`skip_fitting` 64x64, `skip_larger`) | 479 |
| 5 | delta | 256x256 (`skip_fitting` 128x128) | 18 |

The four files larger than 256x256 are in no array: a fourth class on a 303x301 canvas would have 2,208 crop
positions a plane where the others have one, and those four cells would get about half of all crops. A human
should decide whether they are wanted (`canvas: [303, 301], skip_fitting: [256, 256], count: 4`).

Tested from `zenodo.org`: both zips were read whole through the snippet (1.08 GB; Zenodo answered most requests
with 429 during the test and `io` waited them out, so the 75.7 MB delta zip took 259 s to open). 341 planes, every
29th of each raw, the last of each and the RGB-page file (plane 2050 of raw 0), were compared with a separate
decoding of the same members (`zipfile` and `tifffile.imread`): every plane holds its file's six pages at the
stated place and 0 elsewhere, NaN where the file has NaN (201,684 values in those planes), and each file's height
and width put it in the class of its raw. `harness smoke` passes (6 warnings: dtype float64 is not the record's
`unknown`), and `harness crop --n 4` made 4 of 4 crops (0 draws rejected for content, 9 for overlap: the draws
of one plane are the same whole plane), all four from raw 1, which holds 54% of the binding's planes.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
