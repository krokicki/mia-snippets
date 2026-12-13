# png-rgb-class-colour-groups-krokicki-252

Reads colour-coded mask PNGs, 8-bit RGB files painted in flat colours, and presents them as one `uint8` array
of **class ids**: one integer `yx` plane per file, one file per z plane, or no z axis for a single file.
**Several exact colours may be one class.** The binding's `classes` lists, for each id in turn, the colours
painted for it.

It exists for masks in which the same class has a different exact colour from file to file, because each
annotator or annotation session used its own red and its own green: `[255, 0, 0]` here, `[240, 10, 10]` or
`[214, 24, 24]` there. `png-rgb-colour-class-ids` reads the same files but gives every colour its own id ("two
colours cannot share an id"), so one class becomes several. `tiff-zip-staged-glob-hue-classes-krokicki-223`
groups shades by hue, but reads TIFF and pure hues only (a sample must be exactly 0), which `[214, 24, 24]` is
not.

The grouping is a table of exact colours and not a rule such as "red is the largest sample". A rule decides
for colours nobody has looked at: it would read the pink `[221, 120, 120]` and the magenta `[234, 118, 203]`
of the example both as red, and they are two different classes there. With a table, a colour that no entry
lists raises, and a person or the match agent decides where it belongs.

## Params

- **URLs.** Each URL is a plain file, a zip member `<zip url>::<member>`, a zip member glob
  `<zip url>::<pattern>` or a glob over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax: `*`,
  `?`, `[...]`; `*` also crosses `/`). A glob is expanded with `io.expand` and sorted by name; several URLs are
  concatenated in binding order, and a file named twice raises. This is the order `image-tiles-glob-krokicki-9`
  gives a raw array, so a label bound with a glob over one folder pairs plane for plane with a raw bound over a
  sibling folder that holds the same names. **How to choose them:** from the zip's member list (`harness list
  <zip url>`).
- **`classes`** (needed). A list with one entry per class id, id 0 first. Each entry is the list of the exact
  `[r, g, b]` colours (integers 0..255) painted for that id:

  ```yaml
  classes:
    - [[0, 0, 0]]                       # id 0: the background, which the harness treats as unlabelled
    - [[255, 0, 0], [214, 24, 24]]      # id 1: both reds
    - [[0, 255, 9], [29, 168, 12]]      # id 2: both greens
  ```

  At most 255 entries, none empty, no colour twice. A wrong table raises before any request. The table is the
  binding's and not collected from each file, so a colour has the same id in every file and in every array
  bound with the same table. **How to choose it:**
  1. Bind the label without `classes`. The open raises and lists the colours of five files spread through
     the stack, each with its pixel count:
     `plane 0 ('zenodo/train/annotations/Origins/0119.png'): [0, 0, 0] 1047558 px, [29, 168, 12] 596 px,
     [214, 24, 24] 422 px; plane 384 (...): ...`.
  2. Group them. Which colours are one class is the binding author's decision, stated in `reasons`: from the
     record or the deposit, or from the files (colours that never occur together in a file and take each
     other's place from one file to the next are one class painted by different sessions).
  3. A read of a file that holds a colour no entry lists raises, and the error lists **every colour of that
     file** with its pixel count and its id: `...0115.png: 4376 of 1048576 pixels have a colour that no entry
     of params.classes lists: [234, 118, 203] (2230 px), [221, 120, 120] (2146 px). The file's colours:
     [0, 0, 0] 1044200 px (id 0), [234, 118, 203] 2230 px (no id), [221, 120, 120] 2146 px (no id)`. The
     colours beside it in the same file say which class is still missing there. Add the colour to the entry of
     its class, or as a new entry at the end; the ids already given keep their meaning.

  Nothing is mapped to a nearest colour, to a hue or to a catch-all id.
- **`pair_urls`** (optional, on a label): the `urls` of the raw array it pairs with, as the raw's binding lists
  them. `open_array` expands them as it expands its own and raises unless both name as many files and plane
  k's file has the same name on both sides, folders and extension left out (`images/V0/0115.png` and
  `annotations/V0/0115.png` pair; so do `a/7.jpg` and `b/7.png`). The error names the first plane that differs
  and the names found on one side only. No file of the raw is read and no further bytes are fetched when the
  files are members of the same zip. Without it the pairing rests on the binding's `reasons`, since the harness
  compares shapes only. **How to choose it:** copy the raw's `urls`.

## Planes whose mask is all background

A mask that is entirely the background colour is read as a plane of zeros. Bind it like the others: keep it
in the glob. The arrays pair by position, so leaving a file out of the label and not out of the raw shifts
every later plane (`pair_urls` catches that). Whether such a plane is "nothing to annotate" or "not annotated"
is the dataset's to say and belongs in `reasons`. `harness crop` places every other crop on an annotation
where it finds one, and a stage rule that wants annotation uses the `labelled` filter; the snippet drops
nothing.

## What the array is

- **Files.** PNG colour type 2 (RGB) at bit depth 8, interlaced or not. Anything else raises at `open_array`
  (first file) or `read` (the others), and the error names the snippet for palette and greyscale masks. Every
  file of one array must have the first file's height and width; one that differs raises at `read`.
- **Axes.** `zyx`, or `yx` with one file. **dtype** `uint8` always. **Values:** ids `0 .. len(classes) - 1`.
- **Voxel size:** `None`; a PNG's pHYs chunk describes print size.
- **Access.** `plane`: one file is one z plane, and any region of it costs the whole file. `open_array` reads
  the first file's header (33 bytes) and no pixels; `read` fetches and decodes the file it needs, maps it and
  cuts the region asked for. The plane read last is kept, so the crops of one plane decode it once. A stored
  member or a Range-capable plain URL is read through `io.open`; a deflated member (or a server ignoring
  Range) raises `NeedsFetch` and is staged whole with `io.fetch`.
- **Memory.** A file is decoded whole (3 bytes per pixel) and mapped through a 2^24-entry lookup table (16 MB
  per array) in strips of about 4 million pixels; the ids kept are 1 byte per pixel.

## Known limits

- 8-bit RGB only. An RGBA mask (colour type 6), an RGB mask with a tRNS chunk, a 16-bit mask, and
  colour-coded JPEG or TIFF masks raise. A palette PNG's ids are its stored indices
  (`png-palette-index-glob`); a greyscale mask's are its values (`image-tiles-glob-krokicki-9`).
- Exact, flat colours only. A mask with anti-aliased or JPEG-blurred class borders has many in-between
  colours: a file with more than 16 colours, one of them unlisted, is reported as not being such a mask.
- The table has to be complete for every file bound, and the snippet finds a missing colour only when it
  reads the file that holds it. The five files of the first error do not show every colour (in the example
  they show 7 of 11 for train and 3 for test). `smoke` reads plane 0 only; a binding over files nobody has
  read can fail at `read`, on that plane, with that plane's colours in the error.
- The snippet knows colours, not class names, and cannot tell that two colours are one class. A wrong
  grouping reads without an error.
- `pair_urls` compares file names only, not shapes or content.
- Ids are positions in the binding's table: keep one table per dataset.
- Each file is read and decoded whole. No pyramid levels. At most 255 ids.

## Example

`examples/zenodo-18868353-dnai-dna-fiber-tiles.yaml`: DNAi (Zenodo 18868353), 1,795 tiles of DNA fiber
spreads labelled with CldU and IdU, with manual traces. One zip, `DNAI_Data_V2.zip` (2,105,347,503 bytes, 3,690
members, all deflated): `zenodo/{train,test}/images/<set>/<n>.png` and `.../annotations/<set>/<n>.png` with
the same names (`<n>` 0000 ... 1794, each number once), all 1024 x 1024 8-bit RGB.

- Raw, by `image-tiles-glob-krokicki-9`: `zcyx` (1536, 3, 1024, 1024) train and (259, 3, 1024, 1024) test.
- Labels, by this snippet: `zyx` (1536, 1024, 1024) and (259, 1024, 1024) `uint8`, ids 0, 1, 2.

**The colours.** All 1,795 masks were decoded from the zip and their colours counted, apart from the
snippet's code. They hold 11 colours and no others (no in-between colours at the traces' edges):

| id | colour | pixels | files | where, and the colour beside it |
|---|---|---|---|---|
| 0 | `[0, 0, 0]` | 1,876,728,446 | 1,795 | |
| 1 | `[255, 0, 0]` | 1,869,759 | 925 | V0, Origins; with `[0, 255, 9]`, `[0, 252, 0]` or `[28, 255, 0]` |
| 1 | `[240, 10, 10]` | 462,827 | 516 | train S1; with `[25, 191, 19]` |
| 1 | `[214, 24, 24]` | 131,950 | 121 | Origins; with `[29, 168, 12]` |
| 1 | `[221, 120, 120]` | 5,624 | 4 | test V0 0100, 0103, 0115, 0117; with `[234, 118, 203]` |
| 2 | `[0, 255, 9]` | 2,207,756 | 856 | V0 |
| 2 | `[25, 191, 19]` | 420,422 | 524 | train S1 |
| 2 | `[29, 168, 12]` | 228,910 | 125 | Origins |
| 2 | `[28, 255, 0]` | 76,314 | 35 | Origins |
| 2 | `[0, 252, 0]` | 54,047 | 36 | test V0 |
| 2 | `[234, 118, 203]` | 7,865 | 4 | test V0 0100, 0103, 0115, 0117 |

No mask holds two colours of one id: a file has at most one red and one green, always one of the pairs in
the last column. The colour differs by annotation session, not by class, so the reds are one class and the
greens the other. 1,563 masks hold a red and a green, 20 one of the two, and 212 are all black.

**What the ids are.** 1 = traced in red, 2 = traced in green. The Zenodo description says CldU is the red
channel and IdU the green one. The raw tiles agree: where the mask is one of the first three reds the raw's
red sample is the stronger one in 1,481 of 1,562 files, and where it is one of the five greens the raw's green
sample is in 1,561 of 1,576 (means over the trace, per file). So id 1 is the CldU-labelled segment of a traced
fiber and id 2 the IdU-labelled one. The masks have no yellow.

**The pink and the magenta are an inference.** Neither the record nor the deposit says what
`[221, 120, 120]` and `[234, 118, 203]` mark. They occur in four test masks only, always together and with
no other colour, so they are that session's pair. `[221, 120, 120]` is also the red of annotator H4 in the
intergrader masks (17 files, there beside the pale green `[126, 234, 118]`). Under `[221, 120, 120]` the raw's
red sample is the stronger one in 4 of 4 files (mean R 168.0, G 142.4) and under `[234, 118, 203]` the green
one in 4 of 4 (R 142.6, G 176.9), as under the other reds and greens. The binding therefore reads them as ids
1 and 2 and says so in its `reasons`. Should they mark something else, they become entries 3 and 4.

**All-background masks.** 212 of the 1,795 masks are entirely black (170 train, 42 test). They are not tiles
without fibers: their raw tiles show fibers like the others (looked at `test/Origins/1556` and
`train/S1/0642`), and in every tile only some of the fibers are traced; ids 1 and 2 are 0.29% of all pixels.
Id 0 is "not traced", not "no fiber". They stay in the globs.

**Tested.**

- On the zip staged once (2,105,347,503 bytes through `io.fetch`), through the loader: every label plane
  (1,795), whole and as a random 256 x 256 region, equals the ids computed from the decoded file with numpy
  comparisons. Totals: id 1 2,470,160 px, id 2 2,995,314 px, as the table. `pair_urls` holds for both arrays
  and raises when given the other set's images.
- `harness smoke` in an empty workspace, by range from Zenodo: `ok`, raw (1536, 3, 1024, 1024) and
  (259, 3, 1024, 1024), labels (1536, 1024, 1024) and (259, 1024, 1024), no warnings, 2,435,329 bytes; 15 s
  on the first run and 4 minutes on a later one, when Zenodo answered 429 first.
- `harness crop --n 4`: four crops on train planes 880 and 725, two placed on an annotation; in `harness
  preview` the outlines lie on fibers of the raw. 5,096,606 bytes. `harness verify` reported only `crop.json
  has no licence` for each, the issue's record block having no licence.
- `harness describe --binding --planes 5`: `ok`; on the 8 planes with annotation 2 ids, each with 3 to 53
  components, as semantic ids look; test planes 129 and 181 are all background.
- With the issue's draft table (`[0,0,0]`, `[255,0,0]`, `[0,255,9]`, one entry each) the read of plane 0
  raises and lists `[29, 168, 12] 596 px (no id), [214, 24, 24] 422 px (no id)`.
- Not from real data, on files written for the purpose and served by the harness's test range server (19
  cases): stored and deflated members, a plain URL, one file (`yx`), z as an index and as a slice, an
  all-black mask, a mask of more than one strip, an unlisted colour and the table completed from its error, a
  photograph, a missing and a malformed `classes`, a colour in two entries, `pair_urls` that pair and that do
  not, a grey and an RGBA PNG, a file of another size, a file that is not a PNG, a glob that matches nothing,
  a file named twice.

Zenodo limits requests per client: during these runs most requests were first answered 429 and the harness
waited as the server asked, so the crop job took 4 minutes and the describe 12. A mask is about 2 kB in the
zip (17 kB at most; all 1,795 together 4.8 MB) and a raw tile about 1.2 MB, one request each.

The intergrader set (20 JPEG images, 80 masks by four annotators) is not bound; its masks use 8 colours, of
which only `[221, 120, 120]` occurs in the bound files.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
