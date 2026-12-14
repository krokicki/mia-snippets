# jpeg-tarbz2-via-csv-polygons-krokicki-451

Reads the JPEG members of a bzip2-compressed tar archive (`.tar.bz2`) as one array, one image per z plane, and,
from the same archive, the regions of a VIA (VGG Image Annotator) annotation CSV as the label of those planes.
The catalog's other tar.bz2 reader (`tiff-tarbz2-glob-krokicki-22`) reads TIFF members only, and its JPEG tar
readers read a plain tar only.

One snippet reads both arrays so that they pair by construction: a raw and its label are given the same url,
`members` and `size`, choose the same JPEGs in the same order, and the label paints each plane on the grid that
plane's own JPEG states.

- **URL.** Exactly one per array: the plain URL of the tar.bz2, with no `::` (`io` reads `::` as a zip member,
  and `harness list` does not list a tar). Another archive is another entry of the binding.
- **`members`** (optional): a glob over the tar member names (`fnmatch` syntax: `*`, `?`, `[...]`,
  case-sensitive; `*` also crosses `/`; a leading `./` of a name is dropped), e.g. `Nematodes/Train set/*.jpg`.
  Default: every regular member whose name ends in `.jpg` or `.jpeg`. A `._<name>` file (macOS AppleDouble)
  never matches. It is to match JPEGs only: a matched member that is no 8-bit grey or colour JPEG raises,
  naming it. **How to choose it:** bind without it, or with any glob. A glob that matches nothing fails with the
  archive's folders, each with its number of files, their extensions and its first four names:
  `'Nematodes/Train set/' (468 files: 468 .jpg; 'Achromadora_1.jpg', ...)`.
- **`size`** (optional): `[height, width]` in pixels. Of the matched members the array holds those whose JPEG
  frame header states this size; the others belong to another array. **How to choose it:** bind without it. If
  the matched files are of one size the array opens; if not, open fails and lists every size, the most frequent
  first, each written as the param that binds it:

  ```
  the 468 JPEGs params.members 'Nematodes/Train set/*.jpg' matches in <url> are not of one size, and one array
  holds files of one size, unpadded; give params.size, one array per size: size: [1040, 1392] (270 files, uint8
  RGB 1040 x 1392 (y, x), e.g. 'Nematodes/Train set/Achromadora_1.jpg'); size: [1936, 2584] (196 files, ...);
  size: [520, 696] (2 files, ...)
  ```

  Write one array per listed size. A size no matched file has raises with the same list. Where files of one
  height and width differ in samples (grey and colour), the list shows `[samples, height, width]` (1 or 3),
  which selects one of them.
- **`regions`** (optional): the full member name of a VIA annotation CSV in the same archive, e.g.
  `Nematodes/Train_Semantic.csv`. With it the array is the label of the chosen JPEGs (`zyx`) and no JPEG is
  decoded. **How to choose it:** the folder listing above shows the archive's `.csv` files; a `regions` that
  the archive does not hold fails with the names of all its files that are no JPEG. A CSV none of whose rows
  names a chosen JPEG fails and names the folders the files of its rows lie in (`Tests_Semantic.csv` against
  the `Train set` members: `the files it names lie in ['Nematodes/Tests set/']`); a file that is no VIA CSV
  fails with its header.
- **`paint`** (needed with `regions`): `semantic` paints every region 1 (`uint8`); `instance` paints each
  region of an image its row number among that image's rows, from 1 (`uint16`), the smaller region on top
  where two overlap (by outline area, the earlier row of two equal ones). 0 is background. The CSV's
  `region_attributes` are not read: all regions are one class. **How to choose it:** `semantic` when the
  record gives one class and does not say that a region is one object; `instance` when it does.
  `harness describe --binding` counts the components per id of what was painted.
- **Plane order.** The chosen members sorted by full name, runs of digits compared as numbers (`Image_2`
  before `Image_10`), whatever order the tar stores them in. A name the tar holds twice raises. A glob always
  gives a z axis, also for one file. z is the order of the files, a stack of independent images, not a depth.
