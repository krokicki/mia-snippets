# png-palette-jpeg-tar-pairs-glob-i1175

Reads the PNG and JPEG members of a plain, uncompressed tar archive (`.tar`) as one array: the files a glob over
their names matches, one per z plane. It does what `png-jpeg-tar-glob-krokicki-171` does (the tar is walked by
range reads and never fetched whole) and adds three things:

- a **palette PNG** is read as its stored palette indices (`palette: index`), the ids of a mask saved as an
  indexed PNG, as `image-targz-palette-glob` does for tar.gz;
- two arrays are **paired by name** (`partner`), not by position or count, so an image array and a mask array
  hold the same images in the same order even where the tar does not interleave them or a file has no partner;
- the walk is bounded by **bytes** (`start`, `stop`), so one array is one folder, a run of folders, or the tar.

A member with samples (RGB) is returned as a `c` axis, `zcyx`; the format is taken from each member's first
bytes, not its name.

## Params

- **URL.** Exactly one per array: the tar's plain URL. The members are named by a param, not by
  `<url>::<glob>`, because `io` reads `::` as a zip member.
- **`members`** (needed): a glob over the full names of the tar's files (`fnmatch` syntax, case-sensitive: `*`,
  `?`, `[...]`; `*` also crosses `/`), e.g. `MPP20/Prostate/*/ALL/*.jpg`. A leading `./` of a name is dropped
  before it is matched. Only regular files match, and never a `._<name>` file (the AppleDouble file macOS tar
  writes beside `<name>`).
  - **Names that hold `[`.** In a glob `[` opens a character class, so the `[d=7.59601,x=...]` of a QuPath tile
    name is not matched by itself: write `[[]` for a `[` of the name (`* [[]d=7.59601,*].png`), or use `*` across
    it. A value that is one file's whole name always matches that file, brackets and all. An error about a glob
    that holds `[` and matched nothing says so.
  - One file: its whole name. Without `partner`, `stop` or glob characters the walk stops at that file; a name
    that holds `[`, `*` or `?` needs `count: 1` for that.
- **`partner`** (optional): the glob of the array this one pairs with, written as `members`: the masks' glob in
  the image array, the images' glob in the mask array. The walk then collects both sets, and the array keeps
  only the members whose **key** a partner file has too, ordered by key. The key of a file is its full name
  without its extension (`.jpg`, `.png`: a last `.` followed by 1 to 8 letters or digits), so
  `<folder>/<tile>.jpg` and `<folder>/<tile>.png` pair. Two arrays that name each other, with the same `key`,
  `start`, `stop` and `count`, get the same keys in the same order, so z index k of the label is z index k of
  the raw. A member without a partner is left out (a tile without a mask is not in the raw array, and nothing
  is painted for it). A file that both globs match raises.
- **`key`** (optional): a regular expression searched in every matched name, of `members` and of `partner`
  alike; the key is then its groups (the whole match when it has none). For arrays whose names share only a
  part, e.g. `(?:images|masks)/([^/]+?)(?:_mask)?\.png$`. A name it does not match raises. Two files of one
  array with one key raise, with or without `key`: the plane order would be arbitrary.
- **`palette: index`** (optional): a palette (indexed-colour) PNG member, of bit depth 1, 2, 4 or 8, is returned
  as its stored palette indices, `uint8` with no `c` axis. A decoder returns the palette's colours instead, so
  the file is re-wrapped in memory as a greyscale PNG with the same `IDAT` bytes (the method of
  `png-palette-index-glob`) and the decoder's stretch of 1/2/4-bit samples is undone exactly. Without the param
  a palette PNG raises at open and the error names the param, so an indexed colour picture is never read as ids
  by accident. Members that are not palette PNGs are not affected by it.
- **`start`**, **`stop`** (optional): the bytes of the tar header the walk starts at and stops before, instead
  of the tar's first byte and its end. Files outside them are not seen and cost nothing. Both are multiples
  of 512 that the listing gives: `start` must be the first header record of a member and `stop` the byte behind
  a member (where the next header lies); any other byte raises.
- **`count`** (optional): how many planes the array is to have. The walk stops at the file that completes the
  `count`-th plane (the `count`-th match of `members`; with `partner`, the `count`-th key both have) and fewer
  raise. Files further in are not seen. `stop` bounds a walk without counting; `count` is for a folder whose
  end the listing did not reach, or for a check of the number.

## Choosing the params: the listing

Bind the tar's URL with no `members`. `open_array` then fails, and its error lists the folders of the tar's
first 256 files (or its first `count` files) from `start`, in the tar's order: each folder with its number of
files, their extensions and the bytes its files lie between, e.g.

