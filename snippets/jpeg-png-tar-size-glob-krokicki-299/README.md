# jpeg-png-tar-size-glob-krokicki-299

Reads the JPEG and PNG members of a plain, uncompressed tar archive (`.tar`) whose images are not all of one
height and width. The members are chosen by a glob over their names and, of those, by `size`: one array holds
the files of one size, one per z plane, with nothing padded or cropped, and a tar binds as one array per size.
A member with samples (RGB) is returned as a `c` axis, `zcyx`; the format is taken from each member's first
bytes, not its name.

It is `png-jpeg-tar-glob-krokicki-171` (the same header walk by range reads, the same image-header check at
open, `members`/`count`/`start`) with three differences: `size` and `planes` select by size where -171 refuses a
folder of several sizes; the walk of a tar is made once a job and shared by the arrays that bind it; and the
walk reads small files in up to four requests at once instead of one. -171's `key` (plane order by a part of
the name, for a label that pairs with a raw) is not here: planes are in name order.

- **URL.** Exactly one per array: the tar's plain URL. The members are named by a param, not by
  `<url>::<glob>`, because `io` reads `::` as a zip member.
- **Reaching the members.** A tar has no index. Its files lie one after another, each behind a 512-byte header
  that states its name and size (pax and GNU long-name headers included). `open_array` opens the tar with
  `io.open` and walks the headers, going from one to the next by the size field, to the `count`-th match or
  the tar's end. `io` reads in 1 MiB blocks, so what the walk asks for depends on the file it has just passed:
  - **a file of 4 MiB or more is hopped over**: its body is not fetched, and the header behind it costs one
    request of 1 MiB;
  - **behind a smaller file the walk reads on**, in reads that double from 1 MiB up to 32 MiB, which `io`
    sends as four requests of 8 MiB at once. A folder of small files is thus read through, bodies included:
    a header every 0.5 MB lies in every 1 MiB block, so no read of such a folder's headers can cost less than
    its bytes. The bodies are in `io`'s block cache afterwards, so reading those planes fetches nothing again.

  The tar is never fetched whole, unless the server has no Range or Content-Length (`NeedsFetch`), where
  `io.fetch` stages it.
- **Every file's size is known at open.** As the walk passes a matched file it reads the image header in the
  file's first bytes: the JPEG frame header behind its application segments, or the PNG `IHDR` chunk. They
  state height, width, samples and bit depth. No pixel is decoded at open, and no file is first met at `read`:
  a file of another size cannot hide behind a first file that fits.
- **One walk per tar.** The walk and the sizes it found are kept for the job, by url, `members`, `count` and
  `start`. Arrays that bind one tar size by size, with those three params alike, walk it once; the second
  array's open costs no request and no time.
- **`members`** (needed): a glob over the full names of the tar's files (`fnmatch` syntax, case-sensitive: `*`,
  `?`, `[...]`; `*` also crosses `/`), e.g. `Powder/*.jpg`. A leading `./` of a name is dropped before it is
  matched. Only regular files match, and never a `._<name>` file (the AppleDouble file macOS tar writes beside
  `<name>`). It is to match images only: a matched file that is neither JPEG nor PNG raises, naming it. A name
  without glob characters is one file: the walk stops at it and the array has no z axis.
- **Choosing `members`, `count` and `start`: the folder listing.** Bind the tar's URL with no `members`.
  `open_array` then fails, and its error lists the folders of the tar's first 256 files (or its first `count`
  files) from `start`, in the tar's order: each folder with its number of files, their extensions and the byte
  of its first file's header, e.g. `'Films_Coated_Surface/' (256 files: 256 .jpg; first header at byte 0)`.
  When the walk stopped before the tar's end the error says at which byte, and that the last folder may hold
  more; `start: <that byte>` lists on from there. A glob that matches nothing, or fewer files than `count`,
  fails with the same list, over the whole walk. `harness smoke` shows the error; nothing else is needed.
