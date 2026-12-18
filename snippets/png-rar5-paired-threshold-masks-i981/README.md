# png-rar5-paired-threshold-masks-i981

Reads PNG images that are members of one **RAR 5 archive** at a plain URL, and the **black and white mask files
with smoothed edges that pair with them by file name**, each as one array: one file per z plane. A mask is
presented as a binary mask by a threshold.

It exists because `png-rar5-paired-value-masks-i422`, which reads such an archive and pairs two folders by file
name, presents a mask as the values it stores and refuses a mask with more values than classes: a mask that was
resized or anti-aliased after it was drawn holds every grey between 0 and 255 along its outlines.
`png-antialiased-masks-i430` thresholds such masks, but only as plain files and zip members. This snippet is the
RAR 5 reader and the pairing of the first with the grey rule of the second. No dependency on the allowlist reads
RAR and a snippet may not run `unrar`, so it carries its own RAR 5 reader, headers and decompression (the one of
`png-rar5-paired-value-masks-i422`, unchanged).

- **URL.** One url: the archive's plain URL. A `<url>::<member>` url is refused (a zip member's address).
- **`members`** (needed by every array): a glob over the full member names (`fnmatch` syntax, case-sensitive,
  `*` also crosses `/`, names may hold spaces), e.g. `EBHI-SEG/Low-grade IN/image/*.png`, or one member's full
  name. macOS sidecars (`__MACOSX/...`, `._name`) are left out. Every match must be a PNG.
- **`pair_members`**: the `members` glob of the array this one pairs with. Give the raw its label's glob and the
  label its raw's. The array then holds the members that have a **partner**: a file of the same name without
  folders and extension (`label/a-001.png` and `image/a-001.png`), in the order of those names with digit runs
  as numbers, so both arrays have the same planes in the same order. Open raises when
  - a member has no partner: the error names the members without one on both sides. `unpaired: N` then leaves
    this array's N out; each array states its own number, and any other number raises again;
  - two matched files share a name (two folders in one glob);
  - a member's height and width differ from its partner's (open reads both PNG headers).

  Without `pair_members` the array is every matched member in the order of the full names.
- **Raw form** (no `mask`): the samples as stored. A grey PNG is `zyx`, an RGB PNG `zcyx` with c = R, G, B;
  `uint8` or `uint16`.
