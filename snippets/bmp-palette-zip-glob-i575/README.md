# bmp-palette-zip-glob-i575

Reads **pictures kept as uncompressed 8-bit palette BMP files**: one byte per pixel, which is an index into the
file's own colour table. One file is one z plane, and every pixel is mapped through its file's table:

- where the first file's colour table is **grey** (red = green = blue in every entry), the array is `zyx` `uint8`
  and a pixel is the grey value of its table entry;
- where it has **colours**, the array is `zcyx` `uint8` with c = R, G, B.

It was written for brightfield micrographs that a camera program saved as 8-bit BMP with a grey table. The other
BMP readers do not take them: `jpeg-bmp-tiles-glob` and `png-bmp-zip-canvas-glob-krokicki-74` read 24-bit BMP
only, and `bmp-binary-masks-zip-glob-i391` reads palette BMP as black-and-white masks and raises on a picture of
greys. This snippet reads nothing but 8-bit palette BMP; a 24-bit BMP raises here.

- **URLs.** Each URL is a plain file, a zip member `<zip url>::<member>`, a zip member glob
  `<zip url>::<pattern>` or a glob over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax: `*`,
  `?`, `[...]`; `*` also crosses `/`, so `ATCC MYA574/*.bmp` takes the files of every folder below; spaces and
  parentheses are ordinary characters). A glob is expanded with `io.expand` and sorted by name as text; several
  URLs are concatenated **in binding order**. A file named twice raises. A glob that matches nothing, and a
  member URL that names no member, raise with the folders of the zip (or directory) that hold `.bmp` files, how
  many each holds and one name of each.
- **Files.** BMP with a `BITMAPINFOHEADER` or a later header (header size 40 or more), 8 bits per pixel,
  compression `BI_RGB` (none), bottom-up or top-down. The kind is read from the header, not from the name. Any
  other file raises and says what it is: its first bytes (not a BMP), or its header size, width, height, bits per
  pixel and compression (24-bit, 1-, 4-, 16- or 32-bit, RLE, an OS/2 header).
- **The colour table decides the axes, and the first file's table decides for the array.** A table is grey when
  every one of its entries has red = green = blue, whether a pixel uses the entry or not.
  - First file grey: `zyx`. A plane holds the grey value of each pixel's table entry. That is the stored byte
    only where the table is the identity (entry i = grey i, as in the example); a table that inverts or stretches
    is applied. A later file whose table has colours raises, listing its coloured entries: bind such files as an
    array of their own.
  - First file coloured: `zcyx`, c = R, G, B. A later file with a grey table reads as three equal channels.
- **Size.** Every file must have the first file's height and width; one that differs raises at `read`, naming
  both files and both sizes. Nothing is padded or cropped: bind one array per size.
