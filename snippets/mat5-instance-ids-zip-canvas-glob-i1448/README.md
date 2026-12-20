# mat5-instance-ids-zip-canvas-glob-i1448

Reads **instance id maps stored as MATLAB v5 MAT-files**, one map per file, members of a zip, as one label
array with one file per z plane (`zyx`). It was written for maps that

- hold **ids as an integer variable** (`inst_map`, int32: 0 background, 1..N objects, hundreds of them per
  file), which are returned as stored, in the variable's own integer type;
- **differ in height and width** from file to file, as the pictures they belong to do; and
- lie in a zip on **a host that limits requests** (www.kaggle.com), so that open and read ask for little.

| | |
|---|---|
| urls | each names one zip: `<zip url>`, or `<outer zip url>::<inner zip member>` (an outer member glob is expanded with `io.expand`) |
| planes | the members `glob` matches, sorted by member name as strings; folder entries are left out |
| axes, dtype | `zyx` (z is there for one file too); the variable's integer class, one of int8 ... uint64 |
| values | the file's values, unchanged |
| voxel size | `None`: a MAT-file variable states none |
| access | `plane`: any region of a plane costs inflating that file's variable; the last map read is kept |

`mat5-class-mask-zip-canvas-glob-i1177` reads the same layout as uint8 class ids (0 to 255, and masks written
as `double`); this snippet is for ids beyond that, and converts nothing.

## The file

A level 5 MAT-file (`MATLAB 5.0 MAT-file, Platform: ...`, as `scipy.io.savemat` and MATLAB `-v5`/`-v7` write
it): a 128-byte header, then one element per variable, zlib-compressed or not. It is parsed here with `struct`,
`zlib` and numpy; scipy is not on the allowlist. A v7.3 MAT-file (HDF5), a big-endian file and anything else
raise, with the file's first bytes.

`key` names the variable. It must be a real 2-D array of an integer class (int8, uint8, int16, uint16, int32,
uint32, int64, uint64; a logical array is a uint8 one), at least 1x1. Rows are y and columns are x: MATLAB
stores columns first and the values are put back in that order, so the plane is the matrix as MATLAB and
`scipy.io.loadmat` show it. A file that lacks the variable raises with the variables it holds, each with class
and dimensions; a double, single, char, cell, struct, sparse, complex or N-D variable raises saying what it is.
Other variables in the file are skipped: only their first 4096 bytes are inflated, to learn their names.

**Values and type.** The array's dtype is the variable's class and the values are the file's: none is
converted, renumbered, clipped or checked against a range, so ids above 255 or 65535 and negative values come
out as they are. Where a writer stored the values of an integer class in a narrower integer type (MATLAB does
that when they fit), they are widened to the class, the same numbers. Every file of one array must hold the
variable in the same class; one that does not raises at read, naming its class. A variable of a floating-point
class is not for this snippet: a label is of an integer type, and choosing one for floats is a conversion.

## Params

- **`glob`**: `fnmatch` pattern over the member names of each zip (`*` also crosses `/`), e.g.
  `lizard_labels/Lizard_Labels/Labels/*.mat`. The pattern is a param and not a `::<glob>` part of the URL so
  that the URL is the zip, the same URL as the raw array's. A URL with two `::` raises with that explanation.
  **Without `glob`, or with one that matches nothing, open raises and lists the zip's folders** with the number
  of files of each extension: `lizard_images#/Lizard_Images#/ (238 .png in 2 folders);
  lizard_labels/Lizard_Labels/Labels/ (238 .mat); overlay/Overlay/ (238 .jpg); lizard_labels/Lizard_Labels/
  (1 .md, 1 .csv, 1 .py)`. Folders that differ only in their numbers are one line with each number written `#`,
  `__MACOSX` folders last. Anchor the pattern at the folder.
- **`key`**: the variable's name. **Without it open raises with the variables of the first matched file**:
  `... consep_1.mat holds 'inst_map' (int32 [500, 500]), 'id' (int32 [528, 1]), 'class' (uint8 [528, 1]),
  'bbox' (int32 [528, 4]), 'centroid' (double [528, 2])`. The id map is the one with a picture's shape.
