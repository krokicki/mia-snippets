# tiff-sem-numbered-points-csv-glob-i490

Reads a set of **single-image TIFFs**, one file per z plane, and, as its label form, the **headerless point
tables written for them**: text, one point per line as `number,x,y`. Written for figshare 22126238 (nanosized
bioparticles on a Gires-Tournois biosensor), whose zip holds per image an SEM micrograph `SEM/<name>.tif` and a
table `Annotation/<name>.csv` of the particle centres:

```
1,716,467            number, x, y: no header line, CRLF
2,760,458            x and y are whole numbers or end in .5
...
38,643,601
GT,38                the table's own count of its points (2,080 of the 2,197 tables have this line)
```

The first field is the point's number, not a coordinate. The label is a points table, not a mask: it says where
each particle's centre is, not which pixels the particle covers.

Urls are zip members (`<zip url>::<member>`), plain URLs, or globs (`<zip url>::<glob>` over a zip's members,
`<dir url>/::<glob>` over an HTTP directory index; `fnmatch` syntax, `*` also crosses `/`). Each glob stands for
its matches sorted by name; the urls are kept in binding order.

## Image form: `urls: [<TIFFs or globs>]`

- **What is read.** The file's one series, which must be one page with axes `YX` or `YXS`. A stack, several
  series or planar samples raise at open (first file) or at read, with what the file has.
- **The data bar is not read.** These files are written by an FEI / Thermo Fisher SEM (a Verios 5 UC): the page
  is 1536 x 1094, and the microscope's header (TIFF tag 34682, `FEI_HELIOS`; 34680 is read alike) says under
  `[Image]` that the scan is `ResolutionX` 1536 by `ResolutionY` 1024. Rows 1024 to 1093 are the bar the
  microscope draws under the image (magnification, detector, scale bar, logo). When the header gives the page's
  width and no more rows than the page has, the array is the scan's rows only; `databar: keep` gives the whole
  page. A TIFF without the header, or whose header does not fit its page (an image resized later), is its whole
  page.
- **Array.** `zcyx` for colour files (the samples of an RGB page are `c` 0..2 = R, G, B), `zyx` for grey ones;
  z is the file, also when there is only one. Values and dtype are the file's own, nothing is rescaled. In
  these files the three samples are equal inside the scan (they differ only in the bar's coloured logo).
- **One shape and dtype per array.** `open_array` reads the first file's header only. A file whose shape or
  dtype differs from the first raises when it is read, naming the file; bind such files as a second array.
- **`tables`** (optional): the label array's urls. The array is then only the images that have a table, in
  their order: the planes the label array has with `no_table: leave_out`. `pair_by` goes with it.
- **Region reads.** Of a page stored in strips with its samples together (here: uncompressed, 1 row per strip)
  only the strips of the rows asked for are read. A tiled page is decoded whole.
- **Access** is `plane`: a region costs its file. A stored member or a plain file is read by range; a deflated
  member (all of this zip's TIFFs, 5.06 MB each, 1 to 2 MB deflated) is staged whole with `io.fetch`.
- **Voxel size.** The header's `[Scan] PixelWidth` and `PixelHeight` (metres) are the pixel size, and they
  differ from file to file inside one folder, since the magnification was chosen per image (seen: 1.349, 2.698,
  4.497 and 6.745 nm). One array states one voxel size, so an array of **one** file states its file's
  (`{"y", "x"}` in nm) and an array of several files states `None`. Nothing in the zip says which files share a
  magnification without reading each TIFF's header.

## Label form: `urls: [<tables or globs>]`, `params.images`

- **Planes.** The images `params.images` names that have a table, in that order. Give `images` the urls of the
  image array exactly as its binding lists them, and plane k of the label is the annotation of plane k of that
  array. Each plane is on the grid of its own TIFF, read from that TIFF's header (no pixel is decoded), without
  the data bar as above (`databar` must be the same on both arrays); all images must have the first one's
  height and width.
- **Which table is whose** (`pair_by`). `name` (default): the table with the image's file name, folders and
  extensions aside (`Annotation/1/1_001.csv` is of `SEM/1/1_001.tif`). `numbers`: the table whose name's whole
  numbers, leading zeros aside, end with the numbers of the image's name: `200_1_007.csv` (200, 1, 7) is of
  `1_7.tif` (1, 7); of two fitting images the one with more numbers. Two images of one name or number
  sequence, a table that fits no image, and two tables for one image raise at open: nothing is paired by
  position.
- **An image without a table** raises at open (`no_table: error`, the default), listing such images.
  `leave_out` drops it from the label's planes, and the image array, given the tables as `params.tables`,
  drops the same ones. There is no empty plane for it: in this dataset the images without a table are not
  images without particles (see below).
- **Table.** Text, one point per line, the fields separated by commas: the point's number (a whole number from
  1, on one line only), x, y. A line `GT,<count>` is the table's count of its points; a count that is not the
  number of point lines raises. Blank lines are skipped. There is no header line, so any other line raises with
  its text rather than being skipped. Binary data (a TIFF among the urls) raises.
- **Placement.** A point at `(x, y)` marks pixel `(row, column) = (floor(y), floor(x))`: x runs right and y down
  from the upper left corner, and pixel `(i, j)` covers x in `[j, j + 1)` and y in `[i, i + 1)`. A point outside
  the image raises at read with the count and the first such point: the table is then not in this image's
  pixels.
- **Values.** `uint32`: the pixel holding a point is the point's number, the table's first field; every other
  pixel is 0. Numbers start again in every plane. 0 is "no point here", not background. Two points in one
  pixel: the later line is kept.
- **`radius`** (default 0) also marks every pixel whose centre is within that many pixels of a point's pixel (a
  disc), for a consumer that needs more than one pixel per point; a pixel in reach of several points takes
  the nearest. The tables state no size, so a disc is a drawing aid, not the particle's extent.

