# jpeg-png-zip-folder-class-glob-i945

The class of each picture of a zip of class folders, as a label: one z plane per picture file, filled with the
id that the binding gives the name of the folder the file lies in (`zyx`, `uint8`). It is the label of a raw
that `jpeg-png-zip-rgb-glob` reads from the same zip with the same glob, and it reads no pixel: the class is in
the member's name, the plane's size in the picture's header.

Written for `figshare-31033825-girvanella-boundstone-tiles` (issue #945): 27,345 tiles of 104x104 in
`images/dataset_<train|val|test>/<0-9>/<slab>_<nnnnn>.png`, the class of a tile being its folder's name. The raw
had a reader and the class had none: `jpeg-png-s3-list-class-canvas-i791` paints a folder's class on its
pictures but reads an S3 listing and refuses a zip, and the tile-class CSV snippets (`jpeg-tile-class-csv-i290`,
`jpeg-amfinder-zip-tiles-krokicki-414`) read a row/column table of the tiles of one large picture.

## What it reads

- **URLs.** As `jpeg-png-zip-rgb-glob`: each URL names one zip that holds pictures, a plain `<zip url>` or
  `<outer zip url>::<inner zip member>` for a zip nested in another (an outer member glob is expanded with
  `io.expand`). Several URLs are concatenated in binding order; a zip named twice and a URL with two `::` raise.
  Give the label the URLs of the raw it pairs with.
- **The planes.** The members of each zip that `glob` matches (`fnmatch`, `*` also crosses `/`), folder entries
  left out, sorted by name as strings within a zip. This is the rule and the order of `jpeg-png-zip-rgb-glob`,
  so with the raw's URLs and glob plane k of the label belongs to plane k of the raw. Names are taken as they
  are: spaces, parentheses and commas (`images/dataset_train/9/(edit) Unit 1 1-2(4,1)_12868.png`) need nothing.
- **The class of a file** is the name of the folder that holds it directly: `9` for
  `images/dataset_train/9/a.png`, whatever lies above. `classes` maps that name to an id from 1 to 255, and the
  file's plane holds the id at every pixel.
- **The size of a plane** is the height and width of the first file. Every other file must have the same, as
  it must for the raw; one that differs raises when its plane is read, naming the file and both sizes. The
  size is read from the picture's header, told to be a PNG or a JPEG by its first bytes and not by its name: a
  PNG's IHDR (the first 24 bytes) or a JPEG's frame header (SOFn, found by walking the segments before it). A
  file that is neither raises and names itself.
- **macOS sidecars are never planes.** A zip made on macOS holds, beside each `images/9/a.png`, an AppleDouble
  file `__MACOSX/images/9/._a.png`: no picture, with a picture's name ending and in a folder of the class's
  name. A glob that matches a sidecar (anything under `__MACOSX/`, a `._*` file, `.DS_Store`) raises at open,
  with the number matched, examples and what the zip holds, instead of leaving them out silently: the paired
  raw would have them as planes (and raise when it reads one), so the two arrays would no longer line up.
- `axes` `zyx`, `shape` `(files, height, width)`, `dtype` `uint8`, `access` `plane`, `voxel_size_nm` `None` (a
  JPEG's JFIF density and a PNG's pHYs are print sizes). The z axis is a stack of separate pictures in name
  order, not depth.

`open_array` reads each zip's directory and the header of the first file. `read` reads the header of the file
of each plane it is asked for, once (a deflated member is inflated only as far as the header), checks its size
and returns the region asked for, filled with the id; the plane is not built to cut the region from it. A zip
that `io.open` can read by range is read that way (a header costs the 1 MiB block it lies in, which the raw's
read of the same plane needs too); a deflated inner zip, or a server that ignores Range, is staged whole with
`io.fetch`.

## Params, and how each is chosen

None needs `harness describe`: bind without a param, or with one that does not fit, and the error of `harness
smoke` says what the zip offers.

- `glob` (needed): the paired raw's glob, anchored at the pictures' top folder (`images/dataset_*/*/*.png`).
  Bound without it, or with a pattern that matches nothing, the error lists the zip's folders with the number
  of files in each (up to 40), the name endings, the first names, and the number of macOS sidecars it holds,
  e.g. `... holds 27345 files (and 27386 macOS sidecar files, __MACOSX/... , ._* and .DS_Store, which are no
  pictures), in the folders 'images/dataset_test/0/' (435 files), 'images/dataset_test/1/' (1380 files), ...;
  name endings: png x27345; e.g. 'images/dataset_test/0/(cali.) 20150212 HXND 2-3 (1)_06288.png', ...`.
- `classes` (needed): folder name -> id, 1 to 255. Names are text, so a folder named `0` is written `'0'`, in
  quotes. 0 is "no class" to the harness, so a class the deposit calls 0 gets another id (the example adds 1 to
  every name). Bound without it, or with a mapping that lacks a folder name, the error lists every folder name
  the glob's matches lie in with its number of files: `the 27345 files that params.glob
  'images/dataset_*/*/*.png' matches lie in folders named '0' (2171 files), '1' (6900 files), ..., '9' (13591
  files)`. The mapping may name folders the glob does not reach, so one mapping serves the labels of several
  globs or zips.
- `count` (optional): the number of planes the array must have, the paired raw's `count`; open fails on another
  number.

The snippet is declared with no required param so that the loader lets it open and say these things.

## What the example was tested on

`examples/figshare-31033825-girvanella-boundstone-tiles.yaml`: figshare 31033825, `images.zip`
(`files/60892339`, 589,243,859 B), one raw (`jpeg-png-zip-rgb-glob`, `zcyx (27345, 3, 104, 104)`) and its label
(`zyx (27345, 104, 104)`), classes `'0'`..`'9'` -> 1..10.

Read from a download of the two zips, apart from the snippet:

- `images.zip` has 54,765 entries: the 27,345 tiles, 27,345 `__MACOSX/.../._*.png` sidecars of 255 B, 4
  `.DS_Store` files, 37 more `__MACOSX` sidecars (of the folders and of the `.DS_Store` files) and 34 folder
  entries. The glob matches the 27,345 tiles and nothing else.
- Every tile is an 8-bit RGB PNG (colour type 2, not interlaced) of 104x104, a deflated member of 303 to
  26,993 B. (The deposit's README.md says 114 x 114; no file is.)
- `labels.zip::labels/dataset_labels.csv` (`filepath,label,subset`) has 27,345 rows that name exactly the
  27,345 tiles; in every row `label` is the tile's class folder and `subset` its `dataset_<split>` folder. The
  table says nothing the folder names do not, which is why the snippet does not read it.

Read through the snippet:

- All 27,345 label planes, from the downloaded zip behind a range server: each is 104x104 and holds, at every
  pixel, 1 + the CSV's label of the file at that place in the sorted names. Planes per id: 1: 2,171, 2: 6,900,
  3: 129, 4: 811, 5: 1,309, 6: 65, 7: 810, 8: 157, 9: 1,402, 10: 13,591 (the CSV's tiles per label).
- The order of the files was compared with the list `jpeg-png-zip-rgb-glob` builds for the same URL and glob
  (identical), and 402 raw planes (the first, the last, the record's sample tile and the rest drawn at random) with
  a separate decode of the member at that place; each of their label planes held that member's class.
- From `ndownloader.figshare.com`: `harness smoke` (8.3 MB fetched, most of it the zip's directory),
  `harness crop --n 4` (4 made, none rejected for content or for lack of a label, 12.5 MB) and `harness
  verify` on those crops: 4 of 4 pass once the record names a licence. The issue's Record block has none, so
  with it alone `crop.json has no licence` is verify's one complaint; that is the record's, not a reader's.

Synthetic zips over the harness's range server covered what the deposit does not have: JPEGs (a long APP1
segment before the frame header, a JPEG named `.png` and a PNG named `.jpg`, files cut short), a file of
another size, a file that is no picture, a file at the zip's root, a glob that matches sidecars, every
missing or unfit param, stored and deflated nested zips, several URLs, and a server that ignores Range.

## Known limits

- **The label is a class of the whole picture.** Every pixel of a plane holds the id; nothing inside a tile is
  outlined, and a crop's label is one flat value.
- **Ids carry no names.** The names of the deposit's classes 0-9 are in the paper, not in the files; the
  binding's `classes` is the only place where a folder's name meets its id.
- **Only the parent folder's name is a class.** A deposit that keeps the class higher up the path, in the
  file name or in a table needs another snippet. Two folders of one name under different parents
  (`dataset_train/9`, `dataset_val/9`) are one class; a file at the zip's root raises.
- **One height and width per array**, as for the raw: a set of several sizes is bound as one array per size,
  each with a glob that matches its files only. There is no `numbers` param as `jpeg-png-zip-rgb-glob` has, so
  a raw whose files are chosen by number has no label here.
- **Sizes are checked plane by plane.** Only the first file's header is read at open; a file of another size,
  or one that is no picture, raises when its plane is read.
- **The picture is not decoded.** The label states a file's height and width, not that it decodes: a damaged
  picture, or one the raw refuses (a grey JPEG, an RGBA PNG whose alpha is not opaque), still gets its plane
  here, and the raw raises on it.
- **At most 255 classes** (`uint8`).
- Read by range, the first read of a plane costs the 1 MiB block its file starts in; reading every plane of
  the example costs the zip's size (589 MB) and took 205 s from a local server.
- JPEG files, nested zips, several zips in one array and a server without Range were exercised on synthetic
  data only; the example is PNG tiles in one plain zip URL with deflated members.
