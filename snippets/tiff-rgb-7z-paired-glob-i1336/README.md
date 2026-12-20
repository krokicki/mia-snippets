# tiff-rgb-7z-paired-glob-i1336

Reads a set of single-page TIFF images of one size that are members of a **7z archive** as one array, one member
per z plane: colour patches as `zcyx` (the samples of a pixel as c), and the masks stored beside them, one file
per patch, as `zyx`: grey masks with their own values, and masks **drawn in one colour per class** as class ids. It was written for a training set published as one solid `.7z` of 1024 x 1024 RGB patches
(`Training/patches/patch_<N>.tiff`) with a mask file for each (`Training/masks/mask_<N>.tiff`).

It differs from the catalog's other 7z TIFF readers in four ways:

- **Colour pages.** `tiff-7z-canvas-glob-krokicki-122` reads grey pages that run along C and Z and refuses a
  colour page (`YXS`). Here a colour page is one plane and its samples are c.
- **Planes ordered and paired by the number in the name.** A glob's matches sorted as text run `patch_1`,
  `patch_10`, `patch_100`, `patch_1000`, `patch_1001`, ... Here the planes are in the order of what the glob's
  `*` stands for, numbers by value, and `paired` checks at open that a raw and its label hold the same numbers.
- **Colour-coded masks as ids** (`colours`). The example's masks are RGB images, black with each vessel class
  filled in one colour, and JPEG-compressed, so a class is not one value but the values near one colour.
- **Every chosen member is kept once unpacked**, compressed TIFFs included: `tiff-7z-split-stacks-glob-i846`
  reads by range and only stacks stored plain, and the canvas readers keep 1 GiB. A set of thousands of
  compressed patches in a solid LZMA folder (no blocks to start at) can only be read by unpacking the folder
  from its start, so this reader does that once and holds what the arrays chose.

The 7z container is parsed as `tiff-7z-canvas-glob-krokicki-122` parses it.

## What it reads

- **URLs.** One URL, the plain URL of one 7z archive. A `<url>::<member>` URL is refused: that form is a zip
  member's address, which the harness looks up in a zip directory. The members are named by `params.members`.
- **The 7z container** is parsed here, over the standard library's `lzma` (no `py7zr`): the signature header, the
  header (plain or packed, as 7-Zip writes it), folders, the streams packed in each folder with their sizes and
  CRC32s, and the file names. Directories and empty files have no bytes and are not members. A folder is unpacked
  when it has one coder, **Copy, LZMA or LZMA2**; a chosen member in any other folder (a BCJ or Delta filter
  chain, PPMd, BZip2, Deflate, AES encryption) raises at open with the codec ids. An archive in several volumes
  is not read. Every member unpacked is checked against the archive's CRC32.
- **Members** (`members`). A glob with exactly one `*` over the full member names, or one member's full name.
  `*` stands for any text, `/` included, and is the only wildcard: `?` and `[` are themselves. What the `*`
  stands for in a name is the member's **key** (`12` for `patch_12.tiff` under `.../patch_*.tiff`).
- **Order.** Plane k is the member with the k-th smallest key. Keys are compared run by run, runs of digits as
  numbers and the text between them as text: `1, 2, 10, 100`, not `1, 10, 100, 2`, and `007` is `7`. Two
  members of one key under one glob (`patch_7` and `patch_07`) raise. The order is not the order the archive
  stores its members in.
- **Pairing** (`paired`). The glob of the other array of a pair, in the same archive. Open fails unless both
  globs match the same set of keys, so plane k of the raw and plane k of the label are the patch and the mask of
  one number: the pairing rests on the number in the names, which is checked, not on equal counts.
  `skip_unpaired: true` leaves the members without a partner out of both arrays instead.
- **TIFFs.** Each member is a TIFF (or BigTIFF) of exactly one page: grey or palette (`YX`), or colour with the
  samples interleaved (`YXS`) or in separate planes (`SYX`). Any compression tifffile decodes with imagecodecs
  (none, LZW, Deflate, JPEG, ...). The header of every chosen member is read at open; all must have one height,
  width, number of samples and sample type, and the error where they do not counts each kind and names a file of
  each. A member that is not a TIFF, or has several pages, raises at open and is named.
- **Samples as stored.** The samples are the file's (tifffile's decoding: a YCbCr JPEG comes out as RGB): no
  colour profile, no palette lookup (a palette page is its indices), no scaling. An alpha or other extra sample
  is one more c.
- **Class ids from colours** (`colours`). For colour members of 8 bits a sample: the list of the classes'
  colours, the background first. A pixel's value is the place in the list of the colour nearest to its samples
  (the least sum of squared differences over the samples; of two as near, the first listed), as `uint8`. Every
  pixel gets an id: there is no value for 'no class'.
- **Array.** Colour members: axes `zcyx`, c the samples in file order (R, G, B). Grey members: `zyx`. Colour
  members with `colours`: `zyx` class ids. z is there for one member too. z is a
  stack of independent images in key order, not depth. dtype is the files' (`uint8` under `colours`). `access` is `plane`: a file is one
  plane and any region of it costs decoding the file. Voxel size `None`: nothing in the files is read as one
  (the resolution tags of patches cut from a slide are not relied on).

## What it costs

A 7z folder is one compressed stream that can only be unpacked from its first byte, and a *solid* archive is one
folder for every member, so nothing can be read by range.

