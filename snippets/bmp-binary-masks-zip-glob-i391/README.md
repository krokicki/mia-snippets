# bmp-binary-masks-zip-glob-i391

Reads **binary masks kept as uncompressed BMP files**, one mask per file, and presents them as one label array:
one file per z plane, `zyx` `uint8`, **1 where the file's pixel is white (255) and 0 where it is black (0)**. There
is no `c` axis, whichever kind of BMP holds the mask.

It was written for a set that mixes two kinds of BMP under one numbering: most masks are 24-bit files that hold
grey as three identical samples per pixel, and a few are 1-bit files with a two-entry colour table.
`jpeg-bmp-tiles-glob` opens such masks as an image (`zcyx`, three identical channels of 0/255, so the class id is
255) and raises on the first 1-bit file.

- **URLs.** Each URL is a plain file, a zip member `<zip url>::<member>`, a zip member glob
  `<zip url>::<pattern>` or a glob over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax: `*`,
  `?`, `[...]`; `*` also crosses `/`; `(` and `)` are ordinary characters). A glob is expanded with `io.expand`
  and sorted by name as text; several URLs are concatenated **in binding order**. A file named twice raises. A
  glob that matches nothing raises with the folders of the zip (or directory) that hold `.bmp` files, how many
  each holds and one name of each.
- **Plane order is the binding's.** Plane k of the labels must be the mask of plane k of the raw they pair with,
  and the snippet does not check that: it sees no image. Names sorted as text put `(10)` before `(2)`, so a
  numbered set is bound with one glob per number of digits (`P ([1-9]).bmp`, then `P ([1-9][0-9]).bmp`), and the
  raw is bound the same way. Where the masks are numbered on from another set (the example: masks 46 to 75 belong
  to images 1 to 30), the globs of the label and of its raw each list their own numbers in rising order.
- **Files.** BMP with a `BITMAPINFOHEADER` or later (header size 40 or more), compression `BI_RGB` (none),
  bottom-up or top-down, of one of these kinds, told apart by the header and not by the name:
  - **24 bits per pixel.** The three samples of every pixel must be equal; a file where they differ raises (it
    is a colour picture: the globs name the images, not the masks).
  - **1 or 8 bits per pixel with a colour table.** Each pixel is mapped through the file's own table, so a 1-bit
    file whose table is (white, black) reads the same as one whose table is (black, white). Every table entry
    that a pixel uses must be grey; entries no pixel uses may be anything.

  After that every pixel must be 0 or 255. A file with any other value raises, listing the values and how many
  pixels have each: it is a picture, an anti-aliased mask or a mask of several class ids, and this snippet does
  not threshold or relabel. Any other file raises as well, naming its first bytes (not a BMP) or its header (4,
  16 or 32 bits per pixel, RLE, an OS/2 core header).
- **Size.** Every file must have the first file's height and width; one that differs raises at `read`, naming
  both.
- **Decoding** is done here, with `numpy`: the pixel data starts at the header's offset, rows are padded to a
  multiple of 4 bytes, a 1-bit row packs 8 pixels per byte with the leftmost in the high bit, and the first stored
  row is the bottom of the picture when the header's height is positive. Row 0 of a plane is the top of the
  picture. Bytes after the pixel data are ignored.
- **Axes.** `zyx`; with one file the `z` axis is dropped (`yx`). The z axis is a stack of independent masks, not
  depth.
- **Params.** None. What is read is chosen by the URLs alone; `harness list <zip url>` shows the members to write
  the globs from.
- **Values.** 0 and 1, `uint8`. An all-black file is a plane of 0. **Voxel size:** `None`; a BMP's pixels per
  metre are a print size (96 dpi in the example's 24-bit files, 0 in its 1-bit ones).
- **Access.** `plane`: one file is one z plane. A stored member or a Range-capable plain URL is read through
  `io.open`; a deflated member (or a server ignoring Range) raises `NeedsFetch` and is staged whole with
  `io.fetch`. `open_array` fetches the first file and reads its headers only; the other files are fetched when
  `read` asks for them. The last mask made is kept, so the crops of one plane decode it once.

## Known limits

- Black and white only. A mask drawn with another pair of values (0 and 1, 0 and 128) raises and is not
  guessed at; the error lists the values found.
- The pairing with the raw is by position and rests on the binding's globs (above). A wrong order still opens
  and reads; only looking at the crops, or a measurement like the example's, shows it.
- The checks (equal samples, grey table entries, 0/255, size) are made per file at `read`, not at open: opening
  reads the first file's headers only, so a bad file among good ones raises when its plane is read, naming it.
- Each file is read whole, also where a range read of the rows asked for would do (a stored member, a plain
  URL): the files this was written for are deflated members of 33 KB to 786 KB, which have to be inflated whole.
- Over HTTP each deflated zip member costs a request for its bytes, made lazily per plane.
- 8-bit palette files, top-down files, 1-bit files whose table is (white, black), headers longer than 40
  bytes, stored members, HTTP directory globs and plain URLs were exercised on synthetic files only; the example
  is bottom-up 24-bit files and bottom-up 1-bit files with the table (black, white), all deflated zip members.

## Example

`examples/figshare-22249291-prostate-cancer-he-nuclei-masks.yaml`: `Training Data.zip` of figshare 22249291,
H&E crops of prostate cancer with nucleus masks. `Train_Images/` holds `Prostate (1..45).bmp` and
`Prostate (1..30).jpg` (read by `jpeg-bmp-tiles-glob` as two raws); `Train_Masks/` holds `Prostate (1..75).bmp`:
mask N is the mask of image N`.bmp` for N 1 to 45 and of image (N - 45)`.jpg` for N 46 to 75. All 75 masks are
512x512, bottom-up, with a 40-byte header: 72 are 24-bit (786,486 bytes) and 3 are 1-bit with the table (black,
white) (32,830 bytes): `Prostate (60).bmp`, `(62).bmp` and `(63).bmp`. Bound as two labels, `(45, 512, 512)` and
`(30, 512, 512)` `uint8`.

Every one of the 75 planes was read through the snippet: each equals `imagecodecs.bmp_decode` of the same member
(white = 1), holds 0 and 1 only, and is 4.6% to 15.9% nucleus. In every pair the image is darker under the mask
than outside it (mean of R, G, B: by 53 to 105 grey levels, median 79), and by at most 9 with the mask flipped
top to bottom, flipped left to right, or laid on the next image. The example binding's `snippets_commit` is the
commit before this snippet's own (a binding can't name the commit that adds it); a binding written by the worker
names a commit that contains the snippet.
