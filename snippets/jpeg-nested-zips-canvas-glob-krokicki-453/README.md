# jpeg-nested-zips-canvas-glob-krokicki-453

Reads colour JPEGs that **differ in height and width** and lie in **zips nested in zips, to any depth**, as one
array: one picture per z plane, red, green and blue as the c axis (`zcyx`, `uint8`). It is
`jpeg-png-zip-canvas-glob-krokicki-65` (a canvas for pictures of many sizes, chosen by glob from one zip) for a
deposit whose pictures are not members of the zip a url can name but of zips inside it, and of zips inside
those. JPEG only.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). A picture's pixels sit unchanged in the centre of its plane; the rest of the
plane is 0. See *What the fill means*.

- **URLs.** Each URL names one zip: a plain `<zip url>`, or `<outer zip url>::<member zip>`. An outer member glob
  (`<outer zip url>::Dataset Cplt/*.zip`) is expanded with `io.expand` and stands for every zip it matches.
  Several URLs are concatenated in binding order, and a zip named twice raises. A URL has at most one `::`,
  because that is what `io` (and the harness's `fetch` and `stage`, which fetch every binding URL) can name; a URL
  with two raises and says that the rest of the chain goes in `glob`.
- **The walk.** Below the URL's zip, every member whose name ends in `.zip` (any case) is a nested zip: it is
  opened and its members are walked in the same way, to 16 levels. Such a member is never a picture, and one
  that is not a zip raises. **macOS entries are left out everywhere**: any member under a `__MACOSX/` folder, any
  `.DS_Store`, any file whose name starts with `._` (so `__MACOSX/Culicoides/._26.zip`, which is not a zip, is
  not opened). Folder entries are left out too.
- **`glob`** picks the pictures: an `fnmatch` pattern (case-sensitive) over each file's **chained path** below
  the URL's zip, which is the member names of the nested zips and of the file joined by `::`. The URL's own zip
  is not part of it. For the URL `...::Dataset Cplt/Muscidae.zip` a picture's chained path is
  `Muscidae/Haematobia.zip::Haematobia/120.zip::120/3186.jpg`. `*` also crosses `/` and `::`, so:
  - `*.jpg` matches the JPEGs at every depth;
  - `*.zip::*.zip::*.jpg` matches only those two nested zips deep or more;
  - `Psychodidae/Phlebotomus.zip::*.jpg` matches those of one nested zip.

  Matches are sorted by chained path as strings within each URL, and each is one z plane. Nested zips are walked
  only where the pattern's start, up to its first wildcard, lets a match lie, so the last pattern above opens no
  other genus zip. **Without `glob`, or with one that matches nothing, open raises and lists what the tree
  holds**: the totals by extension, and the folders of every zip as chained paths with the number of files of
  each extension (`'Muscidae/Haematobia.zip::Haematobia/120.zip::120/' (4 .jpg); 'Muscidae/Haematobia.zip::
  Haematobia/120/' (4 .jpg)`), which is what the pattern is chosen from. The listing walks every nested zip.
- **`canvas: [height, width]`**. The shape of every plane: the largest height and the largest width among the
  array's pictures. A picture of `h x w` occupies rows `(height - h) // 2` to `+ h` and columns
  `(width - w) // 2` to `+ w`; every other pixel is 0. A picture higher or wider than the canvas raises when
  `read` reaches it, naming the file and its size: nothing is ever cropped. **Without `canvas`, open measures
  it**: it reads the frame header of every matched file (the member's first bytes are inflated, never the
  picture) and raises with what it found: the number of files, the range of heights and widths, the highest and
  the widest file, how many are colour and how many grey, and the canvas that holds them all, e.g. `... so the
  canvas that holds them all is [1084, 1600]`. Put that in the binding; with `canvas` given, open reads the
  zips' directories and no file.
- **Files.** A JPEG by its first bytes (`FF D8 FF`), baseline or progressive, 8 bit, three samples as
  `imagecodecs.jpeg_decode` returns them (YCbCr is converted to RGB by libjpeg) or one sample (grey, given as
  R = G = B). A four-sample (CMYK) or 12-bit JPEG raises, at read and at measuring. Anything else that the glob
  matches raises with the file's first bytes.
- **Axes.** Always `zcyx`, c = 0, 1, 2 for red, green, blue; `z` is there for one picture too. The z axis is a
  stack of independent pictures in path order, not depth. **dtype** `uint8`. **Voxel size:** `None`; a JPEG's
  JFIF density is a print size.
- **Access.** `plane`: a picture is decoded whole whatever the region. The last plane built is kept, so the
  three c planes of one picture cost one decode.

## How the zips are read

- **The URL's zip** is read by range when `io.open` can (a plain URL, a stored member of an outer zip): its
  directory at open, members as they are needed. A deflated member of an outer zip, or a server that ignores
  Range, raises `NeedsFetch` and the zip is staged whole with `io.fetch`.
- **A zip nested in it** that its parent stores (no compression) is read in place, through the parent's file: no
  copy, and by range if the parent is.
- A nested zip that its parent **deflates** has no random access. Directly below a plain URL's zip, where `io`
  can name it (`<zip url>::<member>`), it is staged whole on disk with `io.fetch`. Deeper, where `io` cannot, it
  is **inflated into memory** (zipfile checks its CRC).
- One URL's tree keeps up to 3 GiB of inflated zips and 64 open nested zips, least recently used first out; a
  zip the read in hand passes through is never let go, and a zip let go is inflated again when it is wanted.
- **Open has to see every directory**, so it opens every nested zip the glob can reach. Where those are
  deflated, that inflates all of them once, whatever is read afterwards.

## What the fill means

- The 0 around a picture is not data. A picture may hold real 0 pixels too (the example's wings are photographed
  on black), so the fill cannot be told from data by its value; the picture's extent can be recomputed from its
  height and width only.
- The harness draws crops anywhere on the canvas. A crop therefore shows a picture, or a part of it, possibly
  with black around it, and its intensity stretch includes the fill. A crop that holds no picture pixel is
  constant and the harness's content filter drops it. Pictures sit in the centre so that a box drawn at random
  is likely to reach one.
- Keep the canvas tight: the largest height and the largest width, no more. One large picture makes every other
  plane mostly fill. Pictures can be divided into arrays by URL (one member zip each) and by glob (one nested
  zip or folder each), each array with its own canvas.
- The planes are independent pictures. z is the order of the chained paths, and position on the canvas means
  nothing.

## Choosing params

Nothing here needs `harness describe` or `harness list` (which does not descend into a nested zip): the
snippet's own errors say what the tree offers.

1. Bind the zip's URL with no params and run `harness smoke`: the error lists the folders of every nested zip
   with the files in them. Choose `glob` from it. Look for the same pictures listed twice (a folder beside the
   zip of that folder) and choose a pattern that takes one of the two.
2. Run smoke again with `glob` and no `canvas`: the error gives the sizes found and the canvas.
3. Give `canvas` and run smoke a third time. A canvas that is too small cannot give a wrong plane, only an
   error naming the first picture that does not fit.

## Known limits

- The fill, above. A set whose pictures share one shape and lie in one zip belongs to `jpeg-zip-glob`.
- **Memory.** A deflated zip that `io` cannot name is held in memory, up to 3 GiB per URL plus the zip being
  inflated. In the example the largest is 1.73 GB (`Psychodidae/Phlebotomus.zip`) and a job that opens all six
  arrays peaks at 4.15 GB, under the harness's 10 GB limit. A nested deflated zip larger than the job's memory
  cannot be read (`MemoryError`); nothing can be written to disk outside `io`.
- **Open costs the walk**: every deflated zip on the way to a match is fetched or inflated at open, before any
  picture is asked for. In the example that is all 2.55 GB of the deposit for the six arrays (75 s from
  figshare; 15 s once the family zips are in the job's cache, most of it inflating Psychodidae's nested zips).
- A nested zip is recognised by its name (`.zip`), not by its bytes: a zip under another extension is a file to
  the glob, and a `.zip` member that is not a zip raises unless the pattern's literal start keeps the walk away
  from it.
- With `canvas` given, nothing about the pictures is checked at open: a picture larger than the canvas, a file
  that is not a JPEG, or a JPEG of a kind not read raises when `read` reaches it. The measuring open (no
  `canvas`) checks all three for every file.
- A zip read in place (stored in its parent) is not CRC-checked as a whole; each member read from it is.
- The same picture stored twice below one URL is two planes if the glob matches both; the snippet does not
  compare files.
- JPEG is lossy: values carry compression noise. An EXIF orientation is not applied (pixels are as stored).
- Each picture is decoded whole and each plane is a full canvas in memory (`3 x height x width` bytes); reading
  a z range stacks that many canvases.
- No labels: this snippet reads pictures only. Classes given by folder names or by a table have no
  representation in the binding format.
- Stored nested zips (read in place, by range), a plain URL whose member zips are fetched one by one, a server
  without Range, grey JPEGs, files that are not JPEGs, more than 16 levels and the letting go of zips under a
  small limit were exercised on synthetic data only. The example holds deflated zips at every level below
  member-zip URLs, and three-sample JPEGs (2,397 progressive, 2 baseline).

## Example

`examples/figshare-24444937-diptera-wing-interference-patterns.yaml`: wing interference patterns of Diptera
(figshare 24444937), one `Dataset Cplt.zip` (2.55 GB) of six family zips, each holding genus zips, each holding
class zips, each holding `<class>/<picture number>.jpg`. Every level is deflated. One raw per family zip, glob
`*.zip::*.zip::*.jpg`, 2,399 pictures in all (the record's `n_items`):

| raw | family zip | pictures | height | width | canvas | fill |
|---|---|---|---|---|---|---|
| 0 | Calliphoridae (21 MB) | 34 | 397-770 | 837-1462 | [770, 1462] | 37% |
| 1 | Ceratopogonidae (12 MB) | 28 | 392-694 | 1029-1548 | [694, 1548] | 43% |
| 2 | Culicidae (243 MB) | 646 | 224-566 | 748-1574 | [566, 1574] | 53% |
| 3 | Muscidae (7 MB) | 4 | 634-758 | 1280-1382 | [758, 1382] | 8% |
| 4 | Psychodidae (2.25 GB) | 1,668 | 324-1084 | 856-1600 | [1084, 1600] | 47% |
| 5 | Tabanidae (12 MB) | 19 | 477-596 | 1150-1486 | [596, 1486] | 18% |

`Muscidae/Haematobia.zip` holds its four pictures twice: in `Haematobia/120.zip` and loose in `Haematobia/120/`
(the same bytes). The glob takes the zipped ones, as in every other family; `*.jpg` would give 8 planes there
and 2,403 in all.

What was tested:

- The snippet's own errors, run with `harness smoke` on bindings without `glob` and then without `canvas`, gave
  each family's folders and the six canvases above.
- The family zips were walked separately (plain `zipfile` recursion over the staged files) and all 2,399
  pictures decoded; every plane read through the snippet holds its file's pixels at rows `(H - h) // 2`, columns
  `(W - w) // 2` and 0 elsewhere, with no difference, and so do 12 planes per family read in random order. All
  are three-sample, 8 bit, values 0 to 255; no file has an EXIF orientation other than 1.
- From figshare through the harness's `io`, in a fresh workspace: `harness smoke` ok with the six shapes
  (2,549,960,571 bytes fetched, 75 s), then `harness crop --n 4` twice (4 crops each, one box rejected for
  content) and `harness verify` on them, whose only finding is that the record block used for the test carries
  no licence. The crops show wing membrane and hairs on black.
- Synthetic trees over the harness's range server cover the rest: deflated and stored zips at every level and
  mixed, read from a member URL and from a plain URL, regions, the errors and their lists, macOS entries,
  duplicates, pruning by the pattern's start, URL globs, a server without Range, zips let go and opened again.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
