# png-rar5-glob-i525

Reads grey or RGB PNG images that are members of one **RAR 5 archive** at a plain URL, chosen by a glob over the
member names, as one array: one image per z plane, in the order of the names. The images may **differ in height
and width**; `size` says which of them the array holds.

It exists because the catalog's RAR 5 readers decode TIFF, JPEG and NRRD members and refuse a PNG
(`tiff-rar5-glob-krokicki-133`: `not a TIFF file: header=b'\x89PNG'`), and its PNG readers open zip, tar and 7z
containers. No dependency on the allowlist reads RAR and a snippet may not run `unrar`, so the snippet carries
its own RAR 5 reader, headers and decompression, in `snippet.py`.

- **URL.** One url: the archive's plain URL. A `<url>::<member>` url is refused: that form is a zip member's
  address, which the harness expands through a zip directory.
- **`members`** (needed by every array): a glob over the full member names (`fnmatch` syntax, case-sensitive,
  `*` also crosses `/`), e.g. `MIC_train/*.png`, or one member's full name. A glob leaves out macOS sidecars
  (`__MACOSX/...`, `._name`). Every member it matches must be a PNG; another file raises with its first bytes.
- **`size`** says which of the matched members the array holds. The snippet reads the PNG header (IHDR: width,
  height, bit depth, colour type) of every matched member at open, so it knows the sizes before any read.
  - `size: [height, width]`: the members of that size. **Each plane is exactly its file**; nothing is added. One
    array per size reads the whole set, and a size that one member has is an array of that one image.
  - `size: canvas`: all matched members. Every plane has the largest height and the largest width among them
    (not always those of one image); a file sits unchanged at the **top left** of its plane (file pixel (y, x)
    is plane pixel (y, x)) and the rest of the plane is 0. **This adds pixels the files do not hold**; see
    *What the fill means*.
  - Left out: all matched members where they have one size, and an error where they differ.
  - Nothing is cropped or resampled either way.
- **Planes.** The chosen members in the order of their full names, runs of digits compared as numbers
  (`MIC_train_2.png` before `MIC_train_10.png`), so folders come in name order (`MIC_test/`, `MIC_train/`,
  `MIC_val/`). The archive's own order is not used. z is that order, not a depth, and it is there for one
  image too.
- **Files.** 8- or 16-bit grey PNG (`zyx`) or 8- or 16-bit RGB PNG (`zcyx`, c = R, G, B), interlaced or not,
  decoded by libpng (`imagecodecs`). All members of an array are of one kind; members of several kinds raise at
  open with each kind, its file count and first files. A palette PNG, a PNG with alpha, and samples of 1, 2 or 4
  bits raise at open and say what the files are. A PNG with a transparent colour (a tRNS chunk, which the header
  does not show) raises at `read`.