- `open_array` stages the archive whole with `io.fetch` (once per job; the job's byte cap must cover it), then
  unpacks the folder forward as far as the last member the array chose, and reads the TIFF header of each chosen
  member on the way. Nothing is decoded at open.
- **The stored bytes of every chosen member are kept in memory** (the TIFF files as the archive holds them), 5
  GiB at most for an archive. A member of 64 KiB or more whose first 64 KiB deflate to under three quarters is
  held deflated (zlib level 1): a TIFF stored plain; a compressed one is held as it is.
- That pass is shared by **every array of the process over the archive**. With `paired`, an array chooses its
  partner's members too, so the pass that opens the raw keeps the label's files and the label opens from memory,
  wherever the two folders lie in the stream. Without `paired`, an array whose members lie before the place the
  pass has reached starts the folder again.
- `read` decodes the files of the planes it is asked for, from the kept bytes, in whatever order they are asked
  for. The planes last decoded are kept (256 MiB an array), so the channels of a plane asked for one after
  another cost one decoding; under `colours` the ids of a plane are worked out once, when it is decoded.
- Only where the chosen members pass 5 GiB are the oldest dropped, and a plane that was dropped unpacks its
  folder again from the start.

For the example (one LZMA folder, 4.15 GB packed, 7.67 GB unpacked, 14548 members; the raw and the label of the
training set, 6544 JPEG-compressed TIFFs each, the patches last in the folder): the raw opens in 160 s, one pass
over the whole folder with the headers of the 6544 patches read; the label then opens in 0.5 s from memory
(its 6544 headers); the process holds 3.02 GB of members (2.73 GB of patches, 0.29 GB of masks) and peaks at 3.5
GB; a 1024 x 1024 plane of the raw and of the label together reads in 0.07 s. `harness smoke` takes 2 min 36 s
with the archive staged.

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them); no other tool has to read
the archive.

- `members`: bind without it once. The error lists the archive's folders with the number of files of each
  extension and a first name, e.g. `6544 .tiff in 'VascularModelDataset/Training/patches/' (e.g.
  'VascularModelDataset/Training/patches/patch_1.tiff')`. Write the glob as that folder and file name with the
  number replaced by `*`: `VascularModelDataset/Training/patches/patch_*.tiff`. A glob that matches nothing gets
  the same list. Bind a raw per folder of patches (training, testing).
- `paired`: on a raw the glob of its label, on the label the glob of its raw, both arrays naming each other. If
  the keys differ, the error gives both counts, how many keys are in both and the first names without a
  partner; then either the globs are wrong or files are missing, and `skip_unpaired: true` on both arrays
  leaves those out. A raw without a label needs no `paired`.
- `colours`: only for a label whose files are colour (without it such a label is `zcyx`, which smoke refuses
  for a label). Bind it once as an empty list, `colours: []`. Open then decodes 64 of the label's files, spread
  evenly through the array, and fails with the colours they hold, e.g. `[0, 0, 0] is 89.31% of the pixels and
  in 64 of the files; [0, 0, 255] is 6.02% of the pixels and in 37 of the files; ...`. A colour there is the
  mean of the pixels whose samples lie in one bin of 64 values each (0-31, 32-95, 96-159, 160-223, 224-255),
  and colours under 0.01% of the pixels are counted, not listed: they are the pixels between two colours where
  an edge is blurred.
  - List the colour the files are mostly made of first (id 0, the background) and then one colour per class,
    rounded to what was drawn (`[255, 0, 0]` for a stated `[254, 1, 0]`). The ids are the places in the list.
  - Which class a colour is the files do not say. Take it from the record or the dataset's description, and
    say in the binding's reasons where it is from; where nothing says, say that the ids are colours.
  - A class that none of the 64 files holds is not stated. If the record names more classes than colours are
    stated, do not guess one: a pixel of a colour that is not in the list gets the id of the nearest one.
  - A mask stored grey needs no `colours` and is read with its own values.

Whether a label's values are class ids, instance ids or 0 and 255 is for the binding to say (`harness describe
--binding` measures them).

## Known limits

- The whole archive is fetched before anything is read, and open unpacks it up to the last chosen member:
  about a minute per 3 GB unpacked for an LZMA folder. A job that reads one crop pays this too. An archive
  larger than the job's byte cap cannot be read at all (the example record's `LobuleModelDataset.7z`, 12.2 GB
  against 5 GB).
- The chosen members are held in memory as stored: a binding whose arrays choose more than the process may hold
  (the harness's memory limit, 10 GB unless set) fails with `MemoryError`; past 5 GiB members are dropped and
  read again by unpacking, which is slow, not wrong.
- One page per file, one size per array. Members of differing height and width are refused (no canvas); stacks
  and time series are `tiff-7z-canvas-glob-krokicki-122`'s and `tiff-7z-split-stacks-glob-i846`'s.
- Under `colours` every pixel takes the nearest listed colour. Where lossy compression (JPEG) blurs the edge
  between two classes, the pixels on it lie between the two colours and take whichever is nearer, or a third
  class whose colour lies between them (purple `[128, 0, 128]` between black and magenta would): a line a
  pixel or two wide along edges, not checked for. In the example 99.96% of the label pixels lie within 16 of
  a listed colour in every sample, and none further than 48.
- A colour that is not in the list is not noticed at read: its pixels take the nearest listed colour's id.
- Colours are not instance ids: all vessels of a class have one id.
- One `*` in a glob. Members that two wildcards would be needed for are bound as several arrays.
- No voxel size is read from the files.
- An archive in several volumes (`.7z.001`), a header kept in an external stream and folders of other codecs
  are refused with a message.
