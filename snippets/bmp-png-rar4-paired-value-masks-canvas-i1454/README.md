# bmp-png-rar4-paired-value-masks-canvas-i1454

Reads BMP and PNG files that are members of one **RAR 4 archive** (the format of RAR 1.5 to 4.x, first bytes
`Rar!\x1a\x07\x00`), and the **mask files that pair with them by file name**, each as one array: one file per z
plane. The archive is at a plain URL or is a member of a zip.

It exists because the catalog's readers of pictures paired with value masks in a RAR archive
(`png-rar5-paired-value-masks-i422` and the other `rar5` snippets) read RAR 5 and refuse a `<zip>::<member>`
url, and the RAR 4 reader of BMPs and PNGs (`bmp-png-rar4-zip-member-paired-masks-i1394`) holds files of one
size only and raises on a file without a partner. This snippet has the behaviour of the first on the container
of the second: it carries the RAR 4 reader of `i1394` in `snippet.py` (no dependency on the allowlist reads RAR,
and a snippet may not run `unrar`).

- **URL.** One url: `<zip url>::<member>`, the archive as a zip member (`harness list <zip url>` gives the
  names), or the plain url of a RAR 4 archive. The archive is always taken whole with `io.fetch`, which inflates
  a deflated zip member: a RAR 4 archive has no directory and its members are compressed. The plain url of a zip
  raises with the zip's members and the `.rar` ones written as urls.
