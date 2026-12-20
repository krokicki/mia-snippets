# tiff-time-series-localization-csv-points-i1206

A TIFF time series as **one array with its t axis** (SPEC §2), and the localization table made on it as a points
label on the same frames. Written for the simulated training sets of ZeroCostDL4Mic's Deep-STORM
(`zenodo-3959089-zerocostdl4mic-deepstorm-smlm`), whose record is 2D+t.

What an entry is depends on its urls:

| urls | array |
|---|---|
| one TIFF | the file's first series, every axis kept: `tyx`, `tcyx`, `tzcyx`, … in the file's dtype |
| a table and its TIFF movie | `tyx` `uint32`: the table's emitters as points on the movie's frames |

## One url: the series

The TIFF (a zip member `<zip>::<member>` or a plain URL) is read with tifffile; its first series is the array.
tifffile's axes map T → t, Z/Q/I → z, C/S → c, Y, X, and axes of size 1 other than y and x are dropped. So a TYX
file is `tyx`, TCYX `tcyx`, TZCYX `tzcyx`, and a file without time is what it is (`zyx`, `yx`).

**The order of the frames is the file's**: frame i is index i of the series' time axis, which is the order of the
pages in the file (for a hyperstack, the order ImageJ or OME metadata gives the pages). Nothing is sorted by name.
A read takes one frame (`t` is an index; a region without it, or with a range, raises).

It reads what `tiff-zip-member-timepoint-dtype-i1147` reads, with the same code for pages, and supersedes it: that
snippet presents one time point (`params.t`), which a reader of a record with time no longer does. There is no
`t` param here.

- `axes`: for a file whose own axes are wrong or unnamed. **A time-lapse saved as a plain multi-page TIFF** has
  tifffile axes `IYX` or `QYX` (a tifffile "shaped" description `{"shape": [20, 64, 64]}`), which name no time
  axis and are read as `zyx`. Where the record or the dataset's documents say the pages are frames, set
  `axes: tyx`. One letter of `tczyx` per axis of the series after the size-1 axes are dropped; a wrong length
  raises with the file's axes and shape.
- `channel`: one channel of a file with a c axis; the array then has no c. Out of range raises with the range.
- `dtype`: `uint8`, `uint16` or `uint32` for a file that holds whole, non-negative numbers in another type (a
  float32 label movie). Every read checks the rows it takes; a value the conversion would change raises with the
  values' range and the smallest type that holds them.
- `voxel_size_nm` is what OME or ImageJ metadata state, else `None`. A plain TIFF's baseline resolution tags are
  not taken as a voxel size (files written without a scale carry 1 or 72 there).
- `access` is `plane` for a file read by range (of an uncompressed page only the rows a read covers are read, of a
  page compressed in strips only the strips that hold them, and no page of another frame) and `file` for a
  deflated zip member, which is fetched whole.

## Two urls: a localization table on its movie

The urls are the table and the TIFF movie it was made on, in either order: the TIFF is the one that starts with
a TIFF magic number. The table is comma-separated text (UTF-8) whose first line names the columns, among them
`frame`, `x [nm]` and `y [nm]` (names compared without case; the unit may also be `um` or `µm`, the same for
both). Other columns are not read. The tested header is

```
,frame,x [nm],y [nm],Photon #,Sigma [nm]
1,1.0,1.1711981296116392,7886.335552635824,4276.487172699849,162.8716209463961
```

The array is `tyx` of the movie's shape, `uint32`, 0 where no emitter is:

- **Frames.** Label frame i is the rows whose `frame` is i + 1: the column counts from 1 (it is written as a
  float, `1.0`). Open checks that every frame is a whole number and that the frames span exactly 1..T, T being the
  movie's frames; a table numbered from 0, or one whose frames end before or after the movie's, is refused with
  both ranges. The movie's frame order is the series' (above), so label frame i is raw frame i.
- **Positions.** A row marks column `floor(x / pixel_size_nm)`, row `floor(y / pixel_size_nm)`: x and y are
  lengths from the top left corner of the frame, and pixel k covers `[k, k + 1) * pixel_size_nm`. A row that
  falls outside the frame is refused with the columns and rows the table spans.
