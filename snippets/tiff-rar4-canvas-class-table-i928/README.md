# tiff-rar4-canvas-class-table-i928

Reads single-page TIFF images that are members of a **RAR 4 archive** (the format of RAR 1.5 to 4.x, first
bytes `Rar!\x1a\x07\x00`) at a plain URL and presents them as one array: one image per z plane, each unchanged in
the centre of a canvas plane, so the images may differ in height and width. With `table` the array is instead
the **image-level class** that a CSV member of the archive states for each image, as a label plane per image.

It exists because every RAR snippet in the catalog reads RAR 5 and refuses this format, no dependency on the
allowlist reads RAR, and a snippet may not run `unrar`. The snippet carries its own RAR 4 reader, headers and
decompression, in `snippet.py`.

- **URL.** `urls` holds the plain URL of the one archive. A `<url>::<member>` URL is refused: that form is a zip
  member's address, and `harness list` does not read RAR.
- **`members`** (needed): an `fnmatch` pattern over the full member names (case-sensitive; `*` also crosses
  `/`), e.g. `cell_nuclei_classification_dataset/autophagy/splits/green/test/*.tif`. RAR 4 stores names with
  `\`; the snippet writes them with `/` (a `\` in the pattern is read as `/`). Every match is one z plane, in the
  order of the member names with runs of digits compared as numbers (`crop_9` before `crop_10`).
  **How to choose it:** bind without it, or with any pattern. A missing pattern, or one that matches nothing,
  raises with the archive's files by folder and extension, the number in each and one name:
  `the archive's 63231 files are '.../autophagy/splits/green/*.csv' (1 file, e.g. 'dataset_df.csv'), '.../autophagy/splits/green/test/*.tif' (4584 files, e.g. 'VID378_A1_1_2021y02m15d_09h00m_crop_03.tif'), ...`.
  A match that is not a TIFF raises with its name and first bytes.
- **`canvas`** (optional): `[height, width]` of every plane. Without it the canvas is the largest height and the
  largest width among the images of `members`; open then unpacks every one of them to read its TIFF directory
  (about 2 ms an image: 3 s for 1,527 crops here, 40 s for 19,605) and checks that they are of one kind. With it
  only the first image is unpacked at open; an image larger than the canvas, or of another kind than the first,
  raises when it is read, naming the file. Nothing is cropped or resampled. **How to choose it:** leave it out,
  run `harness smoke`, and take y and x of the shape it reports; give it afterwards to spare the unpacking.
- **Placement.** An image of height h and width w is at rows `(H - h) // 2` to `+ h` and columns
  `(W - w) // 2` to `+ w` of its plane. The canvas around it is 0, which is not data. Images of one size fill
  their planes.
- **`channels`** (optional, images with samples): the 0-based samples that become the `c` axis, in the order
  given, e.g. `[0]` for one sample of a grey picture that was saved as RGB. Without it `c` holds every sample in
  file order (red, green, blue for RGB). **How to choose it:** from what the samples are. An index the images do
  not have raises with their kind (`the images are RGB uint8, 3 samples: samples 0 ... 2 in file order`); grey
  images and the class planes refuse the param.
- **`table`** (optional; the label form): the full name of a CSV member of the same archive with a header line
  and one row per image (comma, semicolon or tab separated, whichever the header has most of), e.g.
  `cell_nuclei_classification_dataset/autophagy/splits/green/dataset_df.csv`. Plane k is then the class of image
  k of `members`: the class id on the image's pixels (the whole plane for images of the canvas's size) and 0 on
  the canvas around it; `zyx`, `uint8` (`uint16` above 255 classes). It is a class of the whole image, not an
  outline of anything in it. Give the label the `members` and `canvas` of its raw: the planes are then the same
  images in the same order. The table may hold rows for more images than `members` chooses (all splits in one
  table); an image of `members` without a row raises with the images and the table's names, and so does an image
  the table gives two classes. **How to choose it:** the error for a missing `members` lists the archive's `.csv`
  members; a `table` that is no member raises with the members that are not TIFFs.
- **`classes`** (needed with `table`): the values of the class column in class id order (id = position, from
  1), each once, e.g. `[HighAutophagy, LowAutophagy]`. **How to choose it:** bind `table` without it. The error
  lists every value of the column with its rows and the values of the chosen images with their counts:
  `column 'class' of ... has the values (rows) 'HighAutophagy' (7638), 'LowAutophagy' (7638); the 1527 images of `members` have 'HighAutophagy' (763), 'LowAutophagy' (764)`.
  A value that an image of `members` has and `classes` lacks raises with the same list; a value no chosen image
  has may be listed, so that the arrays of one table share their ids.
- **`name_column`**, **`class_column`** (optional, with `table`): the column that names each row's image (its
  file name, with or without the extension; folders in front are ignored) and the column that holds its class.
  Defaults `crop_name` and `class`. **How to choose them:** a column the table does not have raises with the
  table's columns and the values of its first row.
- **Files.** Every chosen member must be a TIFF of exactly one page, grey or with samples (RGB, RGBA; contiguous
  or separate planes), in any compression tifffile decodes (LZW here). All images of one array must have one
  dtype, sample count and photometric interpretation; the error lists each kind with its count and members.
  Palette TIFFs and TIFFs of several pages are refused, naming the member.
- **Axes.** With samples: `zcyx`; grey, and the class planes: `zyx`. z is there for one image too. z is the
  order of the files, not a depth.
- **Values** are the stored samples, unchanged, in the file's dtype (native byte order).
- **Voxel size.** `None`: the resolution tags are not read (the crops here have none).
- **Access.** `plane`: one member per plane. A read unpacks the member whole, checks it against the CRC-32 of
  its header and decodes the page; the plane read last is kept, so the `c` planes and further crops of one image
  cost one decode. A class plane costs no decode once the image's size is known.

## The RAR 4 reader

- **Listing.** A RAR 4 archive has no directory. After the 7-byte signature it is a chain of blocks, each with a
  header (CRC-16, type, flags, size; a file header adds packed and unpacked size, CRC-32, unpack version, method
  and name) followed by its data. The snippet walks the chain from header to header and checks the CRC of the
  main and file headers; directories, comment and recovery blocks are passed over. No member's data is read to
  list. The listing is kept for the process, so the arrays of one binding walk the archive once (0.2 s for
  63,250 blocks here).
- **Names** are the header's bytes (UTF-8, else Latin-1), or RAR's packed UTF-16 form where the header has it,
  with `\` written as `/`.
- **Stored members** (method `0x30`) are read as they are.
- **Compressed members** (methods `0x31` to `0x35`, unpack version 29: what RAR 3 and 4 write) are unpacked by an
  implementation of that algorithm's LZ blocks: Huffman code lengths coded by a 20-symbol code and stated
  against those of the block before, the four Huffman tables (299 literal/length, 60 distance, 17 low-distance,
  28 repeat-length symbols), matches with the four last distances and the repeated low distance bits.
- **CRC-32.** Every member read is compared with the CRC-32 of its header and raises when it differs, so a
  defect of the unpacker shows as an error, not as wrong pixels.
- **Refused**, with the reason, at open: a RAR 5 archive (`Rar!\x1a\x07\x01\x00`; the catalog's rar5 snippets
  read it), one volume of a multi-volume archive, encrypted headers; and for a member that is chosen: a solid
  archive, encryption, a member that continues in another volume, unpack versions other than 29 (RAR 1.5 and
  2.x packing). Refused when the member is unpacked: a PPMd block (RAR's text compression) and a RAR VM filter
  (delta, x86, audio or RGB preprocessing); neither is in the archive this was written for. Members the glob
  does not choose may be any of these.

## Known limits

- Bytes: the archive is fetched whole, even for one member (walking its headers by range would touch every
  1 MiB block of it all the same): 703,710,812 bytes for the example.
- Time: the unpacker is pure Python, about 6 MB of output a second on these already LZW-compressed crops
  (2 ms a crop of 12 KB); all 63,228 crops are unpacked and their TIFF directories read in 2 minutes.
- Memory: the packed and unpacked bytes of one member, not a sliding window; meant for small members.
- One archive per array, and one kind of image per array.
- Tested on real data: one non-solid archive of 63,231 files written with method 3 and stored members; every
  member unpacks to its CRC-32. Grey, big-endian and deflated TIFFs, images of differing size on a canvas,
  packed UTF-16 names and the refusals were read from archives of stored members written for the test. Methods
  1, 2, 4 and 5 share method 3's format and were not met.

## Example

`examples/zenodo-11475164-incucyte-nuclei-classification.yaml`: Cell Nuclei Classification Dataset (Zenodo
11475164), one archive `cell_nuclei_classification_dataset.rar` (703,710,812 bytes): 63,228 nucleus crops in 9
folders and 3 class tables. 57,815 crops and the tables are packed with method 3, 5,413 crops are stored.

| set | folders (crops) | table: rows, classes |
|---|---|---|
| `autophagy/splits/green` | `test` 4,584, `train` 9,165, `val` 1,527 | 15,276; HighAutophagy 7,638, LowAutophagy 7,638 |
| `autophagy/splits/phase` | the same crop names in the phase channel | 15,276; the same |
| `cell_cycle/splits/phase` | `test` 9,803, `train` 19,605, `val` 3,268 | 32,676; G1 16,338, G2 16,338 |

- Every crop is a 100 x 100 RGB `uint8` TIFF (LZW with horizontal predictor), so the canvas `[100, 100]` equals
  the image. The three samples are one grey picture: see the binding's `reasons` for what was measured, and for
  its choice of `channels: [0]`.
- The tables have the columns `crop_name` (the file name without `.tif`), `treatment`, `class`, `class_group`,
  `split`; every crop has exactly one row in its set's table, and `split` equals the crop's folder.
- Each raw is one folder (`zcyx`, c = 1), and its label is the class of each crop from the set's table
  (`zyx`, ids 1 and 2).

Every plane of 40 random crops of a folder, read whole, by one channel, by rows and by strided columns, was
compared with `tifffile` on the member unpacked to its CRC-32, and its class plane with the table's row: equal.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
