# png-zip-rgba-colour-class-ids-krokicki-424

Reads colour-coded class masks, PNGs in which each class is painted in one flat colour, as one `zyx` array of
`uint8` **class ids**, one file per z plane. The files are 8-bit RGB with an alpha sample (PNG colour type 6) or
without one (colour type 2), and one array may mix the two. The id of a pixel is the position of its `[r, g, b]`
in the binding's `colours` table.

Why it exists: masks exported from a drawing or annotation tool are often RGBA with an alpha that is 255
everywhere. `png-rgb-colour-class-ids` maps colours to ids in the same way but takes colour type 2 only and
refuses these files; the readers that take RGBA PNGs return samples, and one colour sample is not a class (in
the example the background is white, so every sample of it is 255).

## What a file becomes

| PNG colour type | plane |
|---|---|
| 6, RGB with alpha, 8 bit | the id of each pixel's `[r, g, b]`; the alpha must be 255 on every pixel |
| 2, RGB, 8 bit | the id of each pixel's `[r, g, b]` |
| 2 with a `tRNS` chunk (a transparent colour) | as type 6: the pixels of that colour are not opaque, so the file raises |
| grey, grey with alpha, palette, 16 bit | raises, saying what the file is |

- **Alpha.** The alpha sample is left out, and only where that loses nothing: a file with a pixel that is not
  fully opaque raises at `read`, saying how many such pixels there are, their alpha range and the colours stored
  under them with pixel counts. The file does not say whether a transparent pixel is the class of the colour
  under it or no class, and no param decides it (see Known limits).
- **A colour that is not in the table raises** at `read`. The error lists each such colour with its pixel count,
  most pixels first (up to 16), and the table as given. Nothing is mapped to a nearest colour or to a catch-all
  id. A file with more than 16 unlisted colours is reported as not being a mask of one flat colour per class (a
  photograph, or blended class borders).
- **Size.** Every file must have the first file's height and width; one that differs raises at `read` of its
  plane, with both sizes.

## URLs

Each url is a zip member glob `<zip url>::<pattern>`, a zip member `<zip url>::<member>`, a glob over an HTTP
directory index `<dir url>/::<pattern>` or a plain PNG url (`fnmatch` syntax: `*`, `?`, `[...]`; `*` also
crosses `/`). A glob is expanded with `io.expand` and sorted by name as strings; several urls are concatenated
in binding order, and a file named twice raises. A zip glob that matches nothing raises with the zip's folders
and the number of files in each.

A label array bound with a glob over one folder pairs plane for plane with a raw array bound over a sibling
folder when both folders hold the same file names (`images/*.png`, `ground_truth_masks/*.png`). The snippet
cannot check that across arrays, so the binding's `reasons` say why the names pair.

## `colours`, and how it is chosen

`colours` is the only param and is needed: a list of `[r, g, b]` colours, integers 0..255, at most 256, none
twice, no alpha. A pixel of `colours[k]` is read as id `k`. The first colour is id 0, which the harness takes as
unlabelled, so put the background (or "not annotated") colour first.

The table is the binding's and is not collected from each file, so a colour has the same id in every file and
in every array bound with the same table, whichever colours one file happens to hold (in the example 19 of 357
masks lack one of the five). A colour that no file holds costs nothing.

Choosing it needs no other tool:

1. Bind without `colours`. `open_array` raises with the colours of the first file and their pixel counts, most
   pixels first. On the example's test masks:
   `params.colours is needed: ... <zip>::fast_dataset/test_data/ground_truth_masks/hela_data1_x60_4Channel016.png,
   the first of 30 files, holds 5 colours: [255, 255, 255] (2359397 px), [0, 178, 79] (161273 px), [255, 163, 0]
   (18752 px), [255, 84, 255] (16721 px), [48, 119, 178] (3857 px). The other files were not read: ...`
2. Write the table from them: the background first, then the classes in the order the dataset's documentation
   gives (or, where it gives none, any fixed order, said in `reasons`).
3. Read. A file with a colour the table lacks raises and names it; append it. Appending keeps the ids already
   given. The same file with a table of three colours:
   `...: 22609 of 2560000 pixels have a colour that params.colours does not list: [255, 163, 0] (18752 px),
   [48, 119, 178] (3857 px). Append each to the table (the ids already given keep their meaning); the table
   lists 0: [255, 255, 255], 1: [0, 178, 79], 2: [255, 84, 255]`.
   `smoke` reads plane 0 only, so read more planes before trusting a table (`harness describe --binding ...
   --planes N`, or a crop round).

What each id means is the binding author's to state in `reasons`: the snippet knows colours, not class names.
(`colours` is declared `required: false` so that a binding without it reaches the snippet and gets the list;
there is no default.)

## Array

- **Axes** `zyx`, always, also for one file (a stack of one plane). **dtype** `uint8`, ids
  `0 .. len(colours) - 1`.