- **Ids.** A marked pixel has the number of its row among the table's rows, from 1 (empty lines not counted). In
  the tested tables that is the value of the unnamed first column. The table has no track id: the same molecule
  in two frames is two rows and two ids.
- **Several emitters on one pixel.** The pixel has the id of the first of them in the table; the others are not
  shown. In the tested tables that hides 528 of 9,122 rows (BIN10, 508 pixels) and 191 of 5,880 (BIN4, 188
  pixels).
- Every row is marked, whatever its `Photon #` (24 rows of the BIN10 table have a photon number below 0).

Params:

- `pixel_size_nm`, required with a table: the size of one movie pixel in nm. Take it from the record's
  `voxel_size_nm` or from the dataset's parameter table (`Pixel size (nm)`). Without it open raises with the
  spans of x and y, the frame's size, the smallest pixel at which every row fits the frame, and what the movie's
  TIFF resolution tags say, so it can be chosen from that error:

  ```
  …SimulatedDataset.csv: params.pixel_size_nm, the size of one movie pixel in nm, is required to place the
  table's rows (column floor(x / pixel_size_nm), row floor(y / pixel_size_nm)), got None. x spans
  1.1712..10238.7 nm and y 0.482603..10239.9 nm; a frame of the movie is 64 columns by 64 rows, so the rows fit
  the frame from a pixel of 159.998 nm on; the movie: its TIFF resolution tags say a pixel is x 160 nm, y 160 nm.
  ```
- `axes`, as on the raw of the movie. The movie has to open as `tyx` (or `yx`, one frame); a movie with planes or
  channels is refused, and so is one whose pages are read as z: the error says to set `axes: tyx`.
- `channel` and `dtype` are refused with a table.

Of the movie only the header is read (a deflated zip member is fetched whole to reach it). The table is read and
checked when the array is opened; a read builds one frame from it.

## Measured on the tested files

`DeepSTORM dataset_v1.zip` of Zenodo 3959089, `BIN10 - Training dataset/` and `BIN4 - Training dataset/`:

| | SimulatedDataset.tif | SimulatedDataset.csv |
|---|---|---|
| BIN10 | 20 pages 64 × 64 int32, uncompressed, tifffile `IYX`, values 18,495..125,990 | 9,122 rows, frame 1.0..20.0 (313..639 a frame) |
| BIN4 | 20 pages 64 × 64 uint16, uncompressed, tifffile shaped `QYX`, values 6,131..56,330 | 5,880 rows, frame 1.0..20.0 (294 a frame) |

All four are deflated zip members, so they are fetched whole (`access: file` for the raws): 1.3 MB fetched for
1.7 MB of files.

The convention was checked on the pixels of both stacks, not taken from the header. The image the table predicts
(for each row a Gaussian of its `Sigma [nm]` and `Photon #` at x, y) was compared with the stack:

| placing | BIN10 | BIN4 |
|---|---|---|
| column floor(x / 160), row floor(y / 160), frame = page + 1 | r = 0.979 | r = 0.971 |
| pixel centres at k · 160 (rounding instead of floor) | 0.835 | 0.819 |
| x and y swapped | 0.047 | 0.041 |
| y counted from the bottom | 0.074 | 0.014 |
| frame = page (one off), frame = page + 2 | −0.007, −0.005 | −0.005, −0.009 |

Per frame r is 0.971..0.983 (BIN10) and 0.967..0.974 (BIN4), and the fit is raw ≈ 15.1 ADC per predicted photon
plus the offset, the 16 ADC/photon of the parameter tables.

## Limits

- A whole deflated member is fetched to read it. The experimental stacks of the same zip
  (`BIN4_glia_actin_2D.tif`, `BIN10_glia_actin_2D.tif`: 2.4 GB and 1.0 GB deflated, no ground truth) were not
  opened; binding them means fetching each whole.
- The table's frames must span the movie's: a table that leaves the last frames of its movie empty is refused,
  since the files then do not say which frames its rows are.
- Sub-pixel positions, photon numbers and sigmas are not in the label; a point is one pixel.
- Only the TIFF's first series is read.