- **`members`** (needed by every array): an `fnmatch` pattern over the full member names (case-sensitive, `*`
  also crosses `/`, names may hold spaces), e.g. `Dataset 1/*.bmp`. RAR 4 stores names with `\`; the snippet
  writes them with `/`. Every match is one z plane and must be a BMP or PNG.
- **`pair_members`**: the `members` glob of the array this one pairs with. Give the raw its label's glob and the
  label its raw's. The array then holds the files that have a **partner**: a file of the same name without
  folders and extension (`Dataset 1/007.png` and `Dataset 1/007.bmp`), in the order of those names with digit
  runs as numbers (2 before 10), so both arrays have the same planes in the same order. Open raises when
  - a file has no partner: the error names the files without one on both sides. `unpaired: N` then leaves this
    array's N out; each array states its own number, and any other number raises again;
  - two files of one glob share a name (two folders in one glob);
  - the two files of a pair differ in height and width (open reads both headers): the error lists the sizes
    against each other with their pair counts. `mismatched: N`, the same on both arrays, then leaves those N
    pairs out of both; any other number raises again. A mask that is not on its picture's grid is never padded,
    placed or resampled.

  Without `pair_members` the array is every matched file in the order of the full names, digit runs as numbers.
- **`size`**: the files of an array may differ in height and width. `[height, width]` takes the files of that
  size, each plane exactly its file. `canvas` takes all of them: every plane has the largest height and the
  largest width among them, a file sits unchanged at the **top left** (file pixel (y, x) is plane pixel (y, x))
  and the rest of the plane is 0, **pixels the files do not hold**. Left out where the files have one size, the
  array is all of them. A raw and its label take the same `size`; with `pair_members` the two files of a pair
  have one size, so both arrays keep the same planes.
- **Raw form** (no `values`): the samples as stored. RGB files are `zcyx`, c = red, green, blue (then alpha, for
  a PNG that has it); grey files `zyx`.
- **Label form** (`values`): the array is `zyx` of the integer **value each mask pixel stores**, for grey masks
  (an RGB mask is refused). `values` lists every value the files hold, 0 included; a file that holds another
  value raises at read with what it holds. Nothing is thresholded or renumbered.
- **`remap`** (with `values`): `{stored value: value presented}`, for a listed value that is no class, e.g.
  `{3: 0}` for a few stray pixels that stand for background. Only the values named change.
- **Files.** BMP: uncompressed, header of 40 bytes or more, 24 or 32 bits a pixel (both RGB; the fourth byte of
  a 32-bit pixel is dropped) or 8 bits with a palette (grey if every palette colour is grey, else RGB through
  the palette); rows bottom-up or top-down. PNG: grey or RGB, with or without alpha, 8 or 16 bits (decoded by
  imagecodecs); palette PNGs and PNGs below 8 bits are refused. All files of an array have one sample count and
  bit depth; the error lists the kinds.
- **Values** `uint8`, or `uint16` for 16-bit PNGs. **Voxel size** `None`: a BMP's pixels-per-metre field and a
  PNG's pHYs are print densities, not measurements, and are not read.
- **No time axis.** z is one file per plane, never a depth or a time: the files are independent pictures.
- **Access** is `plane`: a read unpacks one member (the archive is staged once) and decodes it whole; the plane
  read last is kept, so the channels of one picture cost one unpacking.

## Choosing params

No other tool has to look into the archive (`harness list` and `harness describe` do not read RAR); each error
lists the choices.

- `members`, `pair_members`: bind without `members`. The error lists the archive's files by folder and
  extension as ready globs, with the number in each and one name, and quotes its short text members:
  `the archive's 600 files are 'Dataset 1/*.bmp' (300 files, e.g. '001.bmp'), 'Dataset 1/*.png' (300 files, e.g. '001.png')`.
- `unpaired`, `mismatched`: give the two globs. Where files lack a partner, or pairs differ in size, the error
  names them and the number to give.
- `size`: where the sizes differ and `size` is left out, the error lists every size with its file count and one
  file, the canvas and the share of it that would be fill:
  `the 300 files have 30 sizes [height, width]: [120, 120]: 224 files, e.g. 'Dataset 1/001.bmp'; [116, 112]: 12 files, ...; `size: canvas` takes all 300 on planes of [120, 120] ...: 2.9% of that array would be fill`.
  Few sizes: one raw (and label) per size, nothing filled. Many sizes with few files each: `canvas`.
- `values`: give `values: []` once. Open then decodes every chosen mask and raises with what they hold, each
  value with its pixels and files, and the files by name for a value in six files or fewer:
  `The 100 chosen masks (8-bit grey PNG) store 14 distinct values (value: pixels that have it, files that hold it): 0: 6951663 px in 100 files; 2: 2 px in 1 file ('Dataset 2/034.png'); 3: 3 px in 1 file ('Dataset 2/035.png'); ...; 128: 1138661 px in 100 files; 255: 909372 px in 100 files`.
  More than 64 values are reported as a picture or smoothed edges, not classes.
- `remap`: **what a value means the files do not say.** The listing shows which values are in every file and
  which are a few pixels of a few files. What a stray value stands for is decided by looking at where its pixels
  lie (its neighbours in the mask, the picture under them), and the binding's reason says what was seen.

## What the fill means (`size: canvas` only)

The 0 beyond a file is not data and cannot be told from data by its value. A plane's picture extent is its
file's height and width; the plane does not carry it. A crop at the right or bottom edge of a smaller file shows
the picture's edge with 0 beyond it; in the label the fill is 0. `size: [height, width]` reads files of one size
with no fill.

## The RAR 4 reader, and its limits

As in `bmp-png-rar4-zip-member-paired-masks-i1394`:

- Stored members and members packed by RAR 3 / 4 (methods 0x31 to 0x35, unpack version 29, LZ blocks), found by
  walking the archive from block header to block header; every member read to its end is compared with the
  CRC-32 of its header.
- Filters: RAR 3 writes a filter as a program for a virtual machine and recognises the six programs it writes
  by length and CRC-32. The snippet does the same and undoes the three that RAR puts on pictures: delta, 24-bit
  picture and audio. The x86 and Itanium program filters are refused by name, as is an unknown program.
- Refused, each with a message that names the member: solid archives, encrypted members or headers,
  multi-volume archives, PPMd blocks, other unpack versions, RAR 5 (the catalog's `rar5` snippets read that).
- The unpacker is pure Python. Opening an array unpacks the start of each member and of its partner, as far as
  the picture's header (or to the end of a filter block that covers it): 4 s for the example's 600 files of
  Dataset 1. Unpacking a 43 KB BMP takes about 15 ms, a 270 KB BMP about 60 ms, a mask PNG 1 to 2 ms.

## Known limits

- The fill, above. Canvas placement is top left only.
- The key that pairs two files is the file name without folders and extension, nothing else (no suffix such as
  `_mask`), and one archive holds both folders.
- The label form reads the values of grey masks: no colour-coded masks, no palette indices, no thresholding of
  smoothed edges, no instance ids from connected components. A value that `values` lists but no file holds is
  not noticed.
- `values` is checked per plane at read, not at open (only `values: []` decodes every mask at open).
- The whole archive is staged, whatever the array reads of it.
- Tested on real data: two archives, not solid, 24-bit bottom-up BMPs packed with method 0x33 and 8-bit grey
  PNGs, stored and packed. `unpaired`, `mismatched`, `size: [height, width]`, 16-bit and RGB PNGs, top-down
  BMPs, the refusals of params that do not fit, a plain RAR url and the plain url of a zip were exercised on
  synthetic RAR 4 archives of stored members: the example's files all have a partner of their own size.

## Example

`examples/mendeley-w7cvnmn4c5-wbc-nuclei-cytoplasm-masks.yaml`: Mendeley Data w7cvnmn4c5, white blood cell
images of stained blood smears with masks of nucleus and cytoplasm. The deposit's zip holds four RAR 4 archives;
`Dataset 1.rar` (4,767,232 B, 300 BMPs packed, 300 PNGs stored) and `Dataset 2.rar` (9,778,471 B, 100 BMPs and
56 PNGs packed, 44 PNGs stored) are bound, `Result 1.rar` and `Result 2.rar` (the authors' segmentation
results) are not.

- **Dataset 1**: 300 pairs `NNN.bmp` / `NNN.png`. The record took all images for 120 x 120 and 76 masks for
  smaller ones; the BMP headers show that those 76 pictures are as small as their masks. Every pair has one size:
  224 pairs of 120 x 120 and 76 pairs in 29 other sizes (88 x 88 to 120 x 116, 18 of them with one pair). Bound
  on a canvas: raw `zcyx` (300, 3, 120, 120) `uint8`, label `zyx` (300, 120, 120) `uint8`, 2.9% fill. The masks
  hold 0, 128 and 255 and nothing else.
- **Dataset 2**: 100 pairs, all 300 x 300: raw (100, 3, 300, 300), label (100, 300, 300). The masks hold 0, 128
  and 255, and in five files (034, 035, 047, 050, 076) eleven other values from 2 to 50 on 304 pixels: thin
  lines on the outer edge of the cytoplasm, every neighbour of which is 0 or 128. The binding lists them in
  `values` and maps each to 0 with `remap`.
- **Classes** (the record): 0 background including red blood cells, 128 cytoplasm, 255 nucleus.

Tested from the staged archives: all 800 members unpack to the CRC-32 of their RAR headers. Every plane of the
four arrays equals its member decoded apart from the snippet's array code (the BMPs by hand from their rows and
by `imagecodecs.bmp_decode`, the PNGs by libpng), placed at the top left of zeros, the stray values set to 0;
regions (`c`, `y`, `x` slices, z ranges) equal the whole planes. Drawn on the pictures, the masks' outlines lie
on the cells and their nuclei, in the small pairs of Dataset 1 as in the others.

`harness smoke` on the binding: ok, shapes `[300, 3, 120, 120]`, `[100, 3, 300, 300]`, `[300, 120, 120]`,
`[100, 300, 300]`, no warnings, 15,503,557 bytes (the zip's directory and the two archives), 11 s.
`harness crop --n 8`: 8 crops, none rejected for content; `harness crop --n 40` on Dataset 1 alone: 40 crops,
each a whole plane of 120 x 120. In the previews the label outlines lie on the cells and their nuclei; a plane
of a smaller Dataset 1 picture shows it at the top left with the fill below and to the right of it.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
