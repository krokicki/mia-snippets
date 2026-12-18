# mat5-class-mask-zip-canvas-glob-i1177

Reads **class masks stored as MATLAB v5 MAT-files**, one mask per file, members of a zip, as one label array
with one file per z plane (`zyx`, `uint8`). It was written for masks that

- are saved from MATLAB as `double` (a label must be of an integer type), and
- **differ in height and width** from file to file, as the pictures they belong to do.

| | |
|---|---|
| urls | each names one zip: `<zip url>`, or `<outer zip url>::<inner zip member>` (an outer member glob is expanded with `io.expand`) |
| planes | the members `glob` matches, sorted by member name as strings; folder entries are left out |
| axes, dtype | `zyx` (z is there for one file too), `uint8` |
| values | the file's values, each checked to be a whole number from 0 to `max_id` (255 by default) |
| voxel size | `None`: a MAT-file variable states none |
| access | `plane`: any region of a plane costs inflating that file's variable; the last plane built is kept |

## The file

A level 5 MAT-file (`MATLAB 5.0 MAT-file, Platform: ...`, as MATLAB `-v5`/`-v7` and `scipy.io.savemat` write it):
a 128-byte header, then one element per variable, each usually zlib-compressed. It is parsed here with `struct`,
`zlib` and numpy; scipy is not on the allowlist. A v7.3 MAT-file (HDF5), a big-endian file and anything else
raise, with the file's first bytes.

`key` names the variable. It must be a real 2-D array of a numeric class (double, single, int8 ... uint64; a
logical array is a uint8 one), at least 1x1. Rows are y and columns are x: MATLAB stores columns first and the
values are put back in that order, so the plane is the matrix as MATLAB shows it. A file that lacks the variable
raises with the variables it holds, each with class and dimensions; a char, cell, struct, sparse, complex or
N-D variable raises saying what it is. Other variables in the file are skipped: only their first 4096 bytes are
inflated, to learn their names.

**Values.** MATLAB writes a `double` array whose values are all small whole numbers in a narrower stored type
(uint8 in the example's files) under the class `double`; `scipy.io.savemat` writes the eight bytes of each. Both
are read, and whatever the class and stored type every value is checked: a value that is not a whole number
(NaN included), is negative, or is above `max_id` raises at read, naming the file and the values it holds (the
first 12 distinct ones). Nothing is rounded, clipped or mapped. The array is always `uint8`, declared at open
without reading a value, so class ids above 255 are not for this snippet.

## Params

- **`glob`**: `fnmatch` pattern over the member names of each zip (`*` also crosses `/`), e.g.
  `trainset/mask/*.mat`. The pattern is a param and not a `::<glob>` part of the URL so that the URL is the zip:
  one zip is one download, shared with a raw array that names the same URL, where a member glob would be one
  request per mask. A URL with two `::` raises with that explanation. **Without `glob`, or with one that matches
  nothing, open raises and lists the zip's folders** with the number of files of each extension
  (`trainset/image/ (589 .png, 142 .jpg); trainset/mask/ (731 .mat)`); folders that differ only in their numbers
  are one line with each number written `#`, `__MACOSX` folders last. Anchor the pattern at the folder.
- **`key`**: the variable's name. **Without it open raises with the variables of the first matched file**:
  `... train001_Da382.mat holds 'mask' (double [2000, 2000])`.
- **`canvas: [height, width]`**: the shape of every plane. A mask of `h x w` occupies rows
  `(height - h) // 2` to `+ h` and columns `(width - w) // 2` to `+ w`, unchanged; every other pixel is 0. This is
  the rule by which `jpeg-png-zip-sizes-glob-i565` places a picture on its `canvas`, so with the raw array's canvas a mask lies on its picture. A mask higher or wider than the
  canvas raises when `read` reaches it, naming the file; nothing is cropped. With `canvas`, open reads the zip's
  directory only. **Without `canvas`** open reads the variable header of every matched file (the file's bytes,
  of which only the first 4096 of each variable are inflated): masks of one size are the array as they are, with
  nothing added, and where they differ open raises with what the files offer, `the 731 files matched have 608
  different sizes [height, width]: [2000, 2000] has 119 (the first is ...); ...; and 596 more sizes. The canvas
  that holds them all is [2000, 2000], of which 53% would be fill`.
- **`pictures`**: `fnmatch` pattern, over the same zip, for the pictures the masks belong to: the glob of
  the raw array the label pairs with. It makes the pairing something the snippet checks instead of something
  two sort orders are trusted to give:
  - at open, from the zip's directory: the pictures sorted by member name and the masks sorted by member name
    must have the same file stems (file name without folders and without its last extension) in the same
    order. If not, open raises with the masks that have no picture and the pictures that have no mask, with the
    stems that name two files, or with the first plane at which the two orders differ;
  - at read: the mask must have the height and width its picture's header states (a PNG's IHDR, a JPEG's frame
    header, told apart by the first bytes; only those are inflated). A mask of another size raises with both
    sizes: it is not resized, transposed or padded to fit.

  Left out, a mask is tied to a picture by nothing but the order of the names. The pictures must be JPEG or PNG
  members of the same zip; for other pictures leave the param out.