- **Choosing `size` and `planes`: the size list.** Bind `members` (and `count`) without `size`. If the matched
  files are of one size the array opens. If not, `open_array` fails and lists every size, the most frequent
  first, each written as the params that bind it, with what its files are and one of their names:

  ```
  the 308 files params.members 'Films_Coated_Surface/*.jpg' matches in <url> are not of one size, and one array
  holds files of one size, unpadded; give params.size (and params.planes), one array per size: size: [768, 1024],
  planes: 307 (uint8 3 x 768 x 1024 (c, y, x), e.g. 'Films_Coated_Surface/L3_020e641cb96e8bcd1785ca3628fb2a0f.jpg');
  size: [767, 1023], planes: 1 (uint8 3 x 767 x 1023 (c, y, x), e.g. 'Films_Coated_Surface/L3_c3af66b5f88725599c3aa52fad7b6090.jpg')
  ```

  Write one array per listed size, each with the same url, `members`, `count` and `start`.
- **`size`** (optional): `[height, width]` in pixels. Of the matched files the array holds those whose image
  header states this size; the others belong to other arrays, or to none. A size that no matched file has
  raises with the size list. Where files of one height and width differ in samples (grey and RGB), the list
  shows `size` as `[samples, height, width]` (1 for grey, 3 for RGB), which selects one of them; files that
  differ in bit depth alone cannot be told apart and raise.
- **`planes`** (optional): how many z planes the array is to have, i.e. the number of matched files of `size`
  (of all matched files when `size` is left out), as the size list states it. Another number raises with the
  size list, so a tar that changed does not shift z unnoticed.
- **`count`** (optional): how many files the glob is to match, of every size together. The walk stops at the
  `count`-th match in the tar's order; fewer matches raise. Without it every header to the tar's end is read.
  A match further in than the `count`-th is not seen. So `count` is the full number of a folder, as the folder
  listing states it, or, where a folder is too large for a job's byte cap, a smaller number: the array then
  holds only the folder's first `count` files in the tar's order, which the binding's `reasons` must say.
- **`start`** (optional): the byte of the header the walk starts at, instead of the tar's first byte: a
  folder's `first header at byte N` from the listing, or the byte a listing stopped at. Files before it are not
  seen and cost nothing. It must be the first header record of a member (a multiple of 512 whose 512 bytes pass
  the tar header checksum); any other byte raises.
- **Plane order.** The chosen files sorted by full name, whatever order the tar stores them in. A name the tar
  holds twice raises.
- **Files.** JPEG, or PNG (8 or 16 bit; grey, grey with alpha, RGB or RGBA).
- **Axes.** `zcyx` for files with samples, `c` in the file's sample order (R, G, B); `zyx` for grey files. A
  glob always gives a z axis, also when one file is of the size (`(1, 3, 767, 1023)`); only a `members` that is
  a plain name gives `cyx` or `yx`. z is the order of the files, a stack of independent images, not a depth.
- **Values** are the decoder's (`imagecodecs`), unchanged. JPEG is lossy, so a JPEG is fit for raw images, not
  for ids.
- **Access.** `plane`: one file is one z plane, and JPEG and PNG are decoded whole, so any region of a plane
  costs its whole member: one range read of the member's bytes (from `io`'s cache where the walk read through
  it). The last decoded member is kept, so the three `c` planes of one image are decoded once. What is decoded
  is checked against what the header said at open.
- **dtype.** The file's (`uint8`, or `uint16` for a 16-bit PNG). **Voxel size:** `None`; JPEG and PNG
  resolution fields describe print size.

## Known limits

- Bytes: every job walks the headers again (the block cache is per job), from `start` to the last file wanted.
  Past files under 4 MiB that costs every byte of that span, whether or not a plane of it is read afterwards.
  A binding whose spans add up to more than the job's cap (5 GB) raises `BudgetExceeded`, so a dataset of
  large tars of small files is bound in part: some tars, or the first `count` files of a tar, or a span from
  `start`. No param makes the walk of small files cheaper; the format has no index to read instead.
