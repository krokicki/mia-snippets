# tiff-appended-pages-time-series-zip-member-dtype-i1560

Reads **one plain multi-page grey TIFF whose pages are the frames of a time-lapse** (a zip member,
`<zip url>::<member>`, or a plain URL) and presents it whole as **one array with a t axis**: `tyx`,
`(pages, ny, nx)`, frame `i` = the file's `i`-th page. With `dtype` a float file of whole numbers (a mask of
track ids) is an unsigned integer array of the same numbers.

Written for `zenodo-2601562-prostate-qpi-cell-death`: three stored zips on zenodo.org
(`QPI_annotated_timelapse_{LNCaP,PNT1A,DU145}.zip`, 17 to 27 GB), each with 21 fields of view as
`QPI_<line>_<treatment>_<fov>.tif` (quantitative phase, float32, 0.6 to 0.8 GB) and
`mask_<line>_<treatment>_<fov>.tif` (the tracked cells' ids as float32, about 11 MB).

## The files, and why they are taken whole

Both kinds are classic little-endian TIFFs written a page at a time (Software tag `MATLAB`: `imwrite` with
`WriteMode` `append`). Measured on `mask_LNCaP_bp_3.tif` (439 pages) and `QPI_LNCaP_bp_3.tif`:

- a page is 600 x 600 float32 in 38 LZW strips of 16 rows, no predictor;
- **the page's IFD comes after its strips**, followed by its strip byte counts, strip offsets and the Software
  string (462 bytes in all), and then the next page's strips. The IFDs so lie between the pages from one end
  of the file to the other;
- no ImageJ, OME or shaped description: nothing in the file states how many pages there are. The only way to
  know is to follow the chain, IFD to IFD, to the one that names no next IFD.

A reader that opens such a file by range and lets tifffile follow the chain needs one request per page, each
for a 1 MiB block that holds 462 bytes of directory. For `QPI_LNCaP_bp_3.tif` (764 MB, an IFD about every
1.74 MB) that is 439 requests and 439 of the file's 729 blocks before the first pixel, again in every job
(blocks are kept per job), against 92 requests of 8 MiB for the whole file, kept in the dataset cache. In the
mask (an IFD every 26 kB) every block holds IFDs, so the walk reads all of it anyway. Zenodo answered most
requests with 429 while this was written (between 4 and 20 range requests a minute got through), which makes
the number of requests the cost that counts. And a walk that ends early is silent: `tiff-zip-member-timepoint-dtype-i1147` opened `QPI_LNCaP_bp_3.tif` as 36
frames (`corrupted tag list of page 37 ... FileNotFoundError` on tifffile's log) where the file and its mask
have 439.

So this snippet **stages the file whole, once** (`io.fetch`; `access` is `file`) and then:

1. follows the IFD chain itself, classic or BigTIFF, either byte order, to its end. It raises, and presents
   nothing, when an IFD does not lie within the file, when the chain comes back on itself, when a page differs
   from page 0 in width, height, bits per sample, sample format, samples per pixel, compression or subfile
   type (the message names the page and the difference), or when tifffile counts another number of pages than
   the chain has. The number of frames is the number of IFDs;
2. reads, for a region, the strips that hold the rows asked for, of the one frame named, and decodes only
   those (16 rows a strip here). A page that is tiled or not in strips of whole rows is decoded whole.

## Time

- **Whether the pages are frames comes from the record**, not from the file, which does not say what its
  pages are (tifffile axes `IYX`): dimensionality `2D+t`, arrays described as time-lapse stacks. Binding this
  snippet is the statement that they are; there is no param for it. A stack whose pages are planes or
  channels is not for this snippet.
- **The order of the frames is the page index in the file**: frame `i` is the `i`-th IFD of the chain, the
  order in which the pages were appended. Nothing is sorted and no name is read for it.
- **Label frame `i` is raw frame `i`** where `mask_<x>.tif` and `QPI_<x>.tif` are the mask and the phase
  stack of one field, each with one page per time point in the same order (the record: `mask_<x>.tif` pairs
  with `QPI_<x>.tif`, same grid). The file cannot show that, so the binding pairs them by name
  (`pairs_with`), and the harness refuses a label whose number of frames differs from its raw's.
- A file of one page is a series of one frame, `tyx (1, ny, nx)`.

## Binding

- **One url per array**, the member named in full: each field is a series of its own with its own number of
  frames (shapes vary between fields), so each `QPI_*.tif` is its own raw and each `mask_*.tif` its own label,
  `pairs_with` the raw of the same `<line>_<treatment>_<fov>`.
- Several urls, or a glob (`<zip>::QPI_LNCaP_*.tif`), raise with every file they stand for, from the zip's
  directory alone: that list is what to bind, one entry each.
- A member the zip does not hold raises with the zip's TIFF members by name pattern, every number written
  as `#`, with the count of each pattern and one name in full.
- What a bound file costs: the file, once (smoke of the example: 775,528,470 bytes, 5.5 minutes). A field of
  this record is 0.6 to 0.8 GB of raw and about 11 MB of mask; all 63 fields are the record's 64 GB, so a
  binding names the fields it wants crops from.

### `dtype`

`uint8`, `uint16` or `uint32`: the array has this type and the numbers the file holds.

- **Needed for a label stored as floats** (a label array is of an integer type); these masks are float32
  holding whole track ids. Leave it out for the raw, which stays float32.
- **How it is chosen**: the smallest type that holds the largest value the record gives for the mask
  (`value_range` 0 to 16: `uint8`). The record's range is of one field; if another field has a larger id, the
  read that meets it raises with the frame, the range of the values and the smallest type that holds them
  (`... values from 0.0 to 300.0 ..., the smallest of uint8, uint16, uint32 that holds them is uint16`), and
  that is the value to set.
- **No value is changed.** Every value of the strips a read decodes is compared with its converted value; one
  that is not whole, is negative, NaN or infinite, or does not fit raises. Nothing is rounded, clipped or
  wrapped.
- Any other value of `dtype` raises with the three choices and what the file has (pages, size, sample type,
  compression).

No param needs `harness describe`: the member names come from this snippet's own errors and the record's
`path_pattern`s, `dtype` from the record's value range and the read's error.

## What it does not read

- **Colour (multi-sample) pages**, and pages of several sizes or types (a pyramid, a thumbnail page): raises
  with the page and what differs. A palette page is read as the indices it stores.
- **Files that state a layout in which a page is not a frame**: an ImageJ hyperstack with channels or slices,
  an OME-TIFF, a shaped file of more axes. Raises with tifffile's series (kind, axes, shape, dtype). An ImageJ
  or shaped file that states frames only (`TYX`) is read: its pages are its frames.
- **No voxel size**: these files have no resolution tags, and a plain TIFF's are a print size. The record
  gives none either.
- **No by-range reading.** A file is always staged whole, also one whose IFDs would lie together; a movie of
  uncompressed pages with a stated layout is better served by `tiff-zip-member-time-series-i1231` or
  `tiff-zip-member-movie-or-page-lazy-i1549`, which read rows by range. A file too large for the job's byte
  cap fails at open with `BudgetExceeded`.
- One time point of a series, or the frames as z: never. It supersedes
  `tiff-zip-member-timepoint-dtype-i1147`, which presented one time point of such a file.

## Tested on

`examples/zenodo-2601562-prostate-qpi-cell-death.yaml`: `QPI_LNCaP_bp_3.tif` as raw and `mask_LNCaP_bp_3.tif`
as its label with `dtype: uint8`.
