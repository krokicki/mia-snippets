# bmp-png-rar4-zip-member-paired-masks-i1394

Reads BMP and PNG pictures that are members of a **RAR 4 archive** (the format of RAR 1.5 to 4.x, first bytes
`Rar!\x1a\x07\x00`) and presents them as one array, one picture per z plane. The archive may itself be a member
of a zip. With `values` the array is a label: each mask's stored values mapped to ids. With `images` the masks
are paired by file name with the pictures of another folder.

It exists because no dependency on the allowlist reads RAR, a snippet may not run `unrar`, and the one RAR 4
snippet in the catalog (`tiff-rar4-canvas-class-table-i928`) reads TIFFs and refuses members packed with RAR's
filters, which RAR lays over every BMP. The snippet carries its own RAR 4 reader in `snippet.py`: the block
headers, the decompression (unpack version 29) and three filters. Every member it unpacks is checked against the
CRC-32 the archive keeps of it.

- **URL.** One url, in one of three forms:
  - the plain url of a RAR 4 archive;
  - `<zip>::<member>`, the archive as a zip member (`harness list <zip>` gives the name);
  - the plain url of a zip that holds the archive. The snippet reads the zip's first bytes, lists it, and takes
    its one `.rar` member; with several, or none named `.rar`, the error lists the zip's members and `archive`
    names the one.

  The zip member is fetched and inflated by `io.fetch` (range requests for a large member, CRC-checked by the
  harness); the archive is always taken whole, since a RAR 4 archive has no directory and its members are
  compressed.