- **Decoding** is done here, with `numpy`: the colour table (B, G, R, 0 per entry; as many entries as the header
  says, 256 when it says 0) follows the header, the pixel data starts at the file header's offset, a row is its
  width padded to a multiple of 4 bytes, and the first stored row is the bottom of the picture when the header's
  height is positive. Row 0 of a plane is the top of the picture. A pixel whose index is beyond the table raises.
  Bytes after the pixel data are ignored (the example's files end with 2 of them).
- **Axes.** `zyx` or `zcyx`; `z` is there for one file too. The z axis is a stack of independent pictures in
  binding order, not depth.
- **Values.** `uint8`, as the table gives them; nothing is scaled or thresholded. **Voxel size:** `None`. A BMP
  header's pixels per metre are a print size (3779 = 96 dpi in the example), not the size of a pixel in the sample.
- **Access.** `plane`: one file is one z plane. A stored zip member or a Range-capable plain URL is read by
  range: its headers and colour table (the bytes before the pixel data), then the rows of the region asked for. A
  deflated member (or a server ignoring Range) raises `NeedsFetch` and is staged whole once with `io.fetch`; its
  rows are then read from that copy. `open_array` lists the files and reads the first file's headers and colour
  table; the other files are read when `read` asks for their planes. The last file read stays open, so the
  crops (and c planes) of one picture read its headers once.

## Choosing params

- **`count`** (optional): the number of files (z planes) the array must have. Take it from a complete listing:
  the record's, or `harness list <zip url>::<glob>`. Open fails on another number and states how many files each
  URL stands for (`the urls stand for 121 files, not params.count 120 ('ATCC MYA574/*.bmp' 40; 'Isolate 363/*.bmp'
  49; 'PU 332/*.bmp' 32)`), so a changed or incomplete listing is noticed instead of shifting z, and a binding
  with a guessed count learns the right one from the error.

What is read is chosen by the URLs alone. No param needs another tool: a wrong glob's error lists the folders
that hold `.bmp` files, and a file of another kind or size raises with its header.

## Known limits

- 8-bit palette BMP only. 1- and 4-bit palette files, RLE8 and OS/2 bitmaps raise.
- The kind, the size and the colour table of each file are checked at `read`, file by file, not at open: opening
  reads the first file only, so a 24-bit file or a file of another size among good ones raises when its plane is
  read, naming it. Where the files are deflated zip members, looking at every header costs every file.
- Which files of a set are 8-bit and which have which size is not listed by any error; the error names the first
  file that does not fit, and the globs are narrowed from there (in the example the kinds lie in different
  folders).
- Grey or colour is decided by the first file's whole table, including entries no pixel uses. A grey picture
  whose table carries unused coloured entries reads as `zcyx` with three equal channels.
- A deflated member is fetched whole for any region (one request per file, made lazily per plane); only stored
  members and plain URLs are read by rows.
- Name order is string order (`(10)` before `(2)`); plane k is the k-th name, not image number k.
- Whatever a program drew into the picture is read as picture: the example's files carry a scale bar, and some
  carry measurement lines and their text, in black and white.
- Coloured tables, tables shorter than 256 entries, top-down files, headers longer than 40 bytes, stored
  members, HTTP directory globs, plain URLs and a server without Range were exercised on synthetic files only;
  the example's files are bottom-up, with a 40-byte header and a 256-entry identity grey table, all deflated zip
  members.

## Example

`examples/zenodo-16683629-candida-antifungal-brightfield.yaml`: `Brightfield microscopy images.zip` of Zenodo
16683629 (1.27 GB, 945 members), brightfield pictures of Candida cells exposed to antifungal drugs. Of its 141
BMP files, 125 are 8-bit palette files and are bound here; the 16 24-bit BMPs, the 466 TIFFs and the 336 JPEGs
are other formats and stay with the snippets that read them (the binding's reasons name them).

- raw 0, `(121, 1200, 1920)` `uint8`: `ATCC MYA574/*.bmp` (40, z 0 to 39), `Isolate 363/*.bmp` (49, z 40 to 88)
  and `PU 332/*.bmp` (32, z 89 to 120), each 1920 wide x 1200 high, 2,305,080 bytes.
- raw 1, `(4, 1080, 1920)` `uint8`: `Isolate 368/MCF_368_6h/piece2/*.bmp`, 1920 wide x 1080 high, 2,074,680
  bytes.

All 125 files have a 40-byte header, 8 bits per pixel, compression 0, a positive height (bottom-up), pixel data
at byte 1078 after a 256-entry colour table that is the grey identity, 3779 pixels per metre and 2 bytes after
the pixel data; all are deflated zip members (about 1.26 MB each in the zip).

Tested:

- `harness smoke`: `ok`, shapes `[121, 1200, 1920]` and `[4, 1080, 1920]`, no warnings, 3,415,459 bytes from an empty cache.
- Every one of the 125 planes read through the snippet equals `imagecodecs.bmp_decode` of the same member
  (another decoder). `ATCC MYA574/MCF/Piece1/MCF_574_0.25_6H-1.bmp` (z 0 of raw 0, the file the other BMP readers
  refused) was read after `Isolate 363/MCF/piece2/MCF_363_0.25_6H (1).bmp` (z 56) and holds 0 to 255 in 176
  distinct greys; `Isolate 368/MCF_368_6h/piece2/368_0.25_6h.bmp` (z 0 of raw 1) holds 0 to 255 in 153. Regions
  (256x256 boxes, single rows, stepped and reversed slices, a z range) of the first, middle and last plane of
  each array equal the same region of the reference.
- Two planes were looked at: upright micrographs (the scale bar's `100 µm` reads left to right at the lower
  right), cells and microfluidic channel walls in grey.
- `harness describe --binding`: middle planes 0 / 27 / 144 / 223 / 255 (min / p1 / p50 / p99 / max) for raw 0
  and 0 / 76 / 117 / 140 / 228 for raw 1.
- `harness crop --n 8`: 8 of 8 crops, none rejected for content. `harness verify` found one fault in them,
  `crop.json has no licence`, because the issue's record excerpt has no licence field; it passed 8 of 8 crops of
  a second run whose copy of the record carried a placeholder licence.
- Synthetic files over the harness's range server (not part of this directory, which holds the snippet only):
  grey and coloured tables, a table that is not the identity, short tables, a 124-byte header, top-down files,
  stored and deflated members, plain URLs, a directory glob, a server without Range, and every error above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