- **Mask form** (`mask: true`): the array is `zyx` `uint8`, **1 where the pixel's stored sample is at least
  `threshold` x full scale, 0 elsewhere**. A mask file is a grey PNG, or an RGB PNG whose three samples are
  equal at every pixel (grey stored as RGB; a pixel whose samples differ raises at read, with its place and
  colour). A 16-bit mask is thresholded on its 65535 scale and is `uint8` as well. An all-black file is an
  all-zero plane and a file with no pixel under the threshold an all-one plane. A file that holds nonzero
  samples and **none at the threshold** raises at read and lists its values: it is not a black and white mask
  (class values 0, 1, 2 are `png-rar5-paired-value-masks-i422`'s), and reading it would give an empty label
  without a word.
- **`threshold`** (with `mask`): above 0 and at most 1, default 0.5. The least foreground sample is
  `ceil(threshold x full scale)`: 128 of 255 and 32768 of 65535 by default.
- **`size`**: the images may differ in height and width. `[height, width]` takes the members of that size, each
  plane exactly its file. `canvas` takes all members: every plane has the largest height and the largest width
  among them, a file sits unchanged at the **top left** and the rest of the plane is 0, **pixels the files do
  not hold** (background in a mask). Left out where the members have one size, the array is all of them. A raw
  and its label take the same `size`.
- **`staged`**: `true` takes the archive whole with one `io.fetch`. Default: by range, see *Bytes*.
- **Files.** 8- or 16-bit grey or RGB PNGs, interlaced or not, decoded by libpng (`imagecodecs`); all members
  of an array of one kind. Palette PNGs, alpha, samples of 1, 2 or 4 bits and a transparent colour (tRNS) raise
  and say what the file is.
- **Voxel size** `None` (a PNG's pHYs is a print density; not read).
- **Access** `plane`: a PNG is one deflate stream, decoded whole. The plane decoded last is kept.

## Choosing params

No other tool has to look into the archive (`harness list` and `harness describe` do not read RAR); each error
lists the choices.

- `members`, `pair_members`: leave `members` out and the error lists the archive's folders as ready globs with
  file counts: `'EBHI-SEG/Adenocarcinoma/image/*.png' (795), 'EBHI-SEG/Adenocarcinoma/label/*.png' (795),
  'EBHI-SEG/High-grade IN/image/*.png' (186), ...`.
- `unpaired`: give the two globs. If members lack a partner the error names them and the number to give:
  `... 637 have a partner ... and 2 have none: 'EBHI-SEG/Low-grade IN/image/GT2012149-2-400-001.png',
  'EBHI-SEG/Low-grade IN/image/GTGT2012149-2-400-001.png'. Set params.unpaired to 2`.
- `mask`: `true` on a label whose files are black and white masks with smoothed edges.
  `png-rar5-paired-value-masks-i422` with `values: []` says what the mask files of an archive store: a few
  values are class values and stay with that snippet; *More values than the classes of a mask have (smoothed
  edges, or an image)* is this snippet's case. A class-value mask bound here by mistake raises at read and
  lists its values.
- `threshold`: leave it out. 0.5 is the pixel nearer to white than to black, where the outline of a smoothed
  shape lies. Set another value only where the dataset says where its outlines lie, or where the error of a
  read shows that the shapes are stored as a grey under full scale, and say where it comes from in `reasons`.
- `size`: where the sizes differ and `size` is left out, the error lists every size with its file count and
  first files, the canvas and the share of it that would be fill.
- `staged`: `true` where reading by range comes to most of the archive (see *Bytes*); the bytes
  `harness smoke` reports show it.

## Bytes

By range (`io.open`, 1 MiB blocks), open reads the archive's headers and the PNG header of every member and
partner; `read` the members of the planes asked for. A PNG header is 33 bytes of a stored member and the packed
bytes of a compressed one, but each costs its 1 MiB block. Where the chosen members and their partners fill the
archive, that is the whole archive in hundreds of requests, and `staged: true` takes it in one, shared by the
arrays of a job. For the example: one stage alone by range (Normal, 76 images and 76 labels) cost 27,500,737
bytes at open; all six stages touch 263 of the archive's 264 blocks, so the binding stages it: 276,013,249
bytes, 7 s. A host without Range raises `NeedsFetch` and the archive is staged whole as well.

## Known limits

- A grey file is thresholded whatever it shows: a grey photograph bound with `mask` gives a mask of its bright
  half without an error. Only a file with nonzero samples and none at the threshold raises. That also refuses a
  mask whose only shape is a faint sliver under the threshold; a lower `threshold` reads it.
- The mask is binary: no class values, no colour-coded masks, no palette indices, no instance ids from
  connected components. The background is 0 and the shapes are bright; an inverted mask is not turned round.
- The key that pairs two files is the file name without folders and extension, nothing else (no suffix such as
  `_mask`), and one archive holds both folders.
- With `size: canvas` the 0 beyond an image cannot be told from data by its value; placement is top left only.
- Each image is decoded whole; a plane and its member's bytes are in memory. The unpacker is pure Python, about
  5 MB a second.
- Refused with the reason: RAR 4, multi-volume, encrypted headers, and for a chosen member solid packing,
  encryption, compression version 1 (RAR 7), links, a missing CRC-32.
- Tested on real data: one archive, not solid, 224 x 224 non-interlaced PNGs, 8-bit RGB images and 8-bit grey
  masks, 4,348 members stored and 107 compressed with method 3. `threshold` other than 0.5, 16-bit and
  RGB-stored masks, the refusal of colours and of class values, `size`, mixed kinds, a damaged member, a host
  without Range and `staged` against range reading were exercised on synthetic RAR 5 archives of stored members.

## Example

`examples/figshare-21540159-ebhi-seg-colorectal-he.yaml`: EBHI-Seg (figshare 21540159), H&E images of colorectal
biopsy sections at 400x with ground-truth images, in one archive `EBHI-SEG.rar`: RAR 5, not solid, 276,013,249
bytes, 4,455 files. `EBHI-SEG/readme.md`, and six stage folders with `image/*.png` and `label/*.png`:

| stage folder | images | labels | array planes | foreground |
| --- | --- | --- | --- | --- |
| `Adenocarcinoma` | 795 | 795 | 795 | 67.0% |
| `High-grade IN` | 186 | 186 | 186 | 68.4% |
| `Low-grade IN` | 639 | 637 | 637 | 65.6% |
| `Normal` | 76 | 76 | 76 | 60.9% |
| `Polyp` | 474 | 474 | 474 | 53.7% |
| `Serrated adenoma` | 58 | 58 | 58 | 63.8% |

- **Images**: 8-bit RGB, 224 x 224, all stored. One raw per stage, `zcyx` (N, 3, 224, 224) `uint8`.
- **Labels**: 8-bit grey, 224 x 224; 2,120 stored and 106 compressed (101 of Adenocarcinoma, 3 of High-grade
  IN, 2 of Low-grade IN). Black with white shapes and smoothed outlines: every one of the 256 values occurs, and
  the values 16 to 239 are 2.6% to 4.1% of a stage's pixels (at most 7.4% of a file). The shapes are 255, except
  in 204 Adenocarcinoma files where they are 253 or 251. One label per stage, `zyx` (N, 224, 224) `uint8`, 1
  where the sample is at least 128.
- **Low-grade IN**: the images `GT2012149-2-400-001.png` and `GTGT2012149-2-400-001.png` have no label; the raw
  states `unpaired: 2` and holds the other 637.
- **Adenocarcinoma**: 35 labels hold no 0 pixel and read as all foreground: 33 are one value throughout (255 in
  19 files, 253 in 14), two have a lowest value of 164 and 196. No label of any stage is empty.
- **Classes**: the archive's `readme.md` names the six types (normal, polyp, low-grade intraepithelial
  neoplasia, high-grade intraepithelial neoplasia, serrated adenoma, adenocarcinoma) and does not say what the
  ground truth marks. The label keys take the stage of the folder; a human should confirm them.

Tested from a downloaded copy of the archive, through the harness loader and `io` over its range server: every
plane of the twelve arrays. The reference was taken from the archive's bytes without a RAR reader (each PNG
signature, its chunks up to IEND with their CRCs, and the member name in the header bytes before it: the 4,348
stored members). Each raw plane equals its image decoded apart from the snippet, each label plane equals its
stored label at 128 or more, in an order of names worked out in the test; 12 labels and 3 images were also
decoded with zlib and the PNG filters written out, without libpng: equal. The 106 compressed labels unpack to
the CRC-32 of their RAR headers and read as masks (the 101 of Adenocarcinoma: 63% to 100% foreground each). The foreground pixels of
each stage equal the count of samples of at least 128 taken from the files before the snippet was written.
Regions (`c`, `y`, `x` slices, z ranges with a step) equal the whole planes, and reading by range gives the
planes of the staged archive.

In the raw images, the mean colourfulness (largest minus smallest of R, G, B) is higher inside the mask than
outside it in 750 of the 760 Adenocarcinoma pairs that have both, 185 of 186 High-grade IN, 472 of 637 Low-grade
IN, 67 of 76 Normal, 385 of 474 Polyp and 34 of 58 Serrated adenoma; with the mask rolled by 56 pixels in y and
x the mean difference drops from 30.0, 32.8, 8.4, 15.8, 9.5 and 4.1 to between -1.2 and 0.5.

`harness smoke` on the binding, from ndownloader.figshare.com (which redirects to Cloudflare R2): ok, raw
shapes `[795, 3, 224, 224]`, `[186, ...]`, `[637, ...]`, `[76, ...]`, `[474, ...]`, `[58, ...]` and the labels'
`[795, 224, 224]` and so on, 276,013,249 bytes, 7 s. `harness crop --n 8`: 8 crops (21 boxes rejected for
overlap, none for content); in the previews the outlines lie on the glands.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
