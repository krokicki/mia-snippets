# tiff-png-tar-size-pair-krokicki-600

Reads the TIFF and PNG members of a plain, uncompressed tar archive whose folders mix images of several sizes
and sample types, and whose labels lie in other folders under the same file names, in another format or type.
One array holds the files of one size and type of one folder, one per z plane, with nothing padded. Three things
are this snippet's own:

- **one plane order for both formats**: the planes lie in the order of the files' *keys* (the name without its
  folder and its extension) with digit runs compared as numbers, `misc-5` before `misc-10`, for a TIFF folder
  and a PNG folder alike;
- **`size` and `dtype`** choose the group of a folder's files that an array holds, and the error for a missing
  or wrong one lists every group as the params that bind it;
- **`pair`**: a label names its raw's folder and group, and its planes are then the files that carry the keys
  of that group, in the raw's order. Open fails unless both folders hold the same keys.

It covers, for such a tar, what `tiff-tar-glob-i560` (TIFF, a glob, no size) and
`jpeg-png-tar-size-glob-krokicki-299` (PNG, `size`, names ordered as text) each do in part. It supersedes
neither: `foreground` and JPEG are not here.

- **URL.** Exactly one per array: the tar's plain URL. The members are named by a param, not by
  `<url>::<glob>`, because `io` reads `::` as a zip member.
- **Reaching the members.** A tar has no index. Its files lie one after another, each behind a 512-byte header
  that states its name and size (pax and GNU long-name headers included). `open_array` walks the headers by
  range reads from the tar's first byte, or from the header at `start`, to the `count`-th match or the tar's
  end. A file of 4 MiB or more is hopped over: its body is not fetched and the header behind it costs one
  request of 1 MiB. Behind a smaller file the walk reads on, in reads that double from 1 MiB up to 32 MiB
  (which `io` sends as four requests at once), so a folder of small files is read through, bodies included,
  and reading its planes afterwards fetches nothing again. The tar is fetched whole only where the server has
  no Range or Content-Length (`NeedsFetch`).
- **Every file's size and type is known at open.** As the walk passes a matched file it reads what the file
  says of itself: a TIFF's directory, a PNG's `IHDR` chunk. The format is taken from the file's first bytes,
  not its extension. No pixel is read at open, and no file is first met at `read`.
- **One walk per folder.** A walk and what it found are kept for the job, by url, glob, `start` and `count`.
  The arrays that bind one folder group by group, and the labels whose `pair` names it, walk it once.
- **`members`** (needed): a glob over the full names of the tar's files (`fnmatch` syntax, case-sensitive: `*`,
  `?`, `[...]`; `*` also crosses `/`), e.g. `annotated_mn_datasets/train/images/*.tif`: the images of one
  folder. A leading `./` of a name is dropped before it is matched. Only regular files match, and never a
  `._<name>` file (the AppleDouble file macOS tar writes). A matched file that is neither TIFF nor PNG raises,
  naming it. A name without glob characters is one file: the walk stops at it and the array has no z axis.
- **Choosing `members`, `start` and `count`: the listing.** Bind the tar's URL with no `members`. `open_array`
  then fails, and `harness smoke` shows its error, which says what the tar holds:
  1. the folders of the tar's first 256 files (or its first `count` files) from `start`, in the tar's order,
     each with its number of files, their extensions and the byte of its first file's header, e.g.
     `'annotated_mn_datasets/train/images/' (121 files: 121 .tif; first header at byte 317212672)`, and the
     byte at which the walk stopped (`params.start: <that byte>` lists on from there; the last folder of a
     walk that stopped may hold more files than it shows);
  2. where it stopped before the tar's end: the file whose header is the first behind each of 15 bytes spread
     evenly over the rest of the tar, which shows the folders further in and a byte before each to list from.

  A folder's `first header at byte N` and its file count, from a listing that passed the whole folder, are the
  array's `start` and `count`. Nothing else is needed; a glob that matches nothing, or fewer files than
  `count`, fails with the same folder list.
- **`start`** (optional): the byte of the header the walk starts at. Files before it are not seen and cost
  nothing. It must be the first header record of a member; any other byte raises.