- **Axes and values, raw.** `zcyx` for colour JPEGs, `c` being R, G, B as `imagecodecs` (libjpeg-turbo)
  decodes them; `zyx` for grey ones. `uint8`, unchanged. What is decoded is checked against the frame header
  read at open.
- **The VIA CSV.** One row per region, with the columns `filename` and `region_shape_attributes` (a leading
  `#` of the header and a byte order mark are dropped; `file_size`, when there, is checked). A row belongs to
  the JPEG whose file name (the part behind the last `/`) is the row's `filename`. `polygon` regions
  (`all_points_x`, `all_points_y`) and `rect` regions (`x`, `y`, `width`, `height`) are painted; a row with an
  empty shape (`{}`, what VIA writes for an image without regions) adds nothing; any other shape (circle,
  ellipse, point, polyline) raises, naming the row. An image no row names is an all-background plane.
- **Painting.** Coordinates are pixels of the JPEG, x right and y down, the corner of pixel (0, 0) at (0, 0).
  A pixel is inside a region when its centre (x + 0.5, y + 0.5) is, by the even-odd rule; a centre exactly on
  an edge counts as right of it. A `rect` thus covers the pixels `x .. x + width - 1`. A region that reaches
  past the image is cut at its edge. Only the rows and columns a `read` asks for are painted.
- **Checks at open that keep a label on its raw.** A row whose `file_size` is a positive number other than
  the JPEG member's size raises (the rows were drawn on another file). A row naming a file that is no JPEG of
  the archive raises with the folder listing. A row whose file name two chosen members share raises (narrow
  `members` to one folder). A JPEG with rows that states an Exif orientation other than 1 raises: an
  annotation tool shows it turned, and the pixels are read as stored. Rows naming a JPEG of the archive that
  this array did not choose (another size, another folder) are another array's and are skipped.
- **Reaching the members.** A tar.bz2 has no index of members and no byte range of one, so the URL is staged
  whole with `io.fetch` (counted against the job's cap once, then in the dataset cache). bzip2 is a row of
  blocks that inflate independently, about 900 kB of the tar each, starting at any bit. The first `open_array`
  of an archive finds the block marks, inflates every block once in file order to list the tar and to read
  each JPEG's frame header (height, width, samples, bits; its first 64 KiB, or the whole member when the
  header lies deeper) and Exif orientation, and keeps each block's place in the inflated tar. That index is
  kept for the job by url (the last four archives), so the arrays that bind one archive, a raw and a label per
  size, build it once. `read` then inflates only the blocks the member it decodes lies in, each as a one-block
  bzip2 stream whose CRC `bz2` checks. No pixel is decoded at open, and no file is first met at `read`.
- **Access.** `plane`: a JPEG is decoded whole, so any region of a raw plane costs its member; the member
  decoded last is kept, so the three `c` planes of one image are decoded once. **Voxel size:** `None`; a
  JPEG's density fields describe print size.

## Known limits

- Bytes: the archive is fetched whole, even for one member.
- Time: the first open of an archive in a job inflates all of it: 22 s for the example's 325 MB, at about
  15 MB of compressed bytes per second, so about 70 s for a 1 GB archive. Later opens of the same url in the job
  take no time. Nothing is written beside `io`'s staging, so every job pays it once.
- Memory: the last four inflated blocks, the member table, the outlines of the chosen planes, one decoded
  JPEG.
- Nothing is padded or scaled: files of another size are another array, which may have two planes (the
  example's 520 x 696). There is no canvas param.
- One CSV per label array, in the same archive as the JPEGs. A CSV outside the archive, VIA's JSON export,
  and annotations of other kinds (Pascal-VOC XML boxes, masks stored as images) are not read: the record's
  `dataset/Annotations/*.xml` boxes in `Amoeba.tar.bz2` and `Cells.tar.bz2` need another snippet.
- No classes: `region_attributes` are not read, so a CSV whose regions are of several classes is painted as
  one. A class per image given by its folder (the trophic folders of `Nematodes_Trophic_*.tar.bz2`) makes no
  label.
- Rows are matched by file name only, not by folder: `filename` cells holding a path or URL are cut to their
  last part.
- An `instance` id is a row number within its image, so it does not say which rows are one object, and two
  regions of one object stay two ids.
- A block mark is 48 bits and can occur by chance inside a block's data (about once in 10^5 archives of
  100 MB); a block that does not inflate up to a mark is tried up to the next three, and its CRC decides.
