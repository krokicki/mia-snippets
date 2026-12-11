# png-jpeg-tar-glob-krokicki-171

Reads the PNG and JPEG members of a plain, uncompressed tar archive (`.tar`) as one array: the files a glob over
their names matches, one per z plane. It is `image-targz-glob` for a tar that is not gzipped, which can be read
by range: nothing is inflated, the walk can start at any member's header, large files it does not want are not
fetched, and a plane is one member. A member with samples (RGB) is returned as a `c` axis, `zcyx`; the format
is taken from each member's first bytes, not its name.

- **URL.** Exactly one per array: the tar's plain URL. The members are named by a param, not by
  `<url>::<glob>`, because `io` reads `::` as a zip member.
- **Reaching the members.** A tar has no index. Its files lie one after another, each behind a 512-byte header
  that states its name and size (pax and GNU long-name headers included). `open_array` opens the tar with
  `io.open` and walks the headers, going from one to the next by the size field, to the `count`-th match or
  the tar's end. `io` reads in 1 MiB blocks and asks for at most 8 MiB in one request, and the next header's
  place is known only from the one before, so the walk is one request after another. What it asks for depends
  on the file it has just passed:
  - **a file of 4 MiB or more is hopped over**: its body is not fetched, and the header behind it costs one
    request of 1 MiB;
  - **behind a smaller file the walk reads on**, 8 MiB in one request, and the headers in those bytes cost
    nothing more. A folder of small files is thus read through, bodies included: its own bytes, in an eighth
    to a half of the requests that a request per header would take. The requests are what a rate-limited host
    makes one wait for: Zenodo, which served this snippet's test 3 to 9 requests a minute, answering the
    others 429, would have taken 20 minutes to an hour for 188 headers asked for one by one. The bodies are
    in `io`'s block cache afterwards, so reading those planes fetches nothing again.

  The tar is never fetched whole, unless the server has no Range or Content-Length (`NeedsFetch`), where
  `io.fetch` stages it.
- **`members`** (needed): a glob over the full names of the tar's files (`fnmatch` syntax, case-sensitive: `*`,
  `?`, `[...]`; `*` also crosses `/`), e.g. `dataset_split_fieldlevel/val/positive_images/*.png`. A leading `./`
  of a name is dropped before it is matched. A name without glob characters is one file, and the walk stops at
  it. Only regular files match, and never a `._<name>` file (the AppleDouble file macOS tar writes beside
  `<name>`).