- **`count`** (optional): how many files the glob is to match, of every size together. The walk stops at the
  `count`-th match in the tar's order; fewer matches raise. Without it every header to the tar's end is read.
  A match further in is not seen, so `count` is the full number of a folder (tar stores a folder's files
  together).
- **Choosing `size`, `dtype` and `planes`: the group list.** Bind `members` (with `start` and `count`) without
  `size`. If the matched files are of one size and type the array opens. If not, `open_array` fails and lists
  every group, the largest first, each written as the params that bind it, with its first and last key in
  plane order:

  ```
  the 121 files params.members 'annotated_mn_datasets/train/images/*.tif' matches in <url> are not of one size
  and type, and one array holds files of one size and type, unpadded; give params.size and params.dtype (and
  params.planes), one array per group: size: [520, 696], dtype: uint16, planes: 77 (y, x; 'IXMtest_A15_s5_w1...'
  to 'IXMtest_P24_s9_w1...'); size: [768, 869], dtype: uint8, planes: 13 (y, x; '2022-03-18_RPE1-3' to
  '2022-05-27_RPE1-3'); ...; size: [768, 869], dtype: uint16, planes: 7 (y, x; '2022-05-27_RPE1-2197' to
  '2022-10-14_U2OS-10'); size: [1024, 1024], dtype: uint8, planes: 7 (y, x; '2023-05-31_misc-5' to
  '2023-05-31_misc-11'); ...
  ```

  Write one array per listed group, each with the same url, `members`, `start` and `count`.
- **`size`** (optional): `[height, width]` in pixels. Where files of one height, width and type differ in
  samples (grey and RGB), the list shows `size` as `[samples, height, width]` (1 for grey), which selects one.
- **`dtype`** (optional): the sample type as the list names it (`uint8`, `uint16`, ...). Needed where files of
  one size differ in type; harmless elsewhere. `size` or `dtype` that name no group, or more than one, raise
  with the list.
- **`planes`** (optional): how many z planes the array is to have, as the list states it. Another number
  raises, so a tar that changed does not shift z unnoticed.
- **Plane order.** The files of the group, sorted by key with every run of digits compared as a number,
  whatever order the tar stores them in; the key's text decides between two keys that differ only in how a
  number is written. Two matched files of one key (`a.tif` and `a.png`, or one name in two folders) raise: one
  glob is one folder.
- **`pair`, for a label.** A label's files often cannot be chosen by their own size and type: masks of 8-bit and
  16-bit images may all be 8-bit, and a mask's type says nothing of its raw's. So a label names its raw:
  - `pair`, `pair_start`, `pair_count`: the raw array's `members`, `start` and `count`, given alike so that the
    walk is shared;
  - `pair_size`, `pair_dtype`: the raw array's `size` and `dtype`, which name one group of the pair's files.
    Without them on a pair of several groups, the error lists the groups as `pair_size`, `pair_dtype` and
    `planes`.

  The label's planes are the files its own `members` matches whose keys are the keys of that group, in the
  group's plane order: plane k of the label is the file named like plane k of the raw. Open fails
  - unless `members` and `pair` match **the same set of keys** (the error names the files only one side has):
    give both globs one folder each;
  - unless the label files of the group are of one size and type (the error names the files of each kind);
  - unless that size is the group's height and width.

  The label's own type and format are its files': a `uint8` PNG mask of a `uint16` TIFF raw is a `uint8` array.
  `size` and `dtype` are not given beside `pair`. Where the label files of one raw group are of two kinds (some
  hold ids, some 0 and 255), the group is bound in parts: the raw's `members` and the label's `members` and
  `pair` narrowed to globs, or plain names, that match the files of one kind. The key sets of the narrowed
  globs are compared as before.
- **Files.** TIFF of one page, grey (photometric MINISBLACK, one sample) or RGB, integer or float samples,
  strips or tiles, any compression `tifffile` decodes with `imagecodecs`. PNG of 8 or 16 bits: grey, grey with
  alpha, RGB or RGBA. A file with several pages, a palette, or another photometric raises at open with what it
  holds.
- **Axes.** `zyx` for grey files; `zcyx` for files with samples, `c` in the file's sample order. A glob always
  gives a z axis, also for a group of one file; a `members` that is a plain name gives `yx` or `cyx`. z is the
  order of the files, a stack of independent images, not a depth. Values and dtype are the files', in native
  byte order.