- The last read of a walk may take up to 32 MiB past the `count`-th file (at most as much again as the walk
  had read). The 4 MiB and 32 MiB are fixed.
- Four requests at once: on a host that limits requests the walk is as many requests as one at a time would
  be, and `io` waits where the host says so.
- The walk is shared only between arrays with the same url, `members`, `count` and `start`, in one job, and
  the 16 walks made last are kept. Arrays that differ in one of them each walk the tar; the bytes they share
  come from `io`'s cache, the time to read them through does not.
- Nothing is padded: files one pixel smaller than the rest (767 x 1023 beside 768 x 1024) are an array of
  their own, which may have one plane. There is no canvas param.
- No `key`: planes are in name order, and two arrays pair plane for plane only if their names sort alike.
- A wrong glob on a large tar walks to the tar's end, or to the job's cap, before it fails. To see what a
  large tar holds, leave `members` out: that walk is bounded (256 files, or `count`).
- `start`, `count` and `planes` are taken from the tar as it is. If the file at the URL is replaced, a `start`
  that is no longer a header raises, and so does another number of files; a tar with the same numbers and
  other files does not.
- No class or label is made from a folder name. Images whose only annotation is the folder they lie in (a
  class per image) are read as raw images; this snippet paints no label.
- A palette PNG or a 1/2/4-bit grey PNG raises at open: the decoder would turn palette indices into colours
  and rescale low bit depths, so stored ids would be lost. A PNG whose transparency chunk makes the decoder
  add an alpha sample, or a JPEG whose samples the decoder converts (CMYK), raises at `read`, where the
  decoded shape differs from the header's. A JPEG whose frame header leaves the height to a later marker
  (DNL) raises at open.
- Samples are exposed as stored: an RGBA member has 4 `c` planes. There is no param to pick or drop a sample.
- A crop holds one `c` plane (the harness samples a plane per crop), so a colour image yields single-sample
  crops.
- Each member is read whole into memory, so this is for tiles and photographs, not for slide-sized images.
- Only a plain tar: a `.tar.gz` (`image-targz-glob`), `.tar.bz2` or `.tar.xz` fails at open, as the first 512
  bytes are no tar header. Sparse members and links are not read. One tar per array.
- The folder listing counts regular files by the folder part of their names; it shows 40 folders at most and
  says how many there are. The size list shows 40 sizes at most.

## Example

`examples/b2share-qtq9v-ys023-nffa-sem-nanoscience.yaml`: the NFFA-EUROPE SEM dataset on B2SHARE, 18,577
scanning electron micrographs in ten classes, one plain tar per class (12.1 GB), each holding
`<Class>/<prefix>_<md5>.jpg` behind pax headers: 3-sample `uint8` JPEGs of 0.01 to 9.2 MB, most of them
768 x 1024. There is no label (the class of an image is its folder) and no voxel size.

