# napari-points-csv-tiff-nested-zip-i815

A label only. Reads the points of **one napari points table** (a CSV with a header) and marks them on the grid of
the **TIFF stack they annotate**, where the table and the TIFF are **members of a zip nested in another zip**, as a
`zyx` label of the stack's shape. Written for issue 815 (Zenodo 14138806, nuclei centroids in light-sheet patches
of spheroids), whose raw is read by `tiff-nested-zip-member-krokicki-241` and whose tables no snippet read:

```
dataset_upload.zip (Zenodo, 18.7 GB)
  dataset_upload/SH-SY5Y/test.zip                      84 MB, deflated in the outer zip; 120 files, 36 of them real
    test/patches/sample_01/patch_0006.tif              18 patches: ImageJ hyperstack, zyx 46 x 256 x 256 float32
    test/points_csv/sample_01/patch_0006.csv           18 tables, 44 to 273 points each, 2430 in all
    test/patches/sample_01/._patch_0006.tif            AppleDouble copies beside the files ...
    __MACOSX/test/patches/sample_01/._patch_0006.tif   ... and under __MACOSX/: 84 in all, not tables or TIFFs
  dataset_upload/SH-SY5Y/train.zip                     129 MB: 30 patches and 30 tables, laid out the same way
  dataset_upload/LN18-RED/pretrain/points_csv.zip      3.5 MB: 4743 tables (points_csv/sample_NN/patch_NNNN.csv)
  dataset_upload/LN18-RED/pretrain/patches/sample_NN.zip   their patches, six zips of 2.0 to 3.9 GB
```

A table holds positions, not voxels: it says where a nucleus's centroid was annotated, not which voxels the nucleus
covers.

## Urls

**Exactly one table and exactly one TIFF**, in either order. The grid is the url that ends in `.tif` or `.tiff`;
the other url is the table. Each is written with two `::`:

```
<outer zip url>::<inner zip member>::<member of the inner zip>
https://zenodo.org/api/records/14138806/files/dataset_upload.zip/content::dataset_upload/SH-SY5Y/test.zip::test/points_csv/sample_01/patch_0006.csv
https://zenodo.org/api/records/14138806/files/dataset_upload.zip/content::dataset_upload/SH-SY5Y/test.zip::test/patches/sample_01/patch_0006.tif
```

Bind the TIFF the paired raw entry reads (`tiff-nested-zip-member-krokicki-241` with the same inner zip as its url
and the same member as its `member`), so the label has the raw's grid. No globs: one table annotates one stack.

- `io` does not read a member of a member, so the snippet opens the inner zip `<outer zip url>::<inner zip member>`
  itself: by range where the outer zip stores it, **staged whole with `io.fetch`** where it is deflated there (all
  inner zips of this dataset are). That is the file the raw entry stages, so a label beside its raw costs no
  further bytes; alone it costs the inner zip (84,380,282 bytes for `test.zip`).
- The table and the TIFF may be in **different inner zips** (LN18-RED keeps the tables in `points_csv.zip` and the
  patches in `patches/sample_NN.zip`). A member of a plain zip (`<zip url>::<member>`) and a plain url are read
  too, through `io`.
- **The grid** is the TIFF's header: the shape of tifffile's series 0 and what the file says of its voxel size.
  No pixel is decoded. A member of a nested zip is inflated whole to reach the header (a patch is 2.6 to
  5.3 MB, its pages already deflated; one over 1 GiB is refused).
- **AppleDouble copies** (`__MACOSX/…`, `._<name>`) carry the names and extensions of the real files; a url that
  names one is refused with the name to bind instead.
- **Finding the names.** No tool lists a zip inside a zip. A url that stops at the inner zip
  (`<outer zip url>::<inner zip member>`), or names a member the inner zip does not hold, raises an error that
  lists the zip's folders, each with its file counts by extension and its first names (AppleDouble copies left out
  and counted). An inner zip the outer one does not hold raises with the outer zip's files.

## The table

Comma-separated text whose first line names the columns, as napari saves a points layer:

```
index,axis-0,axis-1,axis-2
0.0,43.0,69.73703067216599,160.86481413312237
```

**Columns are placed by name.** Read are `axis-0`, `axis-1`, `axis-2`; `index` and any other column are not. A
BOM, CRLF line ends (the SH-SY5Y tables) or LF (the LN18-RED ones), quoted cells and blank lines are accepted.
Every line after the first must have as many cells as the first names columns and three finite coordinates;
anything else raises an error that names the line. A table without a header, or whose header lacks one of the
three axis columns, raises an error that lists the columns it has; a table with an `axis-3` is refused.

**A table with a header and no points is an all-background label**, not an error: 3 of the 30 tables of
`train.zip` and 1357 of the 4743 of `points_csv.zip` are like that.

## Where a point goes

`axis-0`, `axis-1`, `axis-2` are **z, y, x in voxels of the patch the table annotates**. They are napari data
coordinates, where a whole number is the centre of a voxel, so a point marks the voxel whose centre is nearest:

```
index = floor(coordinate + 0.5)          69.737… -> 70, 160.864… -> 161, 43.0 -> 43
```

Measured on the pixels of all 18 patches of `test.zip` (2430 points), on the raw averaged over a 3 × 7 × 7 voxel
box:

| where | box mean of the raw |
|---|---|
| the 2430 marked voxels | median 0.563 (10th percentile 0.408) |
| 9000 random voxels (500 a patch) | median 0.259, 90th percentile 0.525 |
| the marks with y and x exchanged (`axis-0, axis-2, axis-1`) | median 0.332 |

All but one of the 2430 marks lie in a box brighter than the median random one, with y and x exchanged the same
points read little more than background, and read as x, y, z 84 % of them fall outside the grid: the order is
z, y, x.

**Round or floor is not decided by the pixels.** In the SH-SY5Y tables (manual annotations) z is a whole number
on every row and y and x on none, so the two rules differ by at most one voxel in y and x, 0.36 µm, on nuclei tens
of voxels across: the box mean at the marks is 0.563 rounded and 0.561 floored, and a brightness centroid taken
around a mark follows the window it is taken in (0.02 to 0.04 voxels from the coordinate with the window about the
rounded voxel, 0.47 with it about the floored one). The rule is napari's convention for the coordinates it saves.
In the LN18-RED tables (centroids of a seeded watershed) every coordinate is a whole number and the rules agree.

## The array

- **Axes** `zyx`, shape the stack's z, y, x sizes (46 × 256 × 256): tifffile's series 0 without its axes of size 1
  other than y and x, a plain multi-page TIFF's pages being z, as `tiff-nested-zip-member-krokicki-241` presents
  the same file. A channel axis of the TIFF is not the label's. A TIFF without a z, y and x axis (a single plane,
  a time series) is refused with the axes and shape tifffile reads.
- **Values.** 0 for background; a marked voxel holds its point's **1-based row number** among the table's points
  (the `index` column + 1 in the tested tables, though that column is not read): an instance label with one id per
  point. Background means "no annotated centroid here", not "no nucleus".
- **dtype** `uint16` (`uint32` past 65,535 points).
- **Voxel size**: OME `PhysicalSize*`, or ImageJ `unit` with the resolution tags and `spacing`, else `None`. The
  tested patches state none (so does the raw snippet for them).
- **Access** `plane`: a plane costs no bytes once the table is read, so the harness can search a whole plane for a
  point. `read` paints the region it is asked for and keeps nothing but the points.

## What is refused

- **A point outside the grid** is refused, not dropped and not clipped: the error counts them, names the first
  with its line, and gives the range the grid covers beside that of the table. A coordinate from −0.5 up to (not
  including) size − 0.5 is inside. It means the table annotates another stack, or its columns are not z, y, x.
- **Two points in one voxel**: one row number would be lost. The error names both lines.

Neither occurs in the 4791 tables looked at (18 test, 30 train, 4743 LN18-RED; 386,570 points).

## Params

None. Nothing has to be chosen but the two urls, and the errors above list what a zip offers for them.

## Binding a set of patches

One raw entry and one label entry per patch, the label's `pairs_with` naming its raw; crops are drawn across the
entries. The snippet takes no glob on purpose: a patch is a stack of its own (the patches were cut with a stride
of 40 × 224 × 224 from patches of 46 × 256 × 256, so they overlap in the source image), and joining them along z
would make an array whose neighbouring planes are not neighbours.

## Known limits

- One table and one stack per entry.
- Only comma-separated tables with the napari column names `axis-0`, `axis-1`, `axis-2`; a 2-D points table
  (`axis-0`, `axis-1` alone) is refused, and so is a class or any other column as the painted value.
- A zip in a zip in a zip is not read. A deflated inner zip is staged whole, which for the LN18-RED patch zips is
  2.0 to 3.9 GB each; those were not staged here, so the LN18-RED tables were parsed (all 4743, coordinates within
  z 1 to 45, y 4 to 251, x 3 to 251) but not opened on their own TIFFs.
- The table is read whole at every open (2 to 13 kB here); one over 64 MiB is refused.
- A coordinate exactly between two voxel centres goes up.

## Tested on

`zenodo-14138806-spheroid-lsfm-nuclei-centroids`: `harness smoke` on the example binding is ok (raw zyx
46 × 256 × 256 float32, label zyx 46 × 256 × 256 `uint16`), and `harness crop --n 4` writes four crops, two placed
on annotation and two at random. All 18 tables of `test.zip` and all 30 of `train.zip` open on the TIFF of their own name and paint as
many voxels as they have rows (5365 in all), each row number at the voxel its coordinates round to. Regions read
(single planes, boxes, steps, single voxels) equal the same slices of the whole array. An empty LN18-RED table
opens as an all-background label, and a table opens on a TIFF of another inner zip.