- **`max_id`**: the largest class id a mask may hold, 1 to 255, 255 by default. Give the number the dataset
  states (6 for classes 0 to 6): a file with a larger value then raises with its values instead of producing a
  class nobody defined.
- **`staged: true`** takes the zip whole with one `io.fetch` at open; every mask and header is then read from
  that local file. By default the zip is read by range: its directory at open, then about one request per mask
  read, one more per picture header with `pictures`, and without `canvas` one per matched file at open. Give
  `true` where the raw array of the same zip is staged (the zip is then fetched once for both) or where the host
  limits requests (zenodo.org answered most range requests with 429 when the example was matched), and the zip
  fits the byte cap. It changes no value. A zip that cannot be read by range (a deflated inner zip, a server
  ignoring Range) is staged whatever the param says.

## Choosing params

Nothing here needs `harness describe`: the snippet's own errors say what the zip and the files offer.

1. Bind the zip's URL with no params (`staged: true` where the raw is staged) and run `harness smoke`: the error
   lists the folders. Choose `glob`, anchored at the masks' folder.
2. Smoke again: the error lists the first file's variables. Choose `key`.
3. Smoke again. Masks of one size: it passes. Else the error lists the sizes and names the canvas; give the
   **raw array's canvas** as `canvas` (it is the same one when masks and pictures agree in size, which `pictures`
   checks).
4. Give `pictures` the raw array's glob, and `max_id` where the dataset states its classes.

## What the fill means (`canvas` only)

- The 0 around a mask is not data, and it reads as class 0. Where class 0 means "background" or "other" the
  fill agrees with it; it cannot be told from a mask's own 0 by its value, only from the mask's height and width.
  The raw array is 0 there too.
- The harness draws crops anywhere on the canvas, so a crop may show a strip of picture and mask beside fill.
- The planes are independent files. z is the order of the member names; position on the canvas means nothing.

## Tested on

`zenodo-10016027-anorak-lung-adenocarcinoma-growth-patterns`: `trainset.zip` (1,787,729,771 bytes), 731
`trainset/mask/trainNNN_<slide>.mat` beside 731 `trainset/image/trainNNN_<slide>.{png,jpg}`.

- Every mask file holds one variable, `mask`, class double, compressed, its values stored as uint8. The masks
  have 608 different sizes (119 are 2000x2000; the largest height and width are 2000), each the size of its
  picture. All values are whole numbers 0 to 6; 94 masks are 0 everywhere.
- `harness smoke` on the example binding: ok, raw `[731, 3, 2000, 2000]`, label `[731, 2000, 2000]`.
- All 731 planes read through the snippet equal the masks decoded by a separate, minimal MAT reader and placed
  on the canvas. For `train001_Da382` (2000x2000), `train075_Da349` (190x1119, at row 905, column 440) and
  `train415_Da440` (794x2000, at row 603, column 0) the raw plane of `jpeg-png-zip-sizes-glob-i565` holds the
  decoded picture in exactly the box the mask occupies and 0 outside it.
- Orientation: the non-square masks have their pictures' height and width (a transposed read would not), and on
  23 square tiles the mask as read separates dark tissue from bright glass better than any of its 7 rotations and
  mirrorings on 19, the transposed one on none.

## Known limits

- One variable per file, one file per plane, 2-D only. A file holding a stack, a struct of masks, or one
  variable per class is another snippet's.
- `uint8` only: ids above 255 raise. No value is remapped, and what an id means is not in the files (for the
  example it is a table on the dataset's page).
- No `size` param: masks of differing sizes are read on a canvas, not as one array per size.
- With `canvas`, nothing is checked at open but the names: a file that is not a MAT-file, lacks the variable,
  holds a value out of range, is larger than the canvas or differs from its picture in size raises when `read`
  reaches it, naming the file.
- `pictures` reads JPEG and PNG headers only, in the same zip as the masks; a JPEG's EXIF orientation is not
  applied (nor does the picture snippet apply it).
- Each mask is inflated whole and each plane is in memory (`height x width` bytes, eight times that while a mask
  stored as doubles is checked); reading a z range stacks that many planes.