```
'MPP20/Prostate/5fe08b37-e6eb-942a-a4ce-507361c4911e_102333/ALL/' (154 files: 77 .jpg, 77 .png; bytes 2048 to 4834304),
'MPP20/Prostate/0e99786b-efbd-e936-5e70-bad7ef5912da_122209/ALL/' (62 files: 31 .jpg, 31 .png; bytes 4835328 to 6552064), ...
```

The first byte is the header of the folder's first file (`start`), the second the byte behind its last file
(`stop`). `start: 4835328, stop: 6552064` is the second folder alone; `stop: 6552064` is the first two. When
the walk stopped before the tar's end the error says at which byte, and that the last folder may hold more;
`start: <that byte>` lists on from there. `harness smoke` shows the error; nothing else is needed to choose
the params. An array that finds nothing to read, or fewer planes than `count`, fails with the same list over
its whole walk, preceded by what it matched: `77 files match params.members ..., 0 match params.partner ... and
0 keys are in both`, with one key of each side when no key is shared.

The extensions say which files are images and which masks; whether a `.png` is a palette PNG the open says
(the error names `palette: index`).

## What is read, and when

- **Reaching the members.** A tar has no index. Its files lie one after another, each behind a 512-byte header
  that states its name and size (pax and GNU long-name headers included). `open_array` opens the tar with
  `io.open` and walks the headers from `start`, going from one to the next by the size field, to `stop`, the
  `count`-th plane or the tar's end. `io` reads in 1 MiB blocks and asks for at most 8 MiB in one request:
  - **a file of 4 MiB or more is hopped over**: its body is not fetched, and the header behind it costs one
    request of 1 MiB;
  - **behind a smaller file the walk reads on**, 8 MiB in one request (never past `stop`), and the headers in
    those bytes cost nothing more. A folder of small files is thus read through, bodies included: its own
    bytes, in few requests, which is what a rate-limited host (Zenodo) makes one wait for. The bodies are in
    `io`'s block cache afterwards, so the second array of a pair and the planes read later fetch nothing again.

  The tar is never fetched whole, unless the server has no Range or Content-Length (`NeedsFetch`), where
  `io.fetch` stages it.
- **Files.** PNG (8 or 16 bit; grey, grey with alpha, RGB or RGBA; palette with `palette: index`) or JPEG.
  After the walk `open_array` reads the first bytes of every member it keeps: the PNG `IHDR` chunk, or the JPEG
  frame header behind its EXIF segments, which state height, width, samples and bit depth. Files that are not
  all of one size and type fail at open, with each size, its number of files and one file name. No pixel is
  decoded at open.
- **Axes.** A file without samples (a grey image, palette indices) is `zyx`. A file with samples is `zcyx`, `c`
  in the file's sample order (R, G, B). With one file the `z` axis is dropped (`yx`, `cyx`).
- **Plane order.** By key: the full name without its extension, or `key`'s groups. It is not the tar's order.
- **Values** are the decoder's (`imagecodecs`), unchanged, and a palette PNG's indices as stored. Nothing is
  remapped. JPEG is lossy, so a JPEG is fit for raw images, not for ids.
- **Access.** `plane`: one file is one z plane, and PNG and JPEG are decoded whole, so any region of a plane
  costs its whole member, one range read of the member's bytes. The last decoded member is kept, so the three
  `c` planes of one image are decoded once. What is decoded is checked against what the header said at open.
- **dtype.** The file's (`uint8`, or `uint16` for a 16-bit PNG). **Voxel size:** `None`; PNG and JPEG
  resolution fields describe print size.

## Known limits

- Bytes, requests and time: every job walks the headers again (the block cache is per job), from `start` to
  `stop`. Past files under 4 MiB that costs every byte of that span, whether or not a plane of it is read
  afterwards, in requests of 8 MiB one after another. A span of more than the job's cap raises
  `BudgetExceeded`. One array over a whole tar of small files costs the tar (928 MB for the example's
  MPP20.tar, about 111 requests one after another; not tried, and a host that limits requests makes one wait
  for each); a run of folders by `start` and `stop` costs that run.
- Without `stop` or `count` the walk goes to the tar's end, also for a glob that names one folder: the snippet
  cannot know that no match lies further in. A wrong glob on a large tar walks as far before it fails.
- Pairing is by key only. The snippet does not look into the files to see that a mask belongs to a tile, and it
  cannot compare two arrays: the binding's `reasons` say why the names pair, and both arrays must be given the
  same `key`, `start`, `stop` and `count`. A member without a partner is left out silently; the numbers are in
  the error only when nothing or too little is left.