- **Access.** `plane`: a z plane is one member. Of an uncompressed TIFF strip `read` fetches only the bytes of
  the rows asked for; of a compressed TIFF, the strips or tiles the region meets, which are decoded. A PNG is
  one stream: its member is taken and decoded whole, and the last one decoded is kept. What is decoded is
  checked against what the file said at open.
- **Voxel size:** `None`. TIFF and PNG resolution fields of such files are print sizes or absent.

## Known limits

- Bytes: every job walks the headers again (`io`'s block cache is per job), from `start` to the last file
  wanted. Past files under 4 MiB that costs every byte of that span, whether or not a plane of it is read. Put
  `start` at the folder. A listing from the tar's first byte reads its first 256 files through and looks at 15
  places further in (at most 16 MiB each): 533 MB of the example's tar.
- A wrong glob on a large tar without `count` walks to the tar's end, or to the job's cap, before it fails. To
  see what a large tar holds, leave `members` out: that walk is bounded.
- The key is the name without folder and extension, nothing else: label files named `<name>_mask.tif` do not
  pair with `<name>.tif`, and the error then names the files of both sides. There is no param to cut a prefix
  or suffix from a key.
- `pair` compares the keys of everything the two globs match, not only of the group read: a label folder that
  lacks one file of another group fails too, until both globs are narrowed.
- The snippet checks names, sizes and types, never content: that the mask named like an image shows that image
  is the dataset's word.
- A raw array and its label must both come from a glob, or both from a plain name: a glob's array has a z axis
  and a plain name's has none.
- Nothing is padded or cropped: files of each size are an array of their own, which may have one plane.
- No class ids are made from colours, and no binary mask from a picture (`tiff-tar-glob-i560` has `foreground`).
  Masks are read as stored: a mask of 0 and 255 is an array of 0 and 255.
- A palette PNG or a 1/2/4-bit grey PNG raises at open: the decoder would turn indices into colours and rescale
  low bit depths. A PNG whose transparency chunk makes the decoder add a sample raises at `read`. MINISWHITE
  and palette TIFFs raise; the TIFF `Orientation` tag is not applied; a multi-page TIFF raises.
- A compressed TIFF stored as one strip, and any PNG, is decoded whole for any region of it.
- The looks further in of a listing find headers by the `ustar` magic, so they find nothing in a tar of the old
  V7 format, and a byte they give is the header that holds the file's size: where a pax or long-name record
  lies before it, a walk from that byte reads that one file's name cut short. A folder's `first header at
  byte N`, which a walk found, has neither problem.
- `start`, `count` and `planes` are taken from the tar as it is. If the file at the URL is replaced, a `start`
  that is no longer a header raises, and so does another number of files.
- Only a plain tar: a `.tar.gz` that is gzip, a `.tar.bz2` or `.tar.xz` fails at open, as its first 512 bytes
  are no tar header (the example's file is named `.tar.gz` and is a plain tar). Sparse members and links are
  not read. One tar per array. The folder list shows 40 folders at most, the group list 40 groups.
- The walks kept for a job are the 16 made last, and are shared only between arrays with the same url, glob,
  `start` and `count`.

## Example

`examples/s-biad2809-micronuclei-fluorescence.yaml`: mnDINO's annotated micronuclei images (BioImage Archive
S-BIAD2809), one plain tar of 1,105,448,960 bytes named `annotated_mn_datasets.tar.gz`. Per split it holds
`nuclei_masks/<name>.tif`, `images/<name>.tif` and `mn_masks/<name>.png`, in that order, the images of several
microscopes in one folder. The binding reads the train split whole: 7 raw arrays, one per group of
`train/images`, each with its nuclei mask and its micronucleus mask (21 arrays).

What the snippet's listings gave (from byte 0, then from the byte each stopped at):

| folder | files | first header at byte |
|---|---|---|
| `train/nuclei_masks/` | 121 .tif | 1536 |
| `train/images/` | 121 .tif | 317212672 |
| `train/mn_masks/` | 121 .png | 639097344 |
| `annotated_mn_datasets/` itself (`README.md`, `metadata.csv`) | 2 | 639630848 |
| `validation/nuclei_masks/` | 47 .tif | 639655424 |
| `validation/images/` | 47 .tif | 751738368 |
| `validation/mn_masks/` | 47 .png | 864449024 |
| `test/nuclei_masks/` | 64 .tif | 864641536 |
| `test/images/` | 64 .tif | 984464896 |
| `test/mn_masks/` | 64 .png | 1105218048 |

The groups of the three image folders, as the group list gives them, and what the masks of each group are
(measured on every file, with the tar fetched whole outside the harness and its members decoded straight from
it):

| split | size | dtype | planes | first key .. last key | nuclei_masks (TIFF) | mn_masks (PNG) |
|---|---|---|---|---|---|---|
| train | 520 x 696 | uint16 | 77 | `IXMtest_A15_s5_..` .. `IXMtest_P24_s9_..` | uint16 ids | uint16 ids |
| train | 768 x 869 | uint8 | 13 | `2022-03-18_RPE1-3` .. `2022-05-27_RPE1-3` | uint8, 0 and 255 | uint8, 0 and 255 |
| train | 2960 x 2960 | uint16 | 12 | `20X_c0-DAPI_A1_Tile-10` .. `C2-20X_c0-DAPI-GFP_B3_Tile-10` | uint16 ids | uint16 ids |
| train | 768 x 869 | uint16 | 7 | `2022-05-27_RPE1-2197` .. `2022-10-14_U2OS-10` | uint8, 0 and 255 | uint8, 0 and 255 |
| train | 1024 x 1024 | uint8 | 7 | `2023-05-31_misc-5` .. `2023-05-31_misc-11` | uint8, 0 and 255 | uint8, 0 and 255 |
| train | 512 x 512 | uint8 | 3 | `2023-05-31_misc-1` .. `2023-05-31_misc-3` | uint8, 0 and 255 | uint8, 0 and 255 |
| train | 2720 x 2720 | uint16 | 2 | `C1-20X_c0_B3_Tile-5`, `C1-20X_c0_phalloidin_C3_Tile-18` | uint16 ids | uint16 ids |
| validation | 520 x 696 | uint16 | 39 | `IXMtest_B04_s4_..` .. `IXMtest_P15_s3_..` | uint16 ids | uint16 ids |
| validation | 2960 x 2960 | uint16 | 3 | `20X_c0-DAPI_A1_Tile-50` .. `C2-20X_c0-DAPI-GFP_B3_Tile-16` | uint16 ids | uint16 ids |
| validation | 2720 x 2720 | uint16 | 2 | `C1-20X_c0_B3_Tile-24`, `C1-20X_c0_phalloidin_C3_Tile-15` | uint16 ids | uint16 ids |
| validation | 768 x 869 | uint16 | 1 | `2022-10-14_U2OS-1` | uint8, 0 and 255 | uint8, 0 and 255 |
| validation | 768 x 869 | uint8 | 1 | `2022-05-26_RPE1-2198` | uint8, 0 and 255 | uint8, 0 and 255 |
| validation | 512 x 512 | uint8 | 1 | `2023-05-31_misc-4` | uint8, 0 and 255 | uint8, 0 and 255 |
| test | 520 x 696 | uint16 | 43 | `IXMtest_A09_s1_..` .. `IXMtest_P21_s4_..` | uint16 ids | uint16 ids |
| test | 512 x 512 | uint8 | 12 | `2023-05-31_misc-HFF-revt-01_s5` .. `2023-05-31_misc-MCC13_rfpcyto_w1cDAPI_s47` | uint8, 0 and 255 | uint8, 0 and 255 |
| test | 2960 x 2960 | uint16 | 3 | `20X_c0-DAPI_A1_Tile-130` .. `C2-20X_c0-DAPI-GFP_A1_Tile-5` | uint16 ids | uint16 ids |
| test | 2720 x 2720 | uint16 | 2 | `C1-20X_c0_B3_Tile-15`, `C1-20X_c0_phalloidin_C3_Tile-44` | uint16 ids | uint16 ids |
| test | 768 x 869 | uint16 | 2 | `2022-10-14_U2OS-4`, `2023-05-31_misc-1` | **two kinds** | **two kinds** |
| test | 1024 x 1024 | uint8 | 1 | `2023-05-31_misc-MAX_2021_1_12_BAY18_..-20x_DAPI` | uint8, 0 and 255 | uint8, 0 and 255 |
| test | 512 x 512 | uint16 | 1 | `2023-05-31_misc-HFF-revt-01_s17` | uint8, 0 and 255 | uint8, 0 and 255 |

What was checked on the data:

- **The key sets.** In each split the three folders hold the same keys (121, 47 and 64), so every `pair` opens.
- **Every plane of every group of all three splits**, read through the snippet from the tar behind a local
  range server, equals its file decoded straight from the tar: the raw, the nuclei mask and the micronucleus
  mask of the same key at the same z, whole planes and a 256 x 256 box of each (232 keys, 696 files; the masks
  of the test group of two kinds file by file, see below).
- **Order.** In the train 1024 x 1024 group the keys are `2023-05-31_misc-5, -6, -7, -8, -9, -10, -11` in all
  three arrays: `misc-10` is plane 5, where text order puts it first. Text order differs from this order in
  6 of the 20 groups.
- **The masks are of two encodings**, by the microscope of the image and not by its type. Ids: `nuclei_masks`
  hold 0..n without gaps in every file of the uint16 groups 520 x 696, 2960 x 2960 and 2720 x 2720, and their
  `mn_masks` are 16-bit PNGs with ids from 0 (up to 187; one train file has a gap). Foreground: in the
  other groups both masks are `uint8` with the two values 0 and 255, whether the raw is `uint8` or `uint16`.
  No mask of the tar is empty. A binding therefore names the first `instance` and the second `binary`.
- **The test group of two kinds.** For `pair_size: [768, 869], pair_dtype: uint16` of the test split the
  snippet raises for both mask folders: `... are not of one size and type ...: uint8 768 x 869 (y, x): 1 files
  ('annotated_mn_datasets/test/nuclei_masks/2022-10-14_U2OS-4.tif'); uint16 768 x 869 (y, x): 1 files
  ('annotated_mn_datasets/test/nuclei_masks/2023-05-31_misc-1.tif')`. `2022-10-14_U2OS-4` has masks of 0 and
  255, `2023-05-31_misc-1` masks of ids (0..75 and 0..82). Bound file by file, each opens and equals its file:
  the raw with `members: annotated_mn_datasets/test/images/<key>.tif, start: 984464896`, a label with
  `members: annotated_mn_datasets/test/nuclei_masks/<key>.tif, start: 864641536, pair:
  annotated_mn_datasets/test/images/<key>.tif, pair_start: 984464896` (arrays `yx`, 768 x 869).
- **The files.** Every TIFF is one page, MINISBLACK, uncompressed, one strip, written by tifffile; the tiles
  are 17.5 MB each and are hopped over by the walk (the rows of a 256-row box of one are 1.5 MB). The PNGs are
  grey, 8 or 16 bit, at most 26 kB.
- **Bytes** (local range server): the walk of `train/images` 232,783,872 bytes in 240 requests; all 21 train
  arrays opened and every plane read, 649,068,544; validation 238,026,752; test 241,422,336.
- **`harness smoke`** of the example binding on the archive's own host: ok, raw shapes (77, 520, 696),
  (7, 1024, 1024), (13, 768, 869), (7, 768, 869), (3, 512, 512), (12, 2960, 2960), (2, 2720, 2720) and the same
  for the two labels of each, 427,819,008 bytes fetched, 7 min 35 s (the host gave about 1 MB/s that day). Its
  11 warnings are all `dtype uint8 is not the record's ['uint16']`, on the uint8 raws and masks: the record
  measured one ImageXpress image and one mask.
- **`harness crop --n 4`** (seed 1) of the example binding: 4 crops made, none rejected, 456,130,560 bytes,
  8 min 16 s; all four lie on plane 0 of the 2960 x 2960 group, and `harness preview` draws the outlines of the
  nuclei mask on the nuclei of the raw. `harness verify` finds one thing on each crop, `crop.json has no
  licence`: the record block of the issue names none.
- On a synthetic tar (TIFFs in strips, tiles, LZW, zlib, big-endian 16 bit, separate planes, RGB; PNGs grey,
  RGB, RGBA; files out of name order; AppleDouble files; GNU and pax long names; a server that ignores Range)
  every region read equals the same region of the arrays the files were written from, and each error above was
  raised.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
