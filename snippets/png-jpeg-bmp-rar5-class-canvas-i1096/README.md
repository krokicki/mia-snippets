# png-jpeg-bmp-rar5-class-canvas-i1096

The pictures of one RAR 5 archive at a plain URL that a glob over the member names chooses, one file per z plane
on a canvas (`zcyx`, R, G, B as c), and the class that each file's folder stands for as a label on the same
planes (`zyx`). The files may be PNG, JPEG and BMP mixed, grey and colour mixed, of differing height and width,
and named anything: what a file is, is told by its first bytes.

Written for `zenodo-14936017-rbc-morphology-classification` (issue #1096): `RBC.rar`, 29,363 single-cell crops of
blood smears in `RBC/{train,val,test}/<class>/`, with the folder's name as the only label. One folder holds
8-bit grey PNGs beside their RGB copies (`*_blurred`, `*_flipped`, `*_rotated`), colour JPEGs named `.jpg`,
`.JPG` and `.jpg~`, RGB PNGs with alpha and a BMP. `png-rar5-glob-i525` refuses a folder's PNGs as two kinds,
the JPEG RAR 5 snippets take one size or one format, none reads a BMP member, and none makes a label of a
folder's name, so the 72 folder/ending groups took over 100 arrays without labels.

## What it reads

- **url**: one, the archive's plain url. No `::` (`<url>::<member>` is a zip member's address).
- **the archive**: RAR 5, read by the snippet's own reader, since no dependency on the allowlist reads RAR: the
  headers from the copies RAR keeps at the archive's end (the quick open record) or by walking it header to
  header, stored members as they are, compressed members unpacked (LZ77 with Huffman codes, the delta, x86 and
  ARM filters; compression version 0). Every member read whole is checked against the CRC-32 of its header.
  Refused, with the reason: RAR 1.5 to 4 archives, encrypted headers or members, multi-volume archives, solid
  members, RAR 7 dictionaries (compression version 1). An archive of at most 256 MiB is fetched whole, once
  (`io.fetch`): the headers of an archive of small pictures lie in every block of it, so reading them by range
  asks for the whole archive one block at a time. A larger archive is read by range (`io.open`): its headers
  and the first bytes of each matched member at open, a member's bytes when its plane is read; a host that
  serves no ranges has it fetched whole.
- **the files**: the members `members` matches, sorted by name with runs of digits as numbers (`cell_2` before
  `cell_10`); file k is plane k. macOS sidecars (`__MACOSX/`, `._x`) are never matched by a glob. By its first
  bytes a file is
  - a PNG of 8 bits: grey, grey with alpha, RGB, RGB with alpha, or palette (1, 2, 4 or 8 bits, each index read
    as its palette colour);
  - a JPEG of 8 bits, grey or colour (3 components), as the decoder gives it (libjpeg-turbo; EXIF orientation
    is not applied);
  - a BMP, as `imagecodecs.bmp_decode` reads it (24-bit here; palette, 16- and 32-bit files decode too).

  Anything else matched raises at open and names the files by what they are: a 16-bit PNG, a grey PNG of 1, 2
  or 4 bits, a 12-bit or four-component JPEG, a file that is none of the three.
- **the raw** (no `classes`): `zcyx`, `(files, 3, canvas height, canvas width)`, `uint8`, c = R, G, B. A colour
  file gives its samples as stored (PNG, BMP) or decoded (JPEG). A grey file gives its one sample as R, G and
  B, unchanged, so that the grey and the colour files of a folder are one array. An alpha sample is left out;
  nothing is blended against a background.
- **the label** (`classes` given): `zyx`, `(files, canvas height, canvas width)`, `uint8`. Plane k holds the id
  that `classes` gives the folder file k lies in, over the height x width of file k, and 0 beyond. The size is
  from the file's header; the label decodes no pixel.
- **the canvas**: every plane has one height and width. File k sits unchanged at the top left of plane k, rows
  0 to h-1 and columns 0 to w-1, and the rest of the plane is 0. Nothing is cropped, padded with anything but
  0, or resampled. The sizes are read from every matched file's header at open: the PNG IHDR, the JPEG frame
  header (SOF), the BMP info header.
- `access` is `plane` (a picture is one compressed stream); `voxel_size_nm` is None (JFIF density and PNG pHYs
  are print densities, not a pixel size).

## Params, and how each is chosen

