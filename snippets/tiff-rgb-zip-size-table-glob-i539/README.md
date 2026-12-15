# tiff-rgb-zip-size-table-glob-i539

Reads a set of **true-colour TIFF files**, one picture per file, that are deflated members of a large zip, as one
array: one file per z plane, the colour samples kept as a `c` axis (`zcyx`, uint8, c = red, green, blue). It is
for sets whose files are of **several sizes mixed under one name pattern**, where the sizes are stated by a
**table beside the zip** and not by anything cheap in the files.

It was written for ImaMPs (Zenodo 18027599): 3,000 stereomicroscope images in each of `CLASE_0.zip` (14.5 GB) and
`CLASE_1.zip` (15.1 GB), 2040x1528 or 1016x760 pixels with no pattern in the names, and `DATA_ImaMPs.csv` with a
row per image.

## What it reads

- **Files:** TIFF with one page of three 8-bit samples per pixel, PhotometricInterpretation RGB (tifffile axes
  `YXS`). Strips or tiles, any compression tifffile decodes, either planar configuration, either byte order. A
  file of another kind (grey, 16 bits, a fourth sample, several pages, no TIFF) raises when it is read, naming
  the file and what it holds.
- **Array:** `zcyx`, uint8. z is the file (independent images in the order of the urls, each glob's files sorted
  by name as text: `MP1`, `MP10`, `MP100`, ...; it is not depth), c is 0 red, 1 green, 2 blue.
- **`voxel_size_nm`** is `None`: no file is read at open, and the example's files state no resolution.
- **`access`** is `plane`: a region of a plane costs fetching its file, one deflated member, whole.

## URLs

- Each image url is a member glob `<zip url>::<glob>` (`fnmatch`, `*` crosses `/`; expanded by `io.expand`), a
  single member `<zip url>::<member>`, a plain file url, or a directory glob `<dir url>/::<glob>`. Several urls
  make one set, in their order. A glob that matches nothing, a member the zip does not have, and a file named
  twice raise.
- **The table** is the one url whose file name ends in `.csv`. It is a url and not a param so that the harness
  fetches it and records its validators with the array's other files. Leave it out for a set without a table.

### The table

A CSV with one row per image. The snippet looks for the first row that has a `Name` cell and a `Size` cell
(capitals and spaces around them do not matter); the rows before it are passed over (ImaMPs has a title cell of
two lines and a `Colum_1..6` row first), and every row after it must state:

- `Name`: the file's name without its folders and its extension (`MP1664` for `CLASE_1/MP1664.tif`; a name with
  the extension is taken too);
- `Size`: `<width>x<height>` in pixels, e.g. `2040x1528` for a file 1528 rows high and 2040 columns wide.

Other columns are not read. A table without that header row raises with its first rows; a row without a name or
with another size text raises with the row; a name stated twice with two sizes raises; and **a file that the urls
stand for but the table does not name raises**, with the count and examples (rows without a file are fine: one
table may cover several zips). The table is trusted only until a file is here: **every file is checked against
its row when it is read**, and one whose header states another height or width raises, naming both. That is also
what catches a table whose Size is height x width.

## Params, and how each is chosen

Open the array once with the image urls and the table and **no params**. If the files are of one size it opens.
If not, the error lists what the set offers, e.g.

```
the 3000 files are of 2 sizes and an array has one shape. By the table .../DATA_ImaMPs.csv their sizes
[height, width] are: [1528, 2040] (2226 files), [760, 1016] (774 files). Give params.size, one of these, ... or
params.canvas [1528, 2040] ...
```

- **`size: [height, width]`** makes an array of the files of exactly that size. Each plane is its file and
  nothing is filled; bind one array per listed size and the set is read whole. This is the form to prefer: every
  pixel of the array is a pixel of a file. A size that no file has raises with the same list.
- **`canvas: [height, width]`** makes every file a plane: its pixels sit unchanged in the centre, at row
  `(height - h) // 2` and column `(width - w) // 2`, and the rest of the plane is 0. Take the largest height and
  the largest width (the error states them). With a table, a file that does not fit raises at open; without one,
  when it is read. `canvas` is the only form that needs no sizes, so it is how a large set **without a table**
  is read: open then reads the zip's directory and nothing else. `size` and `canvas` together raise.
- **`int8_as_uint8: true`** reads a file that declares its 8-bit samples signed (SampleFormat INT) byte for byte
  as unsigned. It is never chosen ahead: without it such a file raises when it is read, and the error gives both
  readings of that file, e.g. `As signed numbers they run from -128 to 127 with the mean -69.4; the same bytes as
  unsigned numbers run from 29 to 254 with the mean 146.8`. Set it when the unsigned reading has the brightness
  of the set's other files, i.e. a writer mislabelled ordinary pixels; otherwise give urls that leave the file
  out. In ImaMPs these are `CLASE_1/MP1.tif` and `MP2.tif` (big-endian, with more tags and another file length
  than the other 5,998): as bytes they are the bright filter membrane every other image shows, as signed numbers
  a wrapped picture.

No param needs `harness describe`: the sizes come from the snippet's own error, and so does the signed file.

**Without a table and without `canvas`** the snippet measures the files itself, by fetching each whole, and
does that for up to 32 files; more raise with what to give instead. The header of these TIFFs lies after the
pixels, and the end of a deflated member cannot be read without the whole member, so there is no cheap way to
measure a large set.

## What is fetched

- **Open:** the zip's central directory (through `io.list` / `io.expand`) and the table. No image, whatever the
  size of the set.
- **Read:** the member a plane needs, with `io.fetch` of `<zip url>::<member>` (about 5 MB deflated in ImaMPs),
  never the zip. The last file stays open, so further regions of the same plane cost nothing; only the strips or
  tiles that meet the region are decoded. A region that lies wholly on a canvas's fill fetches nothing when the
  table states the file's size.

## Known limits

- **The fill of a canvas is not data.** It is 0, and 0 can be a pixel value. A crop on the edge of a small image
  shows it. `size` has no fill.
- One array holds the files of one size (or a canvas); a set of n sizes is n arrays under `size`.
- The table's columns are `Name` and `Size` by those words, the size as `<width>x<height>`. A table with other
  headers, or with separate width and height columns, is not read.
- A file's kind is only known when it is read, so a wrong file in a large set is found when a plane of it is
  asked for, not at open.
- The signed samples of an `int8_as_uint8` file are taken as bytes for every such file of the array; a set that
  mixes mislabelled files with truly signed ones cannot be told apart by this snippet.
- Orientation tags are not applied (tifffile does not either); the example's files are top-left.
- Not read: an alpha or other fourth sample, 16-bit colour, palette and YCbCr files, more than one page.