- **Values** are the stored samples, unchanged: `uint8` or `uint16`.
- **Voxel size:** `None`. A PNG's only calibration is the pHYs chunk, a print density where it is present at all
  (the example's files have none); the snippet does not read it.
- **Access.** `plane`: a PNG is one deflate stream and is decoded whole whatever the region. The plane decoded
  last is kept, so further crops of one plane cost nothing more.
- **Bytes.** The archive is read by range through `io.open`. At open: its headers (from the copies RAR keeps in
  the quick open record at the archive's end, one read; without that record the archive is walked header to
  header) and the first 33 bytes of each matched member that is stored, or the packed bytes of one that RAR
  compressed. At `read`: the bytes of the members of the planes asked for. `io` reads in 1 MiB blocks, so a
  header costs the block it lies in. A host without Range raises `NeedsFetch` and the archive is staged whole
  with `io.fetch`.

## Choosing params

Nothing has to be measured and no other tool has to look into the archive (`harness list` and `harness describe`
do not read RAR); each error lists the choices:

- `members`: leave it out, or give a glob that matches nothing, and the error lists the archive's folders as
  ready globs with file counts: `'ACT_test/*.png' (1), 'ACT_train/*.png' (3), ..., 'MIC_train/*.png' (13),
  'MIC_val/*.png' (2)`.
- `size`: give `members` alone. Where the images differ the error lists every size as the value to give, with
  its file count and first files, and names the canvas: `[3804, 3839] (1 file: 'MIC_train/MIC_train_0.png');
  [3743, 3796] (1 file: 'MIC_train/MIC_train_1.png'); ... or to 'canvas' for all 13 members on planes of
  [3918, 3944]`. A size no member has gives the same list. Few sizes: one raw per size and nothing is padded.
  Nearly every file its own size (the example): `canvas`, on globs whose members are close in size, so that the
  fill stays small; a folder or a name prefix is the only way a glob can split a set.
- The array's shape, which `harness smoke` prints, shows the planes and the canvas.

## What the fill means (`size: canvas` only)

- The 0 beyond an image is not data, and an image may hold real 0 pixels too (the example's images are 27% to
  99% zeros, the background of a localisation rendering), so the fill cannot be told from data by its value. A
  plane's image extent is its file's height and width; the plane does not carry it.
- The harness draws crops anywhere on the canvas. A crop at the right or bottom edge of a plane can show the
  image's edge with 0 beyond it, and its intensity stretch includes the fill. A crop wholly in the fill is
  constant and the harness's content filter drops it.
- One large image sets the canvas for all members of the glob. Images of very different sizes belong in
  different arrays: in the example one canvas over all 31 images would be 17% fill (the 2653 x 2653 images on
  3918 x 3944 planes), three arrays by name prefix are 6.1%, 0.7% and 0%.
- The planes are independent images; position on the canvas says nothing about where two images lay.

## The RAR 5 reader

- **Container.** The signature, then headers with a CRC-32 each (checked): main, file, service, end. Files are
  taken from the file headers (name, packed and unpacked size, CRC-32, method, flags); directories and service
  records are passed over. Where the main header locates a quick open record, the headers are read from its
  copies, each checked by the record's own CRC-32; a record that is not whole is ignored and the archive walked.
- **Stored members** (method 0) are read where they lie: 33 bytes at open, the whole member at `read`.
- **Compressed members** (methods 1 to 5, compression version 0, any dictionary size) are unpacked by an
  implementation of RAR 5's algorithm: blocks with a checksummed header, Huffman code lengths coded by a
  20-symbol code, the four Huffman tables (306 literal/length, 64 distance, 16 low-distance, 44 repeat-length
  symbols), matches with the four last distances, and the filters delta, x86 E8, x86 E8/E9 and ARM. Decoding is
  resumable block by block: open unpacks a member as far as its PNG header, `read` to its end.
- **CRC-32.** Every member read to its end, stored or compressed, is compared with the CRC-32 of its header and
  raises when it differs.
- **Refused**, with the reason: at open a RAR 4 archive (`Rar!\x1a\x07\x00`), a file that is no RAR archive, a
  volume of a multi-volume archive, encrypted headers, a header that fails its CRC-32; and for a matched
  member: solid packing, encryption, compression version 1 (RAR 7 dictionaries), a link, a missing CRC-32 or
  unpacked size. Members the glob does not match may be any of these.

## Known limits

- With `canvas`, the fill, above. With one array per size, as many raws as there are sizes.
- Open reads a header of every matched member, for each array: by range that is one 1 MiB block per member (31
  blocks at most for the example's 106 MB archive, shared by the arrays of one job), and for a member RAR
  compressed its packed bytes. Each is one request to the host, so open is slow on a host that limits requests
  (Zenodo answered many of them with 429 during the tests; `io` waits and asks again).
- Each image is decoded whole and each plane is in memory whole, with the member's bytes (twice the unpacked
  size while a compressed member's filters are undone); reading a z range stacks that many planes.
- The unpacker is pure Python: about 5 MB of output a second on data that does not compress, as a PNG's does
  not (0.27 s to unpack and decode the example's largest compressed member, 1.4 MB).
- No pairing params: an array of masks read with this snippet pairs with an array of images only by the order
  of the names, and with `size` only where each mask has its image's size. No labels are made, and a class
  given by the folder name (the example) has no representation in an array.
- No palette indices, alpha, tRNS transparency or samples below 8 bits; no JPEG or TIFF members
  (`jpeg-yolo-boxes-rar5-krokicki-251`, `tiff-rar5-glob-krokicki-133`); one archive per array.
- Tested on real data: one archive, not solid, with a quick open record, of 8-bit grey PNGs that are not
  interlaced: 24 stored members and 7 compressed with method 3. 16-bit, RGB and interlaced PNGs,
  `size: [height, width]` among members of several sizes, members of several kinds, the refusals (a tRNS chunk
  among them), a host without Range and a damaged member were exercised on synthetic archives of stored members
  only. Walking an archive without a quick open record was tested on those and on the example's archive with
  its record ignored (the same 31 members; 29 blocks instead of 2). The x86 and ARM filters and methods 1, 2,
  4 and 5 (which share method 3's format) were not met; a defect there would show as a CRC-32 error, not as
  wrong pixels.

## Example

`examples/zenodo-17120603-nantex-smlm-shareloc.yaml`: NanTex SRM Dataset, SMLM I (Zenodo 17120603), dSTORM
renderings of microtubules (MIC), actin (ACT) and lipid nanoparticles in endosomes (LNP). One archive of
105,960,371 bytes, RAR 5, not solid: 31 PNGs in nine folders `<class>_<train|val|test>/`, all 8-bit grey without
pHYs, values 0 to 255. 24 members are stored and 7 are compressed with method 3 (`LNP_test_1`, `LNP_train_1`,
`_2`, `_3`, `LNP_val_0`, `MIC_train_7`, `MIC_val_0`; 72 kB to 1.4 MB). The 31 images have 25 sizes:

| array | members | planes | sizes [height, width] | bound as | fill |
|---|---|---|---|---|---|
| raw 0 | `MIC_*/*.png` | 19 | 19, from [3743, 3796] and [3784, 3693] to [3918, 3944] | `size: canvas`, `zyx` (19, 3918, 3944) | 6.1% |
| raw 1 | `ACT_*/*.png` | 5 | 5, from [3782, 3795] to [3821, 3795] | `size: canvas`, `zyx` (5, 3821, 3798) | 0.7% |
| raw 2 | `LNP_*/*.png` | 7 | 1: [2653, 2653] | no `size`, `zyx` (7, 2653, 2653) | none |

Tested on all 31 members, from a downloaded copy of the archive: every plane read through the snippet (each
member on its canvas plane, alone by its full name, and as a 256 x 256 region) equals a reading that parses no
RAR for the 24 stored members: the PNG files found by their signature in the archive's bytes, each chunk's CRC
checked, decoded with `imagecodecs`; the offsets found that way are the offsets the snippet's listing gives. The
7 compressed members unpack to the CRC-32 of their headers and to PNGs whose every chunk CRC holds.
`MIC_train/MIC_train_0.png` (stored) and `LNP_test/LNP_test_1.png` (compressed) were also decoded with `pypng`,
a pure Python decoder: equal. Each canvas plane holds its file at the top left and 0 beyond it.

`harness smoke` on the binding, by range from zenodo.org: ok, shapes `[19, 3918, 3944]`, `[5, 3821, 3798]` and
`[7, 2653, 2653]`, 29,414,323 bytes fetched of the archive's 105,960,371 (the headers of the 31 members and
plane 0 of raw 0, `MIC_test/MIC_test_0.png`), in 6 minutes, nearly all of it waiting on Zenodo's 429 answers.
With the issue's draft glob, `members: MIC_train/*.png` and `size: canvas`, plane 0 is
`MIC_train/MIC_train_0.png`, the file the other RAR 5 readers refuse: ok, `[13, 3918, 3944]`, 15,782,835 bytes.
`harness crop --n 8` on the binding, from a cached copy of the archive, made 8 crops (4 boxes rejected for
content); `harness describe --binding` measured the middle planes (min 0, max 255 or 254, p99 131, 199 and 51).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
