# png-zip-keyed-instance-masks-i695

Reads instance labels stored as one binary grey PNG per object, where the image a mask belongs to and its object
number are both somewhere in the file's name (`A01_03_ground_truth.png`: well A01, worm 3), and presents them as
one array of instance ids: the masks of each image merged into one plane, the images stacked along z (`zyx`,
`uint16`).

It exists because the two snippets that merge such masks need the name to end in the object number:
`png-instance-masks-zip` reads `<image>_<k>.<ext>` only, and `png-instance-masks-glob` reads `<stem>_<k>.<ext>`
beside the images of the same folder. Here the number is followed by `_ground_truth`, and the images are TIFFs in
another zip whose names share nothing with the masks but the well. `png-object-masks-glob` does read these masks,
one image per array, which would make one array per well.

- **URLs.** Zip members, `<zip url>::<member or glob>` (`fnmatch` syntax, `*` also crosses `/`), or plain file
  urls, or `<dir url>/::<glob>`; several urls are taken together and a file named twice counts once. A glob
  leaves out macOS sidecars (`__MACOSX/...`, `._name`). **How to choose them:** a glob that fits the mask files
  and nothing else, e.g. `<zip>::<folder>/*_ground_truth.png`. A glob that matches nothing raises with how the
  container's files are named (each run of digits written `N`, with the count and one name of each form).