## Choosing the params

None needs another tool. `images` is the image array's `urls`. Leave the others out first: the error at open
names what does not fit, and the choice is made from it.

- Tables and images named differently: the error lists names of both (`tables ['200_1_001', ...], images
  ['1_1', '1_10', ...]`); if the numbers agree, set `pair_by: numbers` (on the image array too, when it has
  `tables`).
- Images without a table: the error lists them. Set `no_table: leave_out` on the label and `tables: <the
  label's urls>` on the image array, or list only the images that have a table.
- `databar`: leave out. `keep` is for a consumer that wants the page as stored; a point on the bar's rows then
  no longer raises.
- `radius` is a rendering choice.

## Known limits

- Pairing is by file name only; the tables do not name their image.
- Whether x and y count from 0 or from 1 is not stated anywhere in the zip, and one pixel does not show on
  particles 20 to 200 pixels across. Coordinates are taken as they are (`floor`), which puts `716` in column
  716 and `820.5` in column 820.
- Three tables of this dataset repeat points (`1_030.csv`: its first 5 points again as numbers 7 to 11;
  `2_034.csv`: its first 20 again as 26 to 45; `5_247.csv`: number 52 again as 53). Such a pixel holds the later
  number, so the plane has fewer marked pixels than the table has lines.
- An array of several files has no voxel size (above), and shape and dtype are checked against the first file
  when a plane is read, not at open.
- The label form reads each image's header to size its plane. For a deflated zip member that stages the whole
  member; in a binding that also binds the images as raw it is a cache hit.
- A table is parsed whole in memory. Quoted fields, other separators and tables with a header line are not read.
- Grey, tiled and compressed TIFFs, TIFFs without the FEI header, stored members and plain URLs were run on
  synthetic files over a local range server, not on real data.

## Tested on

`figshare-22126238-gt-biosensor-nanoparticles-om-sem` (examples/): `Data available.zip`, 3.7 GB, 6,777 members,
TIFFs and tables deflated. The binding has the four sets as four arrays with their labels.

- **Listing.** `Transfer learning/50 nm particles`: 120 TIFFs and 120 tables of the same names
  (`50_1_003.tif`, `50_1_003.csv`). `200 nm` (251 and 251) and `300 nm` (230 and 230): the TIFFs are named
  `1_<n>.tif` without leading zeros and the tables `200_1_<nnn>.csv` / `300_1_<nnn>.csv`, so the record's "same
  file stem" does not hold there, and the two sort differently (`1_1, 1_10, 1_100` against `001, 002, 003`);
  `pair_by: numbers` pairs every table with one image. `Main DL model/100 nm particles`: 1,614 TIFFs in
  `SEM/1..8/` and 1,596 tables in `Annotation/1..8/`, names equal and unique across the eight folders.
- **The 18 images without a table** (`1_037`, `1_038`, `4_115`, `5_001`, `5_162`, `5_223`, `6_110`, `7_044`,
  `7_115`, `7_132`, `7_170`, `7_171`, `8_001`, `8_002`, `8_043`, `8_123`, `8_126`, `8_209`): `Dataset
  indexing.xlsx` classes 17 of them as multi-layer with more than 3 particles (`5-001` has no row). They are
  piles that were not counted, not empty images, so they are left out of both arrays.
- **All 2,197 tables** were read: 60,212 points, 1 to 525 per table; CRLF lines; every line `number,x,y` with
  the numbers 1..n in order; `GT,<count>` last in 2,080 tables and equal to the number of points in each, absent
  in 117; coordinates whole or ending in .5; x 0 to 1535.5, y 0 to 1022.5, so every point is inside the
  1536 x 1024 scan and none on the bar.
- **Images.** Six TIFFs looked at whole (`50_1_003`, `1_1` and `1_10` of 200 nm, `1_7` of 300 nm, `1_001` and
  `1_037` of the main set): one page, RGB uint8, 1536 x 1094, uncompressed, 1 row per strip, FEI header with
  scan 1536 x 1024; R = G = B in rows 0 to 1023; rows 1024 on are the bar. Plane 0 of the 50 nm array
  (`50_1_003.tif`) equals tifffile's decode of rows 0 to 1023, whole and on a 256 x 256 region; with `databar:
  keep` the whole page.
- **Points on particles.** On 18 planes of the four arrays (first, last and middle ones) the label's marked
  pixels are exactly the table's `(floor(y), floor(x))` with its numbers, and the image is brighter at the
  points (box mean 9 x 9: 87 to 164) than over the frame (59 to 127). On `50_1_003`, `1_1` (200 nm) and `1_7`
  (300 nm) the same score falls with x or y mirrored, x and y exchanged, or the points moved 40 px. Drawn on
  the images, `50_1_003.csv` (38 points), `200_1_001.csv` on `1_1.tif` (11), `300_1_007.csv` on `1_7.tif` (10)
  and `300_1_217.csv` on `1_217.tif` (49) put one point at the centre of each sphere.
- **Harness.** `smoke` ok (7,790,370 bytes; warnings only: the record gives the labels dtype float64, the
  table's). `crop --n 4` made 4 crops (10,935,997 bytes), two placed on an annotation with 7 and 11 points in
  the box, and `preview` drew them; a point is one pixel there, easy to miss. `verify` passed all but "crop.json
  has no licence": the record block of the issue, which is all the test had, carries none.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
