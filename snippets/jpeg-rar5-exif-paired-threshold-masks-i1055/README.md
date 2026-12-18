# jpeg-rar5-exif-paired-threshold-masks-i1055

Reads JPEG photos that are members of one **RAR 5 archive** at a plain URL, and the **black and white JPEG mask
files that pair with them by file name**, each as one array: one file per z plane. A mask is presented as a
binary mask by a threshold, and a photo that carries an **Exif Orientation** tag can be read as the tag shows
it, which is the grid its mask was drawn on.

It exists because the JPEG readers for RAR 5 archives (`jpeg-rar5-glob-i936`,
`jpeg-rar5-csv-box-rows-krokicki-213`) present a mask file as the three colour samples it stores, read every
file as stored, and order the planes by full member name; `png-rar5-paired-threshold-masks-i981` pairs and
thresholds, but reads PNG. In the dataset this was written for, the photos are stored as 3650 x 3000 with an
orientation tag and shown as 3000 x 3650, and the masks are 3000 x 3650 without a tag, so read as stored the
two do not have one shape, and the turn that fits is not the same for every file. No dependency on the allowlist
reads RAR and a snippet may not run `unrar`, so the snippet carries its own RAR 5 reader, headers and
decompression (the one of `png-rar5-paired-threshold-masks-i981`, unchanged).

- **URL.** One url: the archive's plain URL. A `<url>::<member>` url is refused (a zip member's address).
- **`members`** (needed by every array): a glob over the full member names (`fnmatch` syntax, case-sensitive,
  `*` also crosses `/`), e.g. `set/segmentation/images/*.jpg`, or one member's full name. macOS sidecars
  (`__MACOSX/...`, `._name`) are left out. Every match must be a JPEG.
- **`pair_members`**: the `members` glob of the array this one pairs with. Give the raw its label's glob and the
  label its raw's. A file's **partner** is the file of the same name without folders and extension
  (`groundtruth/L_1.jpg` and `images/L_1.jpg`), and the planes are in the order of those names with digit runs
  as numbers (`L_1, L_2, ... L_10`), so both arrays have the same planes in the same order. Open raises when a
  file of either glob has no partner (it names them; narrow the globs), when two matched files share a name, and
  when the first member and its partner do not have one height and width. Without `pair_members` the array is
  every matched member in the order of the full names.
- **`exif_orientation`**: what to do with the Exif Orientation tag (in the APP1 `Exif` segment before the frame
  header). The tag says that the stored pixels are to be shown turned or mirrored; a camera writes it, a program
  that saves a new picture does not.
  - `true`: each plane is its file **as the tag shows it**: 1 or no tag as stored, 2 mirrored left to right, 3
    turned by half a turn, 4 mirrored top to bottom, 5 transposed, 6 turned a quarter turn clockwise, 7
    transposed and turned by half a turn, 8 turned a quarter turn anticlockwise. Height and width change places
    for 5 to 8. Each file is turned by its own tag, so files with different tags come out on one grid.
  - `false`: the pixels as stored.
  - left out: fine where no file has a tag other than 1. Where the first member, its partner or a member being
    read has one, the snippet raises instead of choosing, so a tagged file is never read without the binding
    saying how.

  Give an array and the one it pairs with the same value. A tag with a value outside 1 to 8, or an Exif segment
  that cannot be parsed, counts as no tag, as viewers treat it.
- **Raw form** (no `foreground`): the samples as decoded, `uint8`. A grey JPEG is `zyx`, a colour JPEG `zcyx`
  with c = R, G, B.
- **Mask form** (`foreground: bright` or `dark`): the array is `zyx` `uint8` with the values 0 and 1.
  `bright` is **1 where the stored value is at least `threshold` x 255, 0 elsewhere**; `dark` is 1 where it is
  under that, the exact complement. The param names the side of the files that is the labelled thing. A mask
  file is a grey JPEG, or a colour JPEG that is grey: a pixel's value is its luminance (0.299 R + 0.587 G +
  0.114 B, rounded), which is the sample itself where the three are equal, as they are in such a file but for a
  few pixels. Two checks at read keep a file that is not a mask from being read as one:
  - more than 1 % of its pixels with three samples that differ: a colour picture;
  - more than 10 % of its pixels with a value from 64 to 191: a picture of grey values, not two levels.

  An all-white or all-black file is a plane of one value.
- **`threshold`** (with `foreground`): above 0 and at most 1, default 0.5. The least value on the bright side is
  `ceil(threshold x 255)`, 128 by default.

`access` is `plane`: a JPEG is one entropy-coded stream, so any region of a plane costs its member whole. The
plane decoded last is kept, so the crops of one plane decode it once. `voxel_size_nm` is `None`: the density a
JPEG states (JFIF, Exif) is a print size.

## Choosing the params

Nothing here needs `harness describe`; every choice is in an error of the snippet or in the dataset's own text.

- `members`: bind without it (or with a glob that matches nothing). The error lists the archive's folders as
  ready globs with their file counts.