- **`members`** (needed): an `fnmatch` pattern over the full member names (case-sensitive; `*` also crosses
  `/`), e.g. `dataset_forsubmit/imgbmp/*.bmp`. RAR 4 stores names with `\`; the snippet writes them with `/`.
  Every match is one z plane, in the order of the member names with runs of digits compared as numbers (`2.bmp`
  before `10.bmp`). **How to choose it:** bind without it, or with any pattern. A missing pattern, or one that
  matches nothing, raises with the archive's files by folder and extension, the number in each and one name,
  and with the text of its short text members (`.txt`, `.md`, `readme`, up to 4 KiB each, three at most):
  `the archive's 313 files are 'dataset_forsubmit/*.txt' (1 file, e.g. 'statement.txt'), 'dataset_forsubmit/GroundTruth/*.bmp' (104 files, e.g. '1.bmp'), ...; its text member 'dataset_forsubmit/statement.txt' (329 bytes) says: '...'`.
- **`archive`** (optional): only for the plain url of a zip with more than one `.rar` member or none named so;
  the member's full name. **How to choose it:** the error for such a zip lists its members.
- **`images`** (optional, for masks): the glob of the pictures the masks belong to, which is the `members` of the
  raw that the label pairs with. Plane k is then the mask whose file name without folders and extension equals
  that of picture k (`groundtruth_mask/12.png` for `imgbmp/12.bmp`), in the pictures' order, so the pairing is by
  name and not by two folders happening to sort alike. A picture without a mask, a mask without a picture or a
  name that occurs twice raises with the names; a mask whose height or width differs from its picture's raises
  with both sizes. Nothing is resampled or padded. Without `images` the planes are in the masks' own order and
  are compared with nothing.
- **`values`** (optional; the label form): a mapping from every stored value of the masks to its id (0 to
  65535), e.g. `{0: 0, 1: 1}`. For masks with several samples a stored value is its samples in quotes:
  `{'0,0,0': 0, '255,0,0': 1}`. The array is then `zyx`, `uint8` (`uint16` above id 255). **How to choose it:**
  bind `values: {}`. The error lists the distinct values of the first mask with their pixel counts:
  `The first mask, 'dataset_forsubmit/groundtruth_mask/1.png' (8-bit grey PNG), holds 2 distinct values: 0 (770459 px), 1 (15973 px)`.
  Nothing is thresholded: a mask that holds a value the mapping lacks raises when it is read, with that mask's
  distinct values. Thousands of them say the file is a picture (or a mask with smoothed edges), not class
  values; the error says so. Without `values` a grey mask is presented as stored, which is an integer array too,
  but unchecked.
- **Files.** BMP: uncompressed (compression 0), header of 40 bytes or more, 24 or 32 bits a pixel (both
  presented as RGB; the fourth byte of a 32-bit pixel is unused in this layout and dropped) or 8 bits with a
  palette (grey if every palette colour is grey, else RGB through the palette); rows bottom-up or top-down.
  PNG: grey or RGB, with or without alpha, 8 or 16 bits (decoded by imagecodecs); palette PNGs and PNGs below 8
  bits are refused. All pictures of one array must have one height, width, sample count and dtype: the error
  lists each kind with its count and members, and a narrower `members` chooses. 24- and 32-bit BMPs are one kind.
- **Axes.** Several samples: `zcyx`, c = red, green, blue (then alpha, for a PNG that has it). Grey pictures and
  the label form: `zyx`. z is one picture per plane, never a depth: the pictures are independent.
- **Voxel size.** None. A BMP's pixels-per-metre field is not read: it is 0 in the pictures this was written on
  and 2834 (72 dpi, a drawing program's default) in their masks, a screen setting and not a measurement.
- **Access** is `plane`: a read unpacks one member (the archive is staged once) and the last plane is kept, so
  the channels of one picture cost one unpacking.

## The RAR 4 reader, and its limits

- Stored members and members packed by RAR 3 / 4 (methods 0x31 to 0x35, unpack version 29, LZ blocks).
- Filters: RAR 3 writes a filter as a program for a virtual machine, and its own unpacker runs none of them: it
  recognises the six programs RAR writes by length and CRC-32. The snippet does the same and undoes the three
  that RAR puts on pictures: delta, 24-bit picture (a row-above predictor) and audio (which RAR also chooses
  for parts of photographs). The x86 and Itanium program filters are refused by name, as is an unknown program.
- Refused, each with a message that names the member: solid archives, encrypted members or headers,
  multi-volume archives, PPMd blocks (RAR's text compression), other unpack versions, RAR 5 (the catalog's
  `rar5` snippets read that).
- The unpacker is pure Python. A 2.4 MB BMP takes 0.2 to 1 s (the audio and picture filters are byte loops), a
  5 KB PNG a few ms. Opening an array unpacks only the start of each member, as far as its header (or to the end
  of a filter block that covers it): 3 s for 104 BMPs.
- A text member in the listing is decoded as UTF-8, else as GB 18030, else as Latin-1; it is there to be read by
  the binding's author and decides nothing.

## Tested on

`mendeley-jks43dkjj7-cervical-nucleus-seg`: one zip (97,450,891 B) whose only member is `dataset_forsubmit.rar`
(97,737,120 B, RAR 4, 313 files, all method 0x33). All 313 members unpack to their CRC-32; the 208 BMPs are
packed with filters (delta with 1, 3 and 4 channels, picture, audio; 64 of the 104 raw pictures have audio blocks).

- `imgbmp/*.bmp`: 104 pictures, each 1024 x 768, 24-bit, bottom-up: `zcyx` (104, 3, 768, 1024) uint8. Every
  plane equals what imagecodecs decodes from the unpacked member.
- `groundtruth_mask/*.png`: 104 masks, each 1024 x 768, 8-bit grey, values 0 and 1 in every one (0.75 % to 4.4 %
  of the pixels are 1): `zyx` (104, 768, 1024) uint8 with `values: {0: 0, 1: 1}`, on their pictures' grid (the
  outlines lie on the nuclei).
- `GroundTruth/*.bmp`: 104 pictures, 1024 x 768, 64 of them 32-bit and 40 24-bit, which is the whole difference
  in their sizes (3,145,784 and 2,359,352 bytes). They read as RGB (`zcyx`), the 32-bit `1.bmp` after a 24-bit
  one and the reverse. They are the nuclei cut out of the picture on white, with soft edges (about 15,000 colours
  in one): not class values, so `values` refuses them, and the binding does not bind them.
- 8-bit palette BMPs and top-down BMPs were checked on files made for the test, not on a deposit.