None needs `harness describe`: each error lists what the archive offers.

- **`members`** (needed): a glob over the full member names, `fnmatch` syntax, case-sensitive, whose `*` also
  crosses `/`; or one member's full name. Bind without it once. The error lists the archive's folders as ready
  globs with their file counts, the globs that span the folders of one parent, and the name endings:
  `'RBC/test/Acanthocyte/*' (296), ... ; a glob that spans the folders of one parent: 'RBC/test/*' (6244),
  'RBC/train/*' (19959), 'RBC/val/*' (3160); the names end in '.JPG' (1712), ... '.png' (21768)`. A glob that
  matches nothing gives the same list. Take one array per split, not per class: `RBC/test/*` holds the files of
  all eleven class folders, and `classes` tells them apart.
- **`classes`** (makes the array the label): a mapping of folder names to ids from 1 to 255. The class of a
  file is the name of the folder it lies in, the last folder of its member name. Give the label the `members`
  and `canvas` of its raw. To learn the names, bind `classes: {}` once: the error lists the folders of the
  matched files with their counts (`'Acanthocyte' (296), 'Burr cell' (227), ...`). A matched file whose folder
  the mapping does not name raises with the same list; names the mapping holds and no file uses are fine, so
  one mapping serves every split. A matched file in no folder raises.
- **`canvas`** (optional): `[height, width]` of every plane. The array then holds the matched pictures that fit
  on it, in name order, and leaves the larger ones out; they are not planes. Left out, the array holds every
  matched picture and a plane is the largest height and the largest width among them. Give it where a few
  pictures are far larger than the rest: this deposit has two whole fields of 480 x 640 among crops of about
  52 x 53, and on a plane of [480, 640] a crop is a corner of a plane that is 99% zeros. To choose it, bind
  `canvas: sizes` once (any value that is not [height, width] does): the error states the range of the heights
  and widths, the sizes that hold half, 90% and 99% of the pictures, how many pictures fit on [32, 32],
  [64, 64], [128, 128], ..., and the five largest files with their sizes. Where the sizes fall into groups,
  bind one array per group, each with a glob for its files and a canvas for its size, so that a small picture
  is not a corner of a large plane. Which files a canvas leaves out is known from that error and the binding's
  reasons say it.

## Cost

An archive of at most 256 MiB is one fetch (93.7 MB in 12 requests for `RBC.rar`), shared by every array of
the job through the cache. Each open then lists the archive and reads the header of every matched member from
the staged file: 4 seconds for the 6,244 files of `RBC/test/*`, 12 for the 19,959 of `RBC/train/*`; a
compressed member is unpacked as far as its header's block. A read of a plane reads, unpacks and decodes its
one member; the plane decoded last is kept. A label read costs nothing but the zeros.

## Limits

- The canvas places a file at the top left, not the centre. A crop that the harness takes from a plane holds
  the picture and the zeros beside it.
- The label is the class of the whole picture, painted as a rectangle: the corners of a crop around a round
  cell carry the id too. It is not an outline.
- A grey file is returned as three equal samples, and a set of nothing but grey files is still `zcyx`.
- Class ids are 1 to 255 (`uint8`).
- 16-bit PNGs, 12-bit JPEGs and CMYK JPEGs are refused, not converted.
- A member that is no picture cannot be left out but by a glob that does not match it.
- The pure-Python unpacker handles a few MB a second: fine for crops of a few kB, slow for members of many MB.
- Planes are in name order across the folders a glob spans, so the classes follow one another along z.

## Tested

On `RBC.rar` (the example binding): `harness smoke` passes on its 6 raws and 6 labels; every one of the 29,355
planes was read and decoded (7,216 grey PNGs, 14,532 RGB PNGs, 20 RGB with alpha, 7,581 colour JPEGs with the
25 named `.jpg~` or `.JPG~`, 6 BMPs; stored and compressed members, each passing its CRC-32), each plane 0
beyond its file, each label plane the id of its file's folder over the file's height x width and 0 beyond.
`harness crop --n 8` wrote 8 crops with no content rejection. On files written for the test: palette PNGs of 2
and 8 bits with and without tRNS, grey with alpha, grey and colour JPEGs, a JPEG whose frame header lies behind
a 5 kB APP1 segment, bottom-up and top-down 24-bit BMPs (R, G, B order checked against the bytes), and the
refusals above.
