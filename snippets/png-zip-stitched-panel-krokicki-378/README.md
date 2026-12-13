# png-zip-stitched-panel-krokicki-378

Reads one panel of stitched PNGs: 8-bit RGB files that hold several pictures of one field of view side by side,
all of one width, such as an input image, the images a model is trained to produce from it and its segmentation
mask in one file. Each file is one z plane. The binding says how many panels a file holds (`panels`) and which
one the array is (`panel`); the other panels are not part of the array.

Why it exists: every PNG of `zenodo-4751737-deepliif-ihc-mpif-pairs` is 512 rows by 3072 columns, six 512x512
panels: the IHC image, four co-registered target images and a colour-coded mask. `jpeg-png-zip-rgb-glob` reads
the whole file, so its raw holds the targets and the mask beside the input; `png-rgb-colour-class-ids` reads
the whole file as a mask and meets the photographs' colours; `tiff-zip-member-box-i90`, which presents a box,
reads TIFF.

## The two forms

- **A picture** (no `colours`): the panel's R, G, B samples, `zcyx`, `uint8`, shape `(files, 3, height,
  width / panels)`, the samples as stored.
- **A mask** (`colours` given): the panel as class ids, `zyx`, `uint8`, shape `(files, height, width / panels)`.
  The id of a pixel is the position in `colours` of the entry that lists its colour. The table is the binding's
  and not collected from the files, so a colour has the same id in every file and every array bound with the
  same table.

Two arrays bound with the same urls and the same `panels` have the same files in the same order and the same
grid: plane k of both is file k, and pixel (y, x) of one panel lies at (y, x) of every other. So a raw bound to
the input panel and a label bound to the mask panel pair plane for plane without any rule about names.
Whether the panels of a file show the same field pixel for pixel is the dataset's doing; the snippet only cuts
the file into equal shares of its width.

- **URLs.** Each url is a zip member glob `<zip url>::<pattern>`, a zip member `<zip url>::<member>`, a glob
  over an HTTP directory index `<dir url>/::<pattern>` or a plain PNG url (`fnmatch` syntax; `*` also crosses
  `/`). A glob is expanded with `io.expand` and sorted by name as strings; several urls are concatenated in
  binding order, and a file named twice raises. A zip glob that matches nothing raises with the zip's folders
  and their file counts. Every match is an ordinary file whatever its name (`a_0.95_0.90.png`, `a_neg.png`).
- **Files.** PNG colour type 2 (RGB) at bit depth 8. Anything else raises, at `open_array` for the first file
  and at `read` for the others, saying what the file is. Every file must have the first file's height and
  width; one that differs raises at `read` of its plane.
- **Axes.** Always with z, also for one file (a stack of one plane).
- **Access.** `plane`: one file is one z plane. A PNG is one deflate stream, so any region of a plane costs
  fetching and decoding its file (about 1.7 MB and 30 ms for the example's files); the read then returns the
  region asked for. A stored member or a plain url is read by range through `io.open`; a deflated member
  raises `NeedsFetch` and is staged with `io.fetch`, one request for the member. The last file read is kept as
  the array's planes hold it, so the patches of one plane cost one file.
- **Voxel size.** `None`. A PNG's `pHYs` chunk is a print resolution, not the microscope's pixel size.

`open_array` expands the urls and reads the first file's PNG header, nothing else.

## Params and how they are chosen

Nothing here needs `harness describe`: what a file offers is in the snippet's own errors.

- **`panels`** (required): the number of equally wide panels in a file. It comes from the dataset's description
  of its files (the example's README says six 512x512 images side by side). When it is missing or the width
  does not divide by it, `open_array` raises with what the first file offers:

  ```
  params.panels must be the number of equally wide panels a file holds side by side, got None: the first file
  ...Bladder_22000_40000_1_1_0.95_0.90.png is 512 rows by 3072 columns; panels as wide as they are high would
  be 6 (panels: 6). The width divides evenly into 1, 2, 3, 4, 6, 8, 12, 16, 24, 32 panels; ...
  ```

- **`panel`** (required): the panel the array is, from 0 at the left; panel k is the columns
  `k * width / panels` to `(k + 1) * width / panels - 1`. Which picture each panel holds also comes from the
  dataset's description. A mask panel can be told from the photographs without it: the error for unlisted
  colours (below) ends with the number of colours in each panel of the file, a few for a mask and thousands
  for a photograph.

- **`colours`** (optional; makes the array a mask): a list of at most 256 entries. Entry k is the colour
  `[r, g, b]` read as id k, or a list of colours all read as id k (`[[255, 0, 0], [236, 0, 0]]`) for files
  that paint one class in several shades. Entry 0 is id 0, which the harness treats as unlabelled: put the
  background colour first. No colour may be listed twice.

  To choose the table, bind the mask panel with `colours: [[0, 0, 0]]` and run `harness smoke`. The read
  raises, naming every unlisted colour of the panel with its pixel count, most frequent first (the first 16,
  then the number and pixels of the rest):

  ```
  ...Bladder_22000_40000_1_1_0.95_0.90.png, panel 5 of 6: 142048 of 262144 pixels (54.187%) have a colour that
  params.colours does not list, 3 such colours: [255, 0, 0] (82308 px), [0, 255, 0] (52108 px), [0, 0, 255]
  (7632 px). Append each colour that is a class to the table ... the colours in each panel of this file:
  panel 0: 148876, panel 1: 94835, panel 2: 170, panel 3: 3004, panel 4: 5959, panel 5: 4
  ```

  Append the colours that are classes; the ids already given keep their meaning. What each id means is the
  binding author's to state in `reasons`: the snippet knows colours, not class names. Whatever region is asked
  for, the whole panel of its file is checked, so the error does not depend on where a crop falls.

- **`unlisted: nearest`** (optional, only with `colours`): a pixel whose colour the table does not list is read
  as the listed colour nearest to it, by squared distance in R, G, B; of two equally near, the one listed
  first. It is for the stray pixels of a mask that is not quite clean, a few pixels of in-between shades. It
  covers at most 1% of a panel's pixels: a panel with more raises as it does without the param, so that a class
  missing from the table, or a photograph, is not read as a mask. Without the param every colour must be
  listed. Choose it from the error's counts, when the colours that remain are a few pixels each, and say in
  `reasons` what they were. A colour with many pixels is a class, or a shade of one, and belongs in the table.

  `smoke` reads plane 0 only, and a colour may occur in a later file only (in the example, `[236, 0, 0]` is in
  11 of 385 files of one zip). `harness describe --binding ... --planes N` reads N planes of each label
  through the snippet and reports this snippet's error for each plane that raises; a table that is to hold
  for every file needs every file read once.

## Known limits

- Panels are equal shares of the width, side by side. Panels stacked top to bottom, panels of different
  widths and panels with a border between them are not read.
- Which panel is which is not in the file. A wrong `panel` for a picture reads another picture without an
  error; for a mask it raises, since a photograph's colours are not in the table.
- `unlisted: nearest` reads up to 1% of a panel by nearness alone, so a class whose colour is missing from the
  table and that covers less than that in every file is read as its nearest listed colour without an error.
  Look at the unlisted colours and their counts before setting it.
- A stray pixel gets the id of the nearest colour, not of its neighbours: a dark blue pixel inside a blue
  object is read as black, a hole of one pixel.
- Exact colours otherwise. Masks with blended edges throughout (anti-aliased outlines, JPEG noise) have more
  than 1% in-between pixels and raise.
- At most 256 ids. Ids are positions in the binding's table, so two bindings with differently ordered tables
  give different ids for the same class: keep one table per dataset.
- The table has to hold for every file bound, and the snippet finds a missing colour only when it reads the
  file that holds it.
- 8-bit RGB only. RGB with alpha, 16 bit, grey and palette PNGs raise, and so does an RGB file with a `tRNS`
  chunk, for which the decoder makes an alpha sample. No JPEG or TIFF.
- An array has one height and width; files of another size are bound as an array of their own.
- Each file is fetched and decoded whole (`imagecodecs`), so this is for tiles and fields of view, not for
  whole slides. Over HTTP every deflated member is its own request, made when its plane is first read.

## Example

`examples/zenodo-4751737-deepliif-ihc-mpif-pairs.yaml`: the DeepLIIF dataset (Zenodo 4751737), Ki67 IHC tiles
of lung, bladder and breast tissue stitched with their co-registered multiplex immunofluorescence images and a
cell mask, 1715 PNGs of 512x3072 in five zips. Five raws (panel 0, the IHC image, `zcyx`
`(575 | 91 | 598 | 385 | 66, 3, 512, 512)`) and five labels (panel 5, the mask, `zyx` on the same planes), one
pair per zip, raw and label of a pair bound with the same url.

While the snippet was written the five zips were staged whole (3.0 GB) and every file was looked at:

- all 1715 files are 8-bit RGB PNGs of 512x3072, not interlaced, with no chunks besides `IHDR`, `IDAT` and
  `IEND`, each a deflated zip member; each zip holds one folder of PNGs and nothing else;
- every plane of the ten arrays, read through the snippet over the harness's `io`, equals its file decoded
  on its own (the raw's samples, and the mask mapped colour by colour in a separate loop), whole and as a
  256x256 patch;
- the mask panels hold `[0, 0, 0]`, `[255, 0, 0]`, `[0, 0, 255]` and `[0, 255, 0]`; `[236, 0, 0]` in place
  of `[255, 0, 0]` in the 11 files `727*.png` of the BC training zip (79535 pixels, up to 3.1% of a panel),
  listed as a second shade of id 1; and 3830 stray pixels of other shades in 144 files, at most 359 in one
  file (0.14% of its panel), read by `unlisted: nearest`;
- the ids are 0 background, 1 Ki67-positive cell (red), 2 negative cell (blue), 3 cell boundary (green), named
  from what the panels show since the record has no legend: the marker panel (panel 4) is brighter under
  id 1 than under id 2 in 1575 of the 1576 files that have 500 pixels of both.

`harness smoke` on the binding is `ok` with no warnings (12.8 MB fetched for the ten first planes).
`harness crop --n 4` and `harness preview` draw the mask's outlines around the nuclei of the IHC crops.

The binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the commit that
adds it); a binding written by the worker names a commit that contains the snippet.
