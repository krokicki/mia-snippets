# png-rgb-targz-folder-class-glob-i1609

PNG images of one height and width but of **mixed PNG kinds**, members of one gzip-compressed tar (`.tar.gz`)
chosen by a glob over their names, one image per z plane as 8 bit colour: `zcyx`, uint8, c = red, green, blue.
With `params.classes` the same members in the same order are the images' **class label**: `zyx`, uint8, each
plane filled with the id of the folder that holds its image directly.

It was written for a deposit of 304,097 H&E patches whose only annotation is the folder a patch lies in
(`<study>/<train|val|test>/<til-positive|til-negative>/<name>.png`) and whose writer stored each patch in the
smallest PNG kind that holds it, so one folder mixes RGB with alpha, RGB, palette and grey PNGs.

## What the array holds

| the PNG is | a plane's red, green and blue are |
|---|---|
| RGB, 8 bit | the stored samples |
| RGB with alpha, 8 bit | the stored red, green and blue; alpha is left out (below) |
| palette, 1, 2, 4 or 8 bit | the colour that the file's table (PLTE) gives each pixel's index |
| grey, 8 bit | the stored value, three times |
| grey, 1, 2 or 4 bit | the value on the scale 0..255 (times 255, 85 or 17), three times |
| grey with alpha, 8 bit | the stored grey value, three times; alpha is left out |

These are one thing, the colour of a pixel, written in different ways; nothing is rescaled, gamma-corrected,
blended with a background or resampled. A 16 bit PNG is not read (open raises and counts the kinds).

**Alpha** is never part of the array. By default (`alpha: opaque`) it is left out only where it says nothing:
`read` checks, on every image it decodes, that alpha is 255 on every pixel, and raises otherwise, naming the
image, the number of such pixels and their rows and columns. A transparent colour (a `tRNS` chunk) counts as
alpha. `alpha: ignore` reads the stored colours unchecked.

**Order.** The planes are the matched regular files sorted by full member name as strings, whatever order the
archive stores them in. z is the image's place in that order, not depth: the images are separate pictures.

**The label.** Bind it with the raw's `urls`, `members`, `start`, `count` and `planes`, plus `classes`. Raw and
label then choose and sort the members in the same code and share one pass over the archive, so plane k of the
label is the class of plane k of the raw. A plane is the id at every pixel: the class of the picture, not an
outline of anything in it. Reading the label reads no byte.

**Links** (symbolic or hard) that the glob matches are left out: a link in a tar has no bytes of its own. An
error that lists the folders says how many matching links were passed.

`voxel_size_nm` is None: nothing in the files is read as a pixel size. `access` is `plane`.

## How the archive is read

A tar.gz has no index and a gzip stream can only be inflated from its first byte. `open_array` inflates it once,
by range reads through `io.open` (1 MiB first, doubling to 32 MiB a request), walking the tar's headers, until
the last member wanted (match `start` + `count`) or the archive's end, and reads the 29-byte PNG header of every
member it takes. It is never fetched whole and no pixel is kept. For each member it keeps a copy of the
inflater's state at the 1 MiB step the member starts in; `read` re-enters the stream there, so a plane costs its
own member and at most 1 MiB of compressed bytes before it, which `io`'s block cache already holds. The bytes of
a job are therefore the archive up to the last member bound, once.

## Params, and how each is chosen

None needs `harness describe`: bind, run `harness smoke`, and read the choices from the error.

