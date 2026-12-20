# jpeg-rar4-zip-member-canvas-class-i1460

Reads JPEG pictures that are members of a **RAR 4 archive** (the format of RAR 1.5 to 4.x, first bytes
`Rar!\x1a\x07\x00`), where the archive is itself a **member of a zip** (`<zip url>::<member>.rar`) or lies at a
plain url. One picture per z plane on a canvas the binding gives, since the pictures differ in size (`zcyx`
uint8, c = R, G, B); and, with `classes`, the class of each picture as a label on the same planes (`zyx` uint8).

Written for `mendeley-w7jjcx7gj6-idc-grading-histopathology` (issue #1460): three RAR 4 archives of H&E
photographs, one per tumour grade, readable only as deflated members of Mendeley's whole-dataset zip. The
catalog's other RAR 4 readers take TIFFs at a plain url (`tiff-rar4-canvas-class-table-i928`) or BMP and PNG
pictures of one size (`bmp-png-rar4-zip-member-paired-masks-i1394`); the `rar5` snippets refuse RAR 4.

No dependency on the allowlist reads RAR and a snippet may not run `unrar`, so `snippet.py` carries its own RAR 4
reader: the one of `bmp-png-rar4-zip-member-paired-masks-i1394` (block headers, unpack version 29, three
filters), unchanged. Every member read whole is checked against the CRC-32 the archive keeps of it.

## What it reads

- **url**: one, in one of two forms:
  - `<zip url>::<member>`, the archive as a zip member (`harness list <zip url>` gives the name). `io.fetch`
    stages it: a deflated member is fetched and inflated by the harness, which checks its CRC;
  - the plain url of a RAR 4 archive.

  The archive is always taken whole (`io.fetch`): a RAR 4 archive has no directory, its members are found by
  walking from header to header, and most are compressed. The plain url of a zip raises with the zip's members,
  to be named as `<zip url>::<member>`.
- **`members`** (needed): an `fnmatch` pattern over the full member names, or a list of patterns whose matches
  are taken together. Case-sensitive (`*.jpg` does not match `x.JPG`), `*` also crosses `/`
  (`BC_IDC_Grade_1/*` is every file below that folder). RAR 4 stores names with `\`; they are written with `/`.
  Every match is one z plane, in the order of the member names with runs of digits compared as numbers
  (`4x/2_...` before `10x/10_...`). A match must be named as a JPEG file (`.jpg`, `.jpeg`, `.jpe`, `.jfif`, in
  any case); any other raises and names it. **How to choose it:** bind without it, or with a pattern that
  matches nothing. The error lists the archive's files by folder and ending as ready globs, with the number in
  each and one name:
  `the archive's 259 files are 'BC_IDC_Grade_1/4x/*.JPG' (3 files, e.g. '07_BC_G1_9106_4x_2.JPG'), 'BC_IDC_Grade_1/4x/*.jpg' (42 files, ...), ...`.
- **`canvas`** (needed): `[height, width]` of every plane. A picture lies at the top left of its plane,
  unchanged, with 0 beyond it. A picture higher or wider than the canvas is cut at the canvas's bottom and right
  edges, and its label covers the same part. **How to choose it:** bind without it. Open reads every matched
  picture's JPEG frame header, and the error lists every size with its count and one member, and the smallest
  canvas that holds all:
  `The 259 pictures of members have 6 sizes (height x width: pictures), read from every JPEG frame header: 3024 x 4032: 168 (e.g. '...'); 956 x 1276: 47 (...); ... The smallest canvas that holds every one whole is [3024, 4032]`.
- **`classes`** (optional; makes the array the label). Plane k holds the class id of picture k over the
  picture's own height x width (cut at the canvas) and 0 on the rest of the canvas. Either
  - a mapping of **top folder** names to ids from 1 to 255, e.g. `{BC_IDC_Grade_1: 1, BC_IDC_Grade_2: 2}`: the
    class of a file is the *first* folder of its member name (`BC_IDC_Grade_1/10x/x.jpg` -> `BC_IDC_Grade_1`).
    The last folder is never read: here it is the magnification, not a class; or
  - one id from 1 to 255 for every picture of the array (`classes: 2`), for an archive that is one class and
    whose folders say nothing (or that has none).

  **How to choose it:** bind `classes: {}`. The error lists the top folders of the matched files with their
  counts, as does a mapping that misses a folder. Which id a folder gets is the binding's choice.
- **The pictures**: baseline or progressive JPEGs of 8 bits, grey or of 3 components, decoded by imagecodecs
  (libjpeg-turbo) to R, G, B. A grey JPEG gives its one sample as R, G and B. EXIF orientation is not applied:
  the stored rows and columns are presented. A JPEG of 12 bits or 4 components raises at open; a member that is
  not a JPEG despite its name raises at open with its first bytes; a JPEG the decoder does not read raises when
  its plane is read.
- **Axes.** Raw: `zcyx`, `(pictures, 3, canvas height, canvas width)`, `uint8`. Label: `zyx`, `(pictures, canvas
  height, canvas width)`, `uint8`. z is one picture per plane, never a depth: the pictures are independent.
- **Voxel size.** None. The JFIF density of the files this was written on is 1:1 or 72 dpi (the record's
  inspection), a camera's default and not a measurement.
- **Access** is `plane`: a picture is one JPEG stream inside one RAR member, so any region of a plane costs its
  member whole. The plane built last is kept, so the channels of one picture cost one unpacking. A label plane
  reads nothing: the sizes are known from open.
- **Open reads headers only.** The archive's block headers are walked (no member's data read), then the first
  bytes of each matched member are unpacked as far as its JPEG frame header: 2 KiB first, more when an EXIF
  block lies before it. The sizes are kept for the process, so a label opens from its raw's.

## The RAR 4 reader, and its limits

- Stored members (method 0x30) and members packed by RAR 3 / 4 (methods 0x31 to 0x35, unpack version 29, LZ
  blocks).
- Filters: RAR 3 writes a filter as a program for a virtual machine; like RAR's own unpacker the snippet
  recognises the programs RAR writes by length and CRC-32 and undoes delta, 24-bit picture and audio. The x86
  and Itanium program filters are refused by name, as is an unknown program.
- Refused, each with a message that names the member: solid archives, encrypted members or headers,
  multi-volume archives, PPMd blocks (RAR's text compression), other unpack versions, RAR 5 (the catalog's
  `rar5` snippets read that).
- The unpacker is pure Python: 0.34 s for a 1.7 MB JPEG of 3024 x 4032 with its decoding, 0.12 s for one of
  641 KB (measured; JPEG data hardly compresses, so RAR mostly copies it).
- The label is the class over the whole picture, not an outline of anything in it.
- A canvas that holds the largest picture leaves a small picture in the top left corner of a plane of zeros;
  the label says where the picture is.

## Tested on

`examples/mendeley-w7jjcx7gj6-idc-grading-histopathology.yaml`: the three members
`BreastCancer_IDC_Grade_1/2/3.rar` of `https://data.mendeley.com/public-api/zip/w7jjcx7gj6/download/3`
(deflated; 239,315,047, 315,664,383 and 301,846,396 bytes inflated), each RAR 4, not solid, read in that order.

- 922 JPEG members: 259, 366 and 297, of which 13, 45 and 50 are stored and the other 814 packed with method
  0x33. **Every one** was unpacked, passed its CRC-32, and decoded to the size its frame header states (script
  run by hand: 0 failures; 240,278,468 + 316,535,909 + 302,616,870 unpacked bytes). No PPMd block and no
  refused filter occurs.
- Sizes (height x width), from all 922 frame headers: 3024 x 4032 (543), 956 x 1276 (236), 1574 x 2100 (101),
  958 x 1280 (30), 960 x 1280 (9), and one each of 1632 x 2025, 1576 x 2098 and 2345 x 2421. All colour. The
  binding's canvas is [3024, 4032].
- Raw: `zcyx` (259 | 366 | 297, 3, 3024, 4032) uint8; nothing but 0 beyond each picture's own extent. Mean
  R, G, B of one plane 110, 84, 89 (H&E: red above blue above green).
- Label: `zyx` (259 | 366 | 297, 3024, 4032) uint8 with `classes: {BC_IDC_Grade_1: 1, BC_IDC_Grade_2: 2,
  BC_IDC_Grade_3: 3}`: plane k is the grade's id on exactly picture k's height x width (checked on all 922).
- `harness smoke` from an empty cache: ok in 21 s, 857,365,662 bytes fetched (the three archives, Grade 1, 2, 3
  in that order); 5 s once they are staged. `harness crop --n 8`: 8 crops in 5 s, tissue in each, label ids
  1, 2 and 3.
- On files made for the test (a RAR 4 archive of stored members, served by a local range server): the plain
  url of a RAR 4 archive (also the real Grade 1 archive served that way), the archive as a member of a deflated
  zip, a grey JPEG, a picture cut at the canvas, regions with steps and a range of z, a list of globs, the
  constant class, and each error: no `members`, a glob that matches nothing, a match that is not named as a
  JPEG, no `canvas`, `classes` of `{}`, with a missing folder and with an id of 300, the plain url of a zip, a
  RAR 5 archive, two urls.