- The default key cuts one extension: `a.ome.png` and `a.jpg` have different keys, and need `key`.
- `start`, `stop` and `count` are taken from a listing of the tar as it is. If the file at the URL is replaced,
  a byte that is no longer a header raises; one that happens to be a header of the new tar does not.
- No class or label is made from a folder name, and ids are not renumbered.
- A 1/2/4-bit grey PNG raises at open (the decoder rescales its samples to 0..255). A PNG whose transparency
  chunk makes the decoder add an alpha sample, or a JPEG whose samples the decoder converts (CMYK), raises at
  `read`, where the decoded shape differs from the header's. A palette PNG's transparency is dropped with its
  palette.
- Samples are exposed as stored: an RGBA member has 4 `c` planes. A crop holds one `c` plane.
- Each member is read whole into memory, so this is for tiles and photographs, not for slide-sized images.
  Files of differing size cannot be one array.
- Only a plain tar: a `.tar.gz`, `.tar.bz2` or `.tar.xz` fails at open, as the first 512 bytes are no tar
  header. Sparse members and links are not read. One tar per array.
- The listing counts regular files by the folder part of their names; it shows 40 folders at most and says
  how many there are. A folder whose files the tar does not store together is listed with the bytes of its
  first and last file, which then span other folders' files too.

## Example

`examples/zenodo-14039591-grandqc-artifact-test-tiles.yaml`: the GrandQC artifact test set (Zenodo 14039591),
H&E tiles of 318 slides with class masks of slide artifacts, in three plain tars (MPP10, MPP15, MPP20:
1.0, 1.5 and 2.0 um/px). In `MPP20.tar` (928,040,960 B) each slide is a folder
`MPP20/<Organ>/<case>/ALL/` of 512 x 512 tiles `<case> [d=7.59601,x=...,y=...,w=3889,h=3889].jpg` (RGB JPEG) and
masks of the same name `.png` (8-bit palette PNG, 8 palette entries, indices 0..7: 0 non-annotated, 1 tissue,
2 fold, 3 dark spot and foreign object, 4 pen marker, 5 edge and air bubble, 6 out of focus, 7 background).
The binding reads the tar's first folder: the raw as `zcyx` (77, 3, 512, 512) and the label as `zyx`
(77, 512, 512), both `uint8`, each naming the other as `partner`, with `stop: 4834304`. What was checked on
the data:

- `harness smoke` of the binding passes and fetched 5,242,880 bytes in 21 s; `harness crop --n 4` wrote 4
  crops with their labels for the same bytes.
- The mask the issue names, `... [d=7.59601,x=101118,y=27224,w=3889,h=3889].png`, read after a JPEG tile of the
  same folder (it is z 0), holds the ids 0 (202,364 pixels), 1 (59,075) and 2 (705). Read by its whole name
  (`members: <the name>`, `count: 1`) it gives the same plane.
- All 77 masks equal an independent decode of the same bytes (zlib inflate and PNG unfiltering, written out for
  the test), and for the named mask the palette looked up at the indices equals the colours the PNG decoder
  returns. Over the folder the ids are 0: 52.4%, 1: 46.5%, 2: 0.1%, 3: 1.1% of the pixels.
- Pairing: the 77 names of the two arrays are equal apart from the extension, in the same order. Overlays of
  three pairs show the mask's fold (id 2) on a tissue fold and its foreign-object strokes (id 3) on the threads
  lying across the tile.
- The tar does not interleave tiles and masks: the listing's first 256 files end inside the third folder with
  22 `.jpg` against 18 `.png` (the folder holds 38 and 38).
- Several folders in one array: `members: MPP20/Prostate/*/ALL/*.jpg`, `partner: MPP20/Prostate/*/ALL/*.png`,
  `stop: 20625920` (the end of the sixth folder in a listing with `count: 700`) opens as `zcyx`
  (341, 3, 512, 512), and the label, with the globs exchanged and `palette: index`, as `zyx` (341, 512, 512),
  with equal names in equal order over the six folders (77 + 31 + 38 + 32 + 74 + 89 pairs), a span of 20.6 MB. Every
  seventh mask of it holds the ids 0, 1, 2, 3, 5 and 6. `start: 4835328, stop: 6552064` opens the second folder
  alone (31 planes). These are not in the example binding, which keeps to the folder the issue's draft binds.
- A region read (a 256 x 256 box of one plane, one `c` of the raw) equals the same box of the whole plane.

The ids are returned as stored, so 0 is "non-annotated" and 1 "tissue". The harness takes nonzero pixels as
annotated, which fits: only the non-annotated area is 0.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