- Only bzip2: a `.tar`, `.tar.gz` or zip is refused by its first bytes. Sparse tar members are skipped. A
  JPEG of 12 bits, of four samples (CMYK), or whose frame header leaves the height to a later marker, raises
  when chosen.
- One open file handle per indexed archive is held for the job.

## Example

`examples/zenodo-14991205-sinfnet-nematodes-protists.yaml`: SinfNet, brightfield images of soil nematodes with
outlines drawn in VIA. `Nematodes.tar.bz2` (324,688,412 bytes) holds 543 files: five CSVs in `Nematodes/`, 468
JPEGs in `Nematodes/Train set/`, 30 in `Nematodes/Tests set/`, and 30 JPEGs and 10 MP4 in
`Nematodes/Extra Test set/`. The binding reads the two annotated folders, one raw and one label per size:

| `members` | `size` | planes | `regions` | polygon rows |
|---|---|---|---|---|
| `Nematodes/Train set/*.jpg` | `[1040, 1392]` | 270 | `Nematodes/Train_Semantic.csv` | 1524 over the 468 |
| `Nematodes/Train set/*.jpg` | `[1936, 2584]` | 196 | `Nematodes/Train_Semantic.csv` | |
| `Nematodes/Train set/*.jpg` | `[520, 696]` | 2 | `Nematodes/Train_Semantic.csv` | |
| `Nematodes/Tests set/*.jpg` | (one size, 1936 x 2584) | 30 | `Nematodes/Tests_Semantic.csv` | 427 over the 30 |

What the files are, from a full pass over the archive: all 528 JPEGs are baseline, 8-bit, three samples; 99
of the Train set carry Exif, none an orientation. Every row of both CSVs is a `polygon` with the attributes
`{"Nematode":""}`, names a JPEG of its folder, states that JPEG's exact byte size, and has all its vertices
inside the image (integers). Every image of the two folders has at least one row, so this binding has no
all-background plane.

Tested against readers that share no code with the snippet: 82 planes (25 drawn at random of each of the two
large Train set arrays, both 520 x 696 planes, all 30 of the Tests set), each as the whole raw plane and a
256 x 256 crop against `imagecodecs.jpeg_decode` of the member taken out with `tarfile`'s own bzip2 reader,
and as the whole label plane and three 256 x 256 crops against a point-in-polygon test of every pixel
centre, with `paint: semantic` and `paint: instance` (the latter also on a stepped, reversed region and on a
single row): equal. The `rect`
regions of `Train_Object.csv` and `Tests_Object.csv` (2107 and 435 boxes, one of which reaches 2 px past the
bottom of `Nematodes_51.jpg` and is cut there) were compared the same way on the same planes: equal.
`harness smoke` fetched 324,688,412 bytes and passed; `harness crop --n 6` then took 24 s from the staged
archive, and the overlays of its crops show the outline on the animals' edges.

Not in the binding, and why:

- `Nematodes/Extra Test set/*.jpg` (30 images, 1056 x 1440): no VIA CSV names them; `Extra Test set
  Biomasses.csv` is a table of measurements. They bind as a raw of their own with this snippet.
- `Nematodes_Trophic_Body.tar.bz2`, the record's sample: 279 of its 288 JPEGs are byte for byte files of
  `Nematodes/Train set/` (same name, same MD5), sorted into trophic folders without masks; binding it would
  crop the same images twice. It opens with this snippet (`size: [1040, 1392]`, 261 planes; `[1936, 2584]`,
  27).
- `Train_Object.csv` and `Tests_Object.csv`, the boxes of the same images: `regions:
  Nematodes/Train_Object.csv` with `paint: instance` paints them, as tested above; the record lists the
  polygons only.
- `Protists.tar.bz2`, `Cells.tar.bz2`, `Amoeba.tar.bz2` and `Nematodes_Trophic_Head.tar.bz2` (2.4 GB together)
  were not opened for this snippet. Their JPEGs are to be read the same way (bind the URL without params and
  follow the errors); their XML boxes are not read here.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