- `pair_members`: the other array's `members`. A label always has it; give it to the raw too.
- `exif_orientation`: bind without it. If a file is tagged, the error states each file's stored size, its tag
  and its shown size, e.g. `'.../images/L_1.jpg' is stored as [3650, 3000] (height, width) with the Exif
  Orientation 8: it is shown turned a quarter turn anticlockwise, as [3000, 3650]`, next to its partner's.
  `true` is right when the masks have the photos' shown size and no tag of their own (they were drawn on the
  displayed photo); `false` when photo and mask are stored on one grid.
- `foreground`: which side of a mask file is the thing the label key names. The dataset's description says it,
  or one look at a mask beside its photo. `harness smoke` and `describe --binding` report the share of nonzero
  label pixels: thin structures (outlines, walls) are a small share, filled cells a large one.
- `threshold`: leave it out.

## What it reads, and when

- **At open**: the archive's headers (one read where the quick open record at its end copies them all, as RAR
  writes it by default; otherwise a walk from header to header), then the first chosen member and its partner
  for their Exif segment and frame header. A stored member costs its first 16 KiB, a compressed one its packed
  bytes. No pixel is decoded.
- **At read**: the members of the planes asked for, each unpacked, checked against the CRC-32 in its header
  and decoded once. The member's own headers are checked there: its kind (bits, components) and its size, as
  shown or as stored, must be the first member's, and an error names the member and both sizes.

The other members' headers are not read at open because, in an archive of compressed members, that costs every
member's packed bytes: the whole folder at every open, for a job that reads four planes.

## Limits

- RAR 5 only (RAR 4 is refused by its signature), one volume, not solid, not encrypted, compression version 0
  (dictionaries up to 4 GiB). A member is unpacked in Python, a few seconds for a 2 MB JPEG.
- 8-bit grey and three-component JPEGs. Four components and 12-bit samples are refused at open.
- One height and width for all planes. A member of another size raises when its plane is read, not at open.
- Pairing is by file name only. Nothing in the files says that a mask belongs to its photo, so that is the
  binding's claim; see below for how it was checked on the dataset this was tested on.
- A mirrored or turned mask whose tag is missing cannot be told from its headers. The snippet turns by the tag
  and by nothing else.

## Tested on

`figshare-12206270-potato-tuber-cells` (`examples/`): `Microscopy_image_dataset.rar`, 37.5 GB, 16058 compressed
members (method 3), not solid, with a quick open record. `segmentation/images/` holds 60 photos and
`segmentation/groundtruth/` their 60 masks, of the same file names (`L_1 ... L_20`, `M_1 ... M_20`,
`S_1 ... S_20`).

- **Photos**: baseline colour JPEGs stored as 3650 x 3000 (height x width), each with an Exif Orientation: 6 on
  55 of them, 8 on five (`L_1`, `L_2`, `L_3`, `L_4`, `L_11`). Shown, all are 3000 x 3650.
- **Masks**: baseline colour JPEGs of 3000 x 3650 without an Exif segment: white, with black lines along the
  cell walls. 56 of the 60 have three equal samples at every pixel; `L_3`, `S_18`, `M_18` and `S_9` hold 195 to
  500 pixels (of 10.95 million) whose samples differ, which is why the mask form takes the luminance.
- **Binding**: raw `zcyx [60, 3, 3000, 3650]` and label `zyx [60, 3000, 3650]`, both `uint8`, both with
  `exif_orientation: true` and the other's glob as `pair_members`; the label with `foreground: dark`. The label
  is 0 and 1 on every plane, 1 on 6.3 % to 10.8 % of a plane.
- **That the turn is right** was checked on all 60 pairs, each plane read whole through the snippet: the
  correlation between the label and the photo's brightness is -0.24 to -0.44 on 59 planes as read (the walls are
  darker than the cells) and within 0.03 of zero for the label turned by half a turn or mirrored either way,
  the only other placements of that shape. The photo read with `exif_orientation: false` is the same plane
  turned back (`L_1`, tag 8: the plane as shown equals the stored one turned a quarter turn anticlockwise),
  and on the stored pixels the mask fits only turned a quarter turn clockwise for `L_1` (tag 8) and
  anticlockwise for `M_10` and `S_20` (tag 6): the reverse of the turn each tag shows, as it must be. `L_18` shows no correlation in any placement: its
  cells are full of dark granules. Its overlay was looked at instead, and the lines lie on its cell walls.
- `harness smoke`: ok, shapes as above; warnings only that the record states no dtype. `harness crop --n 4`
  made 4 crops from 13.6 MB, and their previews show the label's lines on the cell walls.
- Errors exercised on the real archive: no `members` and a glob without a match (the six folders with their
  counts), `exif_orientation` left out on the raw, on the label and on an unpaired raw, `exif_orientation:
  false` on a paired array (the two sizes), a `pair_members` that covers a third of the files, an unknown
  `foreground`, `threshold` without `foreground`, and the photos read as a mask (100 % of the pixels coloured).

One thing in the dataset that no reader mends: `images/M_4.jpg` and `images/M_6.jpg` are the same file, and
their two masks agree on 98.1 % of the pixels: one photo with two masks, on two planes.