- **`members`** (needed): a glob over full member names (`fnmatch`, case-sensitive, `*` also crosses `/`), or one
  member's full name. Bound without it, open raises with the folders of the archive's first 256 files (or first
  `count` files) and the number of files in each, in archive order; a glob that matches nothing raises with the
  folders of the whole archive (a pass to its end, which a large archive's byte cap ends first: see `count`).
- **`count`**: how many members the array holds; the pass stops at that match. Needed where the archive is larger
  than the job's byte cap. Without it a glob is looked for to the archive's end, and if the cap ends that pass
  the error says how many files it passed, how many matched and which folders it saw. Fewer matches than
  `start + count` raise with the number there are.
- **`start`** (default 0): the matches left out before the first one taken, in archive order, so that `start`
  and `count` bind the matches `start+1 .. start+count`: the part after one already bound, or a part that
  holds the folders wanted. It saves no bytes: the pass still inflates the archive up to match `start+count`.
- **`classes`**: folder name -> id (1..255), and the array becomes the label. The class of an image is the last
  folder of its path. Bind `classes: {}` to learn the names: the error lists the folders the chosen images lie
  in with the number of images in each. Names that no chosen image lies in are ignored, so one mapping serves
  every label of a dataset. The ids are the binding's choice (the files state none); 0 is "no class".
- **`alpha`**: `opaque` (default) or `ignore`, as above. Choose `ignore` only after the error of `opaque` has
  shown what the alpha of the named image is and the dataset's description says it marks nothing in the image.
- **`planes`**: the number of planes the array must have (smoke's `shapes` gives it); open fails on another, so
  a changed archive is noticed instead of shifting z.

The images must all have one height and width; where they differ, open raises with each size, the number of
images that have it and the first of them by name, and the binding narrows `members` to one size per array.

## Limits

- One archive per array (`urls` has one entry). Plain tar, zip, tar.bz2 and tar.zst need other snippets; a file
  that does not start with the gzip magic raises and says so.
- The cost of a part grows with how far into the archive it ends, not with its size: a part that starts 4 GB in
  costs 4 GB on every job. An archive cannot be bound beyond the job's byte cap.
- The pass keeps one copy of the inflater's state (its 32 kB window and its tables) per 1 MiB of archive that
  holds a bound member's start.
- `count` and `start` count matches in the archive's stored order, so a part is "the first N as stored", not
  "the first N by name"; within the part the planes are sorted by name. Whether a folder is complete in a part
  only a pass to the archive's end can say.
- A hard link is skipped like a symbolic link, also where the glob matches only the link and not its target.
- The class is the folder name and nothing else: no metadata table is read.

## Tested on

`zenodo-6604094-tcga-til-patches` (`examples/`), `TCGA-TILs.tar.gz`, 6,940,185,821 bytes, read through the
harness's `io` from zenodo.org:

- the example binding (the first 100 matches, 3,145,728 bytes fetched): 96 RGB with alpha, 3 RGB and 1 palette
  PNG, 63 under `til-negative` and 37 under `til-positive`. Every plane equals the member of that name decoded
  by a separate decoder written for the test (zlib and the PNG filters in numpy, the palette looked up in the
  file's PLTE); the palette member
  `uvm/train/til-negative/TCGA-VD-AA8S_76dd19c6fe11a4b1e3a9374529834696.png` (z 26, 104 colours) was read
  directly after an RGB-with-alpha member (z 63) and before an RGB member (z 75), each equal to its reference;
  the label holds 1 on planes 0..62 and 2 on planes 63..99, as the folders of the sorted names say.
- the `uvm` study (`members: TCGA-TILs/images-tcga-tils/uvm/*/til-*/*.png`, `count: 2466`, 62,914,560 bytes):
  2,375 RGB with alpha, 28 RGB, 60 8 bit palette and 3 4 bit palette PNGs, all 2,466 planes equal to the
  reference; label 2,422 planes of 1 and 44 of 2.
- `start: 2400, count: 100` holds the matches 2,401 to 2,500 of the archive's order, equal to the reference.
- one member by name: a 4 bit palette PNG, and the one 8 bit grey PNG found (file 13,201 of the archive).
- alpha: 255 on every pixel of all 17,901 RGB-with-alpha PNGs among the archive's first 18,175 files (its first
  400 MB), measured apart from the snippet; the snippet's own check passed on every image it decoded in these
  tests.
- a synthetic archive with every kind in the table, a `tRNS` chunk, alpha that is not 255, 16 bit, a size that
  differs, a text file, symbolic and hard links, and members behind several MiB of other data (not committed:
  a pull request adds one snippet directory and nothing else).