- **`canvas: [height, width]`**: the shape of every plane. A map of `h x w` occupies rows
  `(height - h) // 2` to `+ h` and columns `(width - w) // 2` to `+ w`, unchanged; every other pixel is 0. This
  is the rule by which `jpeg-png-zip-sizes-glob-i565` places a picture on its `canvas`, so with the raw array's
  canvas a map lies on its picture. A map higher or wider than the canvas raises when `read` reaches it, naming
  the file; nothing is cropped. **Without `canvas`** open reads every matched file (each member whole, of
  which only the first 4096 bytes of each variable are inflated further): maps of one size are the array as
  they are, with nothing added, and where they differ open raises with what the files offer, `the 7 files
  matched have 6 different sizes [height, width]: [50, 50] has 2 (the first is ...); ... The canvas that holds
  them all is [151, 150], of which 77% would be fill`. That is the canvas the pictures' reader names too, when
  maps and pictures agree in size.
- **`pictures`**: `fnmatch` pattern, over the same zip, for the pictures the maps belong to: the glob of the
  raw array the label pairs with. It makes the pairing something the snippet checks instead of something two
  sort orders are trusted to give:
  - at open, from the zip's directory: the pictures sorted by member name and the maps sorted by member name
    must have the same file stems (file name without folders and without its last extension) in the same
    order. If not, open raises with the maps that have no picture and the pictures that have no map, with the
    stems that name two files, or with the first plane at which the two orders differ;
  - at read: the map must have the height and width its picture's header states (a PNG's IHDR, a JPEG's frame
    header, told apart by the first bytes; only those are inflated). A map of another size raises with both
    sizes: it is not resized, transposed or padded to fit.

  Left out, a map is tied to a picture by nothing but the order of the names. The pictures must be JPEG or PNG
  members of the same zip; for other pictures leave the param out.
- **`dtype`**: the variable's integer class, as the `key` error lists it (`int32`). It is a statement about
  the files, not a conversion: with it open need not read a file to know the array's type, and a file whose
  variable is of another class raises at read. Left out, open reads the first matched file and takes its
  variable's class.
- **`staged: true`** takes the zip whole with one `io.fetch` at open; every map and header is then read from
  that local file. It changes no value. A zip that cannot be read by range (a deflated inner zip, a server
  ignoring Range) is staged whatever the param says.

## Choosing params

Nothing here needs `harness describe`: the snippet's own errors say what the zip and the files offer.

1. Bind the zip's URL with no params and run `harness smoke`: the error lists the folders. Choose `glob`,
   anchored at the maps' folder.
2. Smoke again: the error lists the first file's variables with their classes. Choose `key`, and give its
   class as `dtype`.
3. Give the **raw array's canvas** as `canvas` and the raw array's glob as `pictures`. (Without `canvas`, maps
   of one size pass, and maps of several raise with the sizes and the canvas; that reads every file.)

## Requests

What a host that limits requests is asked for, with the zip read by range (the default):

- **open**, with `canvas` and `dtype`: the zip's size and its directory, nothing else; the stems are checked
  from the directory. Without `dtype`, one map more. Without `canvas`, every map.
- **read**: at most two requests per plane, whatever the size of the box and however many boxes of that plane
  follow: one for the map (its local header and data are asked for in one read; zipfile alone asks for them one
  after the other, two requests where they lie in different 1 MiB blocks) and, with `pictures`, one for the
  first 128 KiB of its picture. Either is no request when the job already holds the blocks: maps are small and
  neighbours in the zip, so one block often holds several, and the picture's first block is held once the raw
  array has read that plane.

A read returns the box it is asked for: the map is inflated once (it is one zlib stream, or one deflated
member), kept while its plane is being read, and only the box is built, never the canvas.

## What the fill means (`canvas` only)

- The 0 around a map is not data, and it reads as background. It cannot be told from a map's own 0 by its
  value, only from the map's height and width. The raw array is 0 there too.
- The harness draws crops anywhere on the canvas, so a crop may show a strip of picture and map beside fill.
- The planes are independent files. z is the order of the member names; position on the canvas means nothing,
  and the ids start again in every file: id 7 of one plane is not id 7 of the next.