- **`key`** (must be set): a regular expression (Python `re`, searched in a zip member's name with its folders,
  or in a plain file's url) with named groups: `(?P<z>...)` around the part of the name that says which image
  the mask belongs to (the plane) and `(?P<k>...)` around the object number. Example:
  `/(?P<z>[A-E][0-9][0-9])_(?P<k>[0-9]+)_ground_truth\.png$`. **How to choose it:** bind the urls without `key`;
  the error lists how the chosen files are named, each run of digits written `N`
  (`'.../AN_N_ground_truth.png' (345 files, e.g. '.../A01_01_ground_truth.png')`). Put the z group around what
  the masks of one image have in common and the images do not, and the k group around the number that counts
  within an image; the record or the dataset's README says which is which. A chosen file the expression reads
  no key from raises (narrow the glob), and so do two files with one plane and object number (the glob covers
  two folders, or the z group leaves out part of the image's name), an object number that is not a decimal
  number from 1 to 65535, and a named group other than `z` and `k`.
- **Axes and order.** Both groups: `zyx`, one plane per z key, also when there is one key only. `k` alone:
  `yx`, every file a mask of one image. The planes are in the order of their keys: runs of digits compare as
  numbers (`2` before `10`), anything else as text. The order of the zip and of the urls is not used. This is
  the order `tiff-zip-channel-files-krokicki-104` gives its planes, so a raw read by it with a z group that
  captures the same text has the same planes in the same order. z counts images; it is not a depth.
- **Ids.** In a plane, a pixel is `k` where mask `k` is not 0, and 0 where no mask is. `k` is the number in the
  file's name, so the ids are the dataset's own numbering: a number the image lacks leaves a gap, and nothing is
  renumbered. Ids are unique within a plane, not across planes. dtype `uint16` always, whatever the masks store.
- **`overlap`** (optional): the id of a pixel that is not 0 in several masks of one image. Objects that touch
  or cross are why a dataset stores one file per object, and one plane of ids keeps one id per pixel:
  - `highest` (the default): the highest object number. The other objects lose those pixels.
  - `lowest`: the lowest object number.
  - `background`: 0. Such pixels belong to no object, and every object there loses them.

  Any other value raises with these three. **How to choose it:** leave it out unless the record or the
  dataset's documentation says which object is on top, or that crossings are to be left unlabelled. The
  snippet does not report how many pixels overlap; the example below says what was measured.
- **`pair_urls`, `pair_key`** (optional): the `urls` of the array this one pairs with (the label's raw) and a
  regular expression with a `(?P<z>...)` group that reads the plane key of each of its files, as `key` does;
  give the paired array's own `key` when it has one (its other groups, a `c` for channels, are not compared).
  `open_array` then reads those names (no file is opened) and raises unless the plane keys are this array's,
  listing the keys found on one side only. Without them the pairing rests on the binding's `reasons`, since the
  harness compares shapes only. Keys are compared as text (`07` is not `7`): write both expressions so that
  they capture the same text. Cost: the paired container's directory, which the paired array reads anyway.
- **Files.** Each mask is a grey PNG (colour type 0, any bit depth) of the size of every other mask of the
  array; the object is where the stored value is not 0. A palette, colour or alpha PNG raises, since it has no
  single value to compare with 0, and so does a file that is not a PNG or one of another size; the error names
  the file. A mask of zeros is read: its object has no pixel.
- **Access** `plane`: a plane is all the masks of its image, whatever the region asked for. `open_array` reads
  the directory the urls name (and the paired one), and the header of one mask for the height and width; no
  pixel is decoded. `read` takes each mask of the planes asked for whole with `io.fetch` (a deflated member
  cannot be read in part; the harness checks its CRC and keeps it in the dataset cache, where a fetch job puts
  the same members), decodes and merges them, and keeps the plane read last, so several crops of one plane cost
  its masks once.
- **Voxel size:** `None`; the masks carry none.

## Known limits

- An image without any object has no mask file and so no plane; with `pair_urls` that raises (the key is found
  on the paired side only), without it the harness reports the shape mismatch. Narrow the paired array's urls
  to the images that have masks.
- One request per mask, one after the other: a plane of 15 masks is 15 small requests. A host that limits
  requests per minute is the harness's to wait for (it waits when a server names a wait).
- One id per pixel: what `overlap` gives away is lost, and an object wholly under others would vanish under
  `highest` or `lowest` (and under `background` whenever it is wholly shared). The snippet does not count it.
- Only the first mask's header is read at open. A mask of another size or kind further on is found when its
  plane is read, not at open.
- Any stored value other than 0 is the object, so an antialiased or JPEG-like halo around a mask is part of it.
- The images are not read: the raw is another snippet's array.
- Tested on zip members; plain urls and directory globs go through the same `io.expand` and `io.fetch` but were
  not run against a host.

## Example

`examples/bbbc010-celegans-live-dead.yaml`: BBBC010, C. elegans in 100 wells of a plate. The raw is 200
single-page TIFFs, `<plate>_<well>_w{1,2}_<uuid>.tif`, in `BBBC010_v2_images.zip`, read by
`tiff-zip-channel-files-krokicki-104` as `zcyx` (100, 2, 520, 696) uint16. The per-worm masks are 1,407 PNGs,
`BBBC010_v1_foreground_eachworm/<well>_<NN>_ground_truth.png`, in `BBBC010_v1_foreground_eachworm.zip` (which
also holds 2,814 `.svn` copies of them, `...png.svn-base`, that the glob `*_ground_truth.png` does not match).
With `key` `/(?P<z>[A-E][0-9][0-9])_(?P<k>[0-9]+)_ground_truth\.png$` the label is `zyx` (100, 520, 696)
uint16, wells A01..A24, B01..B24, C01..C24, D01..D24, E01..E04, and `pair_urls` finds the same 100 well keys in
the raw's file names. The well's foreground mask (`<well>_binary.png`, RGBA) is a second label, read by
`png-rgba-colour-class-ids-i541`.

What the files hold (all 1,407 read): 8-bit grey PNGs of 520x696 with the values 0 and 255, deflated members of
0.2 to 0.9 kB; 11 to 15 masks per well. The numbers are not always 1..N: 14 wells lack one to three of them (A09
has 01..04 and 06..16, D18 starts at 02), so ids run up to 16 with gaps.

Checked:

- **Against an independent merge.** All 100 planes equal a merge of the same files taken from the zip fetched
  whole and read with `zipfile`, for `highest`, `lowest` and `background`.
- **Overlap.** 16,103 of the 1,396,553 pixels that are in any mask are in more than one (1.2%), in 92 of the
  100 wells, at most 4.5% of a well's worm pixels (C16) and at most three masks on one pixel. Those are the
  pixels on which `highest` and `lowest` differ and which `background` sets to 0. Under each of the three rules
  every worm keeps pixels: the ids of a plane are exactly the numbers of its files.
- **Pairing.** In every plane the union of the worm masks overlaps the foreground mask of the same plane
  (`png-rgba-colour-class-ids-i541`) with an IoU of 0.82 to 0.91 (median 0.86), and that of the next plane with
  at most 0.11. On planes 0, 21, 50 and 99 the raw's c 0 is brighter under the plane's own masks than outside
  them (e.g. 172 against 96 counts on plane 0) and its c 1 darker than under the masks of another plane (1206
  against 1855), and on plane 58 (C11) the 14 ids drawn over c 1 lie on the 14 worms seen there.
- **Regions.** A box, a z range with a step, an empty z range, a negative z and a single x column equal the
  same index of the array read whole; z past the end raises `IndexError`. `k` alone on the masks of well A09
  gives `yx` (520, 696) equal to that well's plane, and two globs given out of order give the planes in key
  order.
- **Errors**, each raised at open and naming what the files offer: no `key` (the five forms of name, one per
  plate row, with counts), a group other than `z` and `k`, no `k` group, an expression that does not compile, a
  key that fits only some of the files, an object number that is not a number, two files of one plane and
  number, an `overlap` that is none of the three, `pair_urls` without `pair_key`, a paired array with other
  wells (`Only here: 'E01', 'E02', 'E03', 'E04'`), a glob that matches nothing, a glob that also takes the
  `.svn` copies, a TIFF and an RGBA PNG given as masks.
- **On made-up files** (a stand-in `io` over local PNGs): planes `img2`, `img3`, `img10` come in that order
  from globs and a plain url given together, a 16-bit mask with the values 0 and 1 is read like an 8-bit one
  with 0 and 255, a mask of zeros leaves its id out, a macOS sidecar that a glob matches is left out, and a mask
  of another size raises when its plane is read, naming both files.
- **Cost**, from an empty cache: open 0.9 MB (the two zips' directories and one mask), a plane 24 kB and 0.2 s
  (its 15 masks, one request each), all 100 planes 3.2 MB and 19 s; read again, no bytes.

`harness smoke` on the binding: ok, raw [100, 2, 520, 696], labels [100, 520, 696] twice, 1,190,600 bytes, and
the warning `label 1: dtype uint16 is not the record's ['uint8']`: the record describes the single 0/255 mask
files, the snippet returns ids. `harness crop --n 6` made 6 crops (586,539 bytes, none rejected), each with
both labels. The example binding's `snippets_commit` is the commit before this snippet's own (a binding cannot
name the commit that adds it); a binding written by the worker names a commit that contains the snippet.