- **Voxel size** `None`. A PNG's `pHYs` chunk is a print resolution, not the microscope's pixel size.
- **Access** `plane`: one file is one z plane, and any region of it costs fetching and decoding the file (a PNG
  has no smaller unit). `open_array` reads the first file's 33-byte header and no pixels; `read` fetches and
  decodes the files of the planes it is asked for and keeps the last file's ids, so the patches of one plane
  decode it once. A stored member or a plain url is read by range through `io.open`; a deflated member raises
  `NeedsFetch` and is staged with `io.fetch`, one request for the member. The first file of deflated members is
  therefore staged at open, and reading its plane afterwards costs no request.
- **Memory.** A file is decoded whole (4 bytes per pixel with alpha) and turned into ids in strips of about
  4 million pixels by a sorted lookup of the table; the ids kept are 1 byte per pixel. Reading the example's 30
  test masks (1600x1600) took 39 ms a plane and the process to 105 MB resident.

## Known limits

- 8-bit RGB and RGBA only. A 16-bit mask, a palette PNG (its ids are its stored indices), a grey mask (its ids
  are its values) and colour-coded JPEG or TIFF masks raise; other snippets read those.
- Opaque files only. A mask whose transparent pixels mean something (an "unannotated" area cut out of the
  alpha, a class drawn only in the alpha) raises at `read`; there is no param that reads the colour under a
  transparent pixel or gives such pixels an id, because no file seen needed one. Reading such masks is a new
  snippet's work, and the error gives what it needs to be judged by.
- Exact colours only. A mask with anti-aliased or JPEG-blurred class borders has many in-between colours and
  raises; there is no tolerance and no "other" id.
- One colour per id: two colours cannot share an id, and at most 256 colours.
- Only the first file is looked at when the array is opened. A later file of another size or kind, with a pixel
  that is not opaque or with a colour the table lacks, shows at `read` of its plane, so a binding is safe only
  once every plane has been read, or the files are known to be alike.
- An array has one height and width; files of another size are separate arrays (one `labels` entry each).
- Ids are positions in the binding's table, so two bindings with differently ordered tables give different ids
  for the same class. Keep one table per dataset.
- Each file is fetched and decoded whole. No pyramid levels.

## Example

`examples/zenodo-18135376-fast-actin-structures.yaml`: the FAST dataset (Zenodo 18135376), one 4.2 GB zip of
fixed cells stained with phalloidin, with hand-corrected masks of four actin structures. Four raws, the 8-bit
grey phalloidin PNGs of `train_data` (267 planes), `test_data` (30), `alternate_cells/3t3` (30) and
`alternate_cells/llcpk1` (30), read by `png-zip-grey-glob-krokicki-92`, and their four label arrays from the
sibling `ground_truth_masks` folders, read by this snippet; all `zyx`, 1600x1600, `uint8`.

Every one of the 357 masks was decoded while the snippet was written, and every plane of the four label arrays
was then read through the snippet (from a local copy of the members, zipped deflated as Zenodo's are) and its
id counts compared with the colour counts of the file:

- all 357 are 1600x1600 8-bit RGBA (colour type 6, not interlaced), alpha 255 on every pixel;
- they hold five colours and no other, so there are no blended class borders: white `[255, 255, 255]` 95.20%
  of the pixels, green `[0, 178, 79]` 2.96%, orange `[255, 163, 0]` 1.47%, magenta `[255, 84, 255]` 0.33%, blue
  `[48, 119, 178]` 0.04%. All 357 hold the first four; 19 hold no blue;
- the record's sample `test_data/ground_truth_masks/hela_data1_x60_4Channel016.png` reads as 2,359,397 /
  161,273 / 16,721 / 18,752 / 3,857 pixels of ids 0..4, the record's counts, and painting the ids back through
  the table reproduces the file's R, G, B samples exactly;
- in each of the four folders the file names of `images/` and `ground_truth_masks/` are identical, and all 357
  images are 1600x1600 8-bit grey PNGs.

The ids are the record's classes in the record's order: 0 background, 1 actin and stress fibers, 2 focal
adhesions, 3 lamellipodia and lamellar regions, 4 filopodia. The record took the colour of each class from the
colour names in the paper's figure legend, not from a stated RGB table.

`harness smoke` on the binding, from an empty cache: `ok: true`, raws and labels `[267, 1600, 1600]`,
`[30, 1600, 1600]`, `[30, 1600, 1600]`, `[30, 1600, 1600]`, no warnings, no errors, 1,568,361 bytes fetched, 70 s.
Two `harness crop --n 4` rounds made 4 crops each (769,083 and 542,450 bytes, 36 and 30 s) with ids 0..4 in the
label crops; laid over the raw crops, the classes follow the fibres, the bright patches at their ends and the
sheets at the cell edge. `harness verify` on the second round reported one finding per crop, `crop.json has no
licence`: the record block of the issue, which the test ran against, carries no licence.

Zenodo limits requests, not bytes: in these runs more than half of its answers were a 429 that names a wait,
which `io` waits out. Every deflated member is a request of its own, so a round costs one raw and one label
member for each plane it draws from, a few seconds each.

The binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the commit that
adds it); a binding written by the worker names a commit that contains the snippet.