- **Choosing `members`, `count` and `start`: the listing.** Bind the tar's URL with no `members`. `open_array`
  then fails, and its error lists the folders of the tar's first 256 files (or its first `count` files) from
  `start`, in the tar's order: each folder with its number of files, their extensions and the byte of its first
  file's header, e.g. `'dataset_split_fieldlevel/val/positive_images/' (188 files: 188 .png; first header at
  byte 2560)`. When the walk stopped before the tar's end the error says at which byte, and that the last
  folder may hold more; `start: <that byte>` lists on from there. A glob that matches nothing, or fewer files
  than `count`, fails with the same list, over the whole walk. `harness smoke` shows the error; nothing else is
  needed to choose the params.
- **`count`** (optional): how many files the glob is to match. The walk stops at the `count`-th match in the
  tar's order; fewer matches raise. Without it every header to the tar's end is read, which for a tar of small
  files is the tar's bytes. A match further in than the `count`-th is not seen, so `count` is the full number
  of a folder (tar stores a folder's files together), as the listing states it; give the reason in the binding.
- **`start`** (optional): the byte of the header the walk starts at, instead of the tar's first byte: a
  folder's `first header at byte N` from the listing, or the byte a listing stopped at. Files before it are not
  seen and cost nothing, so a folder deep in a large tar is reached directly. It must be the first header
  record of a member (a multiple of 512 whose 512 bytes pass the tar header checksum); any other byte raises.
- **Plane order and pairing.** The matched files are sorted by full name, whatever order the tar stores them
  in. **`key`** (optional) is a regular expression searched in each matched name: the planes are then sorted by
  its groups (the whole match when it has none). Use it when two arrays name the same image differently, e.g.
  `images/([^/]+)\.png$` for the raw and `masks/([^/]+)_mask\.png$` for the label: both get the key `<stem>`,
  so z index k of the label belongs to z index k of the raw when both hold the same set of images. A name `key`
  does not match, or two files with one key (or one name), raise. The snippet cannot compare the sets of two
  arrays, only their number (the harness checks the shapes), so the binding's `reasons` say why the names pair.
- **Files.** PNG (8 or 16 bit; grey, grey with alpha, RGB or RGBA) or JPEG. After the walk `open_array` reads
  the first bytes of every matched file: the PNG `IHDR` chunk, or the JPEG frame header behind its EXIF
  segments. They lie in the block the walk already fetched for the file's tar header (a JPEG with more than
  1 MiB of metadata aside), and state height, width, samples and bit depth. Files that are not all of one size
  and type fail at open, with each size, its number of files and one file name, so the glob can be narrowed to
  one size. No pixel is decoded at open.
- **Axes.** A file without samples is `zyx`. A file with samples is `zcyx`, `c` in the file's sample order
  (R, G, B). With one file the `z` axis is dropped (`yx`, `cyx`).
- **Values** are the decoder's (`imagecodecs`), unchanged: a label PNG returns its stored ids. JPEG is lossy, so
  a JPEG is fit for raw images, not for ids.
- **Access.** `plane`: one file is one z plane, and PNG and JPEG are decoded whole, so any region of a plane
  costs its whole member: one range read of the member's bytes (its first and last blocks are usually there
  from the walk, and all of a small file's). The last decoded member is kept, so the three `c` planes of one
  image are decoded once. What is decoded is checked against what the header said at open.
- **dtype.** The file's (`uint8`, or `uint16` for a 16-bit PNG). **Voxel size:** `None`; PNG and JPEG
  resolution fields describe print size.

## Known limits

- Bytes, requests and time: every job walks the headers again (the block cache is per job), from `start` to
  the last file wanted. Past files under 4 MiB that costs every byte of that span, whether or not a plane of
  it is read afterwards (a job that makes 4 crops of a 253 MB folder fetches 253 MB), in requests of 8 MiB one
  after another; past larger files, 1 MiB and one request each. A span of more than the job's cap (5 GB)
  raises `BudgetExceeded`, so a large tar is bound folder by folder, with `start` and `count`, not whole; put
  `start` at the folder, since everything between `start` and the folder is walked too.
- The 4 MiB and 8 MiB are fixed. Files of 1 to 4 MiB cost up to four times the bytes that a request per
  header would (the file, not the 1 MiB block of its header), for fewer requests; no param trades one for the
  other.
- A wrong glob on a large tar walks to the tar's end, or to the job's cap, before it fails. To see what a
  large tar holds, leave `members` out: that walk is bounded (256 files, or `count`).
- `start` and `count` are taken from a listing of the tar as it is. If the file at the URL is replaced, a
  `start` that is no longer a header raises; one that happens to be a header of the new tar does not.
- No class or label is made from a folder name. Images whose only annotation is the folder they lie in (a
  class per image) are read as raw images, one array per folder; there is no pixel label in such a dataset, and
  this snippet does not paint one.
- A palette PNG or a 1/2/4-bit grey PNG raises at open: the decoder would turn palette indices into colours
  and rescale low bit depths to 0..255, so stored ids would be lost. A PNG whose transparency chunk makes the
  decoder add an alpha sample, or a JPEG whose samples the decoder converts (CMYK), raises at `read`, where the
  decoded shape differs from the header's.
- Samples are exposed as stored: an RGBA member has 4 `c` planes. There is no param to pick or drop a sample.
- A crop holds one `c` plane (the harness samples a plane per crop), so a colour image yields single-sample
  crops.
- Each member is read whole into memory, so this is for tiles and photographs, not for slide-sized images.
  Files of differing size cannot be one array: bind one array per size.
- Only a plain tar: a `.tar.gz` (`image-targz-glob`), `.tar.bz2` or `.tar.xz` fails at open, as the first 512
  bytes are no tar header. Sparse members and links are not read. One tar per array.
- The listing counts regular files by the folder part of their names; it shows 40 folders at most and says
  how many there are.

## Example

`examples/zenodo-19711048-tcruzi-smartphone-quadrant-classification.yaml`: Tcruz-fpn, blood-smear quadrants
photographed with a smartphone on a microscope (PNG, RGB `uint8`, 1632 x 1224), sorted into
`dataset_split_fieldlevel/{train,val,test}/{positive,negative}_images/` in one plain tar of 16.4 GB on Zenodo.
The binding reads the first image folder of the tar, `val/positive_images` (188 files of 0.8 to 2.1 MB), as
`zcyx` (188, 3, 1632, 1224); there is no label, the class of an image being its folder. What was checked on
the data:

- The listing (the binding without `members`, `count: 200`) gave `'dataset_split_fieldlevel/' (1 files: 1
  .txt; first header at byte 512)`, `'dataset_split_fieldlevel/val/positive_images/' (188 files: 188 .png;
  first header at byte 2560)` and `'dataset_split_fieldlevel/val/negative_images/'` from byte 257157120. With
  `start: 257157120, count: 130` it gave `val/negative_images` as 124 `.png` and
  `'dataset_split_fieldlevel/train/positive_images/'` from byte 416456704.
- Smoke of the binding fetched 252,706,816 bytes, the tar from its first byte to the folder's last file, in
  53 s on one run and 4 min 17 s on another, which waited for Zenodo's rate limit (429 answers).
- Plane 55, `field0542_quad3.png`, decodes to `uint8` 0..255 with mean 157.51 over its three samples; the
  record's sample of that file says 157.5. A region read (`c` 1, a 256 x 256 box) equals the same box of the
  whole plane.
- `members: dataset_split_fieldlevel/val/negative_images/*.png, start: 257157120, count: 124` opens as `zcyx`
  (124, 3, 1632, 1224) and reads, for 172 MB: the bytes before `start` are not asked for. It is not in the
  example binding, which keeps to the folder the issue's draft binds.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