## Tested on

`kaggle-lizard-colon-nuclei-instance-segmentation`: the Kaggle archive of `aadimator/lizard-dataset`
(786.5 MB, 717 members, all deflated), 238 `lizard_labels/Lizard_Labels/Labels/<source>_<n>.mat` beside 238
`lizard_images[12]/Lizard_Images[12]/<source>_<n>.png` (16 consep, 64 crag, 69 dpath, 61 glas, 28 pannuke).

- Each MAT-file read holds five uncompressed variables: `inst_map` (int32, the picture's height and width),
  `id` (int32, N x 1), `class` (uint8, N x 1), `bbox` (int32, N x 4) and `centroid` (double, N x 2). The maps
  are 1.1 GB unpacked and 28 MB in the zip (the largest member 537 KB), in one run of the zip.
- `harness smoke` on the example binding: ok, no warnings, raw `[238, 3, 2175, 2145]`, label
  `[238, 2175, 2145]` int32 (the record's dtype), 2,209,516 bytes.
- `harness crop --n 4` on the same binding: four crops, two of them placed on an annotation, 11,646,700 bytes;
  in the previews the outlines of the ids lie on the nuclei.
- Read whole through the snippet, the ordinary one first and then the large one: plane 0, `consep_1` (500x500, at
  row 837, column 822; 528 ids, 21% of the map nonzero) and plane 16, `crag_1` (1516x1509, at row 329, column 318;
  899 ids). Both equal the map decoded by a separate, minimal MAT reader and placed on the canvas, and are 0 outside
  it; the ids found are exactly the file's `id` variable; for every id the rows and columns it covers are the file's
  `bbox` (528 of 528, 899 of 899), and the mean column and row of each of the first 200 ids are the file's
  `centroid`, which holds only for the map the right way round. The raw plane of `jpeg-png-zip-sizes-glob-i565` is
  nonzero in exactly the box the map occupies, and the picture is darker under the ids than beside them by 43 grey
  levels (`consep_1`) and 29 (`crag_1`); for the square `consep_1` none of the map's seven other orientations
  reaches 5.
- Requests in that run: open took the zip's size and directory (112,364 bytes); each of the two label planes
  took one request of one block, the rest of what it needed lying in blocks already held (`consep_1.mat` had
  been read for the `key` error above), and the two planes of the raw one request more. www.kaggle.com refused
  some of the requests it was sent, which the harness repeated; six in all reached storage.googleapis.com.
- Synthetic zips over a local range server (not part of this directory): compressed and uncompressed
  variables, every integer class, a logical array, values stored narrower than their class, boxes with steps,
  single rows and columns, negative indices and z ranges against numpy indexing of the canvas, `staged`, and each
  error above.

## Known limits

- One variable per file, one file per plane, 2-D only. A file holding a stack, a struct of maps, or one
  variable per class is another snippet's.
- Integer classes only, and one class per array. A map stored as `double` is not read; no value is remapped.
- The other variables of a file are not presented: for the example, which class each nucleus has (`class`, one
  number per id) is not in this array.
- No `size` param: maps of differing sizes are read on a canvas, not as one array per size.
- With `canvas` and `dtype`, nothing is checked at open but the names: a file that is not a MAT-file, lacks the
  variable, holds it in another class, is larger than the canvas or differs from its picture in size raises
  when `read` reaches it, naming the file.
- Without `canvas`, open reads every matched member whole: few requests where the maps are neighbours in the
  zip (28 MB for the example), but all of them inflated (1.1 GB there).
- `pictures` reads JPEG and PNG headers only, in the same zip as the maps; a JPEG's EXIF orientation is not
  applied (nor does the picture snippet apply it).
- Each map is inflated whole and held while its plane is read (`h x w` values of the class; 9 MB for the
  largest of the example), and its member's packed bytes are read twice from the job's blocks.
- The request counts are those of the harness's 1 MiB blocks, which a zip read by range is kept in; a host
  that refuses requests is asked again by the harness, not by this snippet.