What the snippet found, walking each tar whole (`members: <Class>/*.jpg`, `count:` the files, no `size`; the
numbers are the size list's `planes`):

| tar | bytes | files | 768 x 1024 | 767 x 1023 | 766 x 1022 | 1536 x 2048 | 2304 x 3072 | bytes the walk fetched |
|---|---|---|---|---|---|---|---|---|
| Biological | 700,318,720 | 953 | 947 | | | 6 | | 698,221,568 |
| Fibres | 83,684,864 | 153 | 153 | | | | | 83,684,864 |
| Films_Coated_Surface | 198,036,480 | 308 | 307 | 1 | | | | 198,036,480 |
| MEMS_devices_and_electrodes | 3,062,972,928 | 4158 | 4070 | 17 | | 2 | 69 | 3,011,592,704 |
| Nanowires | 2,122,462,720 | 3656 | 3643 | 8 | | 5 | | 2,122,462,720 |
| Particles | 2,268,709,376 | 3412 | 3342 | 13 | | | 57 | 2,205,794,816 |
| Patterned_surface | 2,014,669,824 | 3310 | 3274 | 6 | 4 | 22 | 4 | 2,010,475,520 |
| Porous_Sponge | 118,782,976 | 171 | 171 | | | | | 118,782,976 |
| Powder | 855,590,400 | 895 | 842 | 6 | 1 | | 46 | 836,716,032 |
| Tips | 677,133,824 | 1561 | 1561 | | | | | 677,133,824 |
| all | 12,102,362,112 | 18577 | 18310 | 51 | 5 | 35 | 176 | 11,962,901,504 |

Every file is 3-sample `uint8`. The walks took 4 to 49 s a tar (20 to 61 MB/s; four requests at once), 3.5
minutes for all ten. The bytes saved are the larger of the 2304 x 3072 files, hopped over.

All ten tars cost 11.96 GB a job, over the 5 GB cap, so the example binds what fits, in 24 arrays:

- the six smaller tars whole (Biological, Fibres, Films_Coated_Surface, Porous_Sponge, Powder, Tips), one array
  per size in the table: 11 arrays, 2,612,575,744 bytes;
- the first 400 files (`count: 400`) of each of the four tars over 2 GB, one array per size among those 400:
  MEMS_devices_and_electrodes 392 / 6 at 2304 x 3072 / 1 at 1536 x 2048 / 1 at 767 x 1023; Nanowires 399 / 1 at
  767 x 1023; Particles 389 / 10 at 2304 x 3072 / 1 at 767 x 1023; Patterned_surface 394 / 3 at 1536 x 2048 /
  1 at 2304 x 3072 / 2 at 766 x 1022: 13 arrays, 1,107,296,256 bytes.

A job with a larger cap binds the four large tars whole from the table (`count` 4158, 3656, 3412 and 3310).

What was checked on the data:

- `harness smoke` of the binding: ok, 24 arrays with the shapes above, no warning, 3,719,872,000 bytes in 74 s.
  The two arrays of Films_Coated_Surface alone fetch 198,036,480 bytes, the tar once.
- `harness crop --n 4` made 4 crops for the same bytes, on two seeds: three of a Biological 768 x 1024 plane
  and one of a Powder 2304 x 3072 plane; two each of a Tips and a Porous_Sponge plane. `harness verify` passes
  all 4 of a run whose record names a licence; the record block of the issue names none, and with it verify's
  one finding on each crop is `crop.json has no licence`.
- Films_Coated_Surface.tar, fetched whole outside the harness and its 308 files decoded straight from it,
  against the two arrays: all 307 planes of the 768 x 1024 array are equal to their files, in name order
  (plane 0 is `L3_0153c90f8dc3d9910b85897491f27fdb.jpg`); read after it, the one plane of the 767 x 1023 array
  equals `L3_c3af66b5f88725599c3aa52fad7b6090.jpg` (`uint8` (3, 767, 1023), mean 69.96, mean |R - B| 0.71: a
  grey frame stored as colour), and a region read of it (`c` 1, rows 500 to 767, columns 700 to 1023) equals
  the same box of the file.
- The folder listing (the binding without params) on Films_Coated_Surface.tar: `'Films_Coated_Surface/' (256
  files: 256 .jpg; first header at byte 0); the walk stopped after 256 files, at byte 164811264 of 198036480`.
  `members: Films_Coated_Surface/*.jpg, start: 164811264, count: 52` then opens as (52, 3, 768, 1024) for
  33,410,048 bytes: the bytes before `start` are not asked for. With `size: [767, 1023]` added it raises, the
  odd file lying before that byte: `none of the 52 files ... is of params.size [767, 1023]; they are: size:
  [768, 1024], planes: 52 (...)`.
- The sizes of the smaller tars are those the issue's debugging round reported (Films 307 + 1, Biological
  947 + 6, Powder 842 + 46 + 6 + 1, Fibres, Porous_Sponge and Tips uniform); those of the four large tars are
  new.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
