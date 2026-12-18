# jpeg-rar5-glob-i936

Reads grey or colour JPEG images that are members of one **RAR 5 archive** at a plain URL, chosen by a glob over
the member names, as one array: one image per z plane, in the order of the names. The images may **differ in
height and width**; `size` says which of them the array holds. `channel` takes one of a colour JPEG's three
samples, for a single stain saved as a colour picture.

It exists because the catalog's JPEG reader for RAR 5 archives (`jpeg-rar5-csv-box-rows-krokicki-213`) reads
images of one size and fails at the first image of another, and the RAR 5 readers that take images of several
sizes decode PNG (`png-rar5-glob-i525`, which this snippet follows: its `members` and `size`, and its RAR 5 reader,
copied since snippets share no code). No dependency on the allowlist reads RAR and a snippet may not run `unrar`,
so the RAR 5 format, headers and decompression, is read in `snippet.py`.

- **URL.** One url: the archive's plain URL. A `<url>::<member>` url is refused: that form is a zip member's
  address, which the harness expands through a zip directory.
- **`members`** (needed by every array): a glob over the full member names (`fnmatch` syntax, case-sensitive,
  `*` also crosses `/`), e.g. `ema2_4classseperation_5CV/train/*/*.jpg`, or one member's full name. A glob
  leaves out macOS sidecars (`__MACOSX/...`, `._name`). Every member it matches must be a JPEG; another file
  raises with its first bytes.
- **`size`** says which of the matched members the array holds. The snippet reads the JPEG frame header (SOF:
  height, width, sample precision, components) of every matched member at open, so it knows the sizes before
  any read.
  - `size: [height, width]`: the members of that size. **Each plane is exactly its file**; nothing is added. One
    array per size reads the whole set, and a size that one member has is an array of that one image.
  - `size: canvas`: all matched members. Every plane has the largest height and the largest width among them
    (not always those of one image); a file sits unchanged at the **top left** of its plane (file pixel (y, x)
    is plane pixel (y, x)) and the rest of the plane is 0. **This adds pixels the files do not hold**; see
    *What the fill means*.
  - Left out: all matched members where they have one size, and an error where they differ.
  - Nothing is cropped or resampled either way.
- **`channel`** (colour JPEGs only): `0`, `1` or `2`, the one sample of each pixel the array holds, red, green
  or blue as decoded. The array then has no c axis (`zyx`). Left out, a colour JPEG is `zcyx` with all three.
- **Planes.** The chosen members in the order of their full names, runs of digits compared as numbers
  (`n2.jpg` before `n10.jpg`), so folders come in name order. The archive's own order is not used. z is that
  order, not a depth, and it is there for one image too.
- **Files.** 8-bit JPEGs of one component (grey, `zyx`) or of three (`zcyx`, c = R, G, B), decoded by
  libjpeg-turbo (`imagecodecs.jpeg_decode`), which converts a YCbCr file to RGB as every viewer does. All
  members of an array are of one kind; members of both kinds raise at open with each kind, its file count and
  first files. Four components (CMYK, YCCK) and samples of 12 or 16 bits raise at open and say what the files
  are. A member whose decoded shape is not what its frame header states raises at `read`, and so does a JPEG
  that is cut short (no end marker behind its frame header), which libjpeg would decode with filled rows.
- **Values** are the decoded samples, unchanged: `uint8`. An Exif orientation is not applied: the planes are
  the stored pixels.
- **Voxel size:** `None`. A JPEG's only calibration is the JFIF or Exif density, a print size (the example's
  files state the default, 96 dpi); the snippet does not read it.
- **Access.** `plane`: a JPEG is one entropy-coded stream and is decoded whole whatever the region. The plane
  decoded last is kept, so further crops of one plane cost nothing more.
- **Bytes.** The archive is read by range through `io.open`. At open: its headers (from the copies RAR keeps in
  the quick open record at the archive's end, one read; without that record the archive is walked header to
  header) and, of each matched member, its first 1024 bytes where it is stored (more where the frame header
  lies behind a long Exif or ICC segment) or its packed bytes where RAR compressed it. At `read`: the bytes of
  the members of the planes asked for. A host without Range raises `NeedsFetch` and the archive is staged
  whole with `io.fetch`.
- **Requests at open.** A read is a request to the host, and a set of small images is hundreds of members one
  behind the other. The members are therefore taken in archive order, and those whose parts lie no more than
  1 MiB apart share one read of at most about 8 MiB, the bytes between them included. `io` reads in 1 MiB
  blocks, so for members under 1 MiB this fetches the blocks that reading them one by one would fetch, in far
  fewer requests (the example: 21 for 132 blocks); for members of 1 to 2 MiB it fetches up to twice the bytes.
  Members further apart are read one by one.

## Choosing params

Nothing has to be measured and no other tool has to look into the archive (`harness list` and `harness describe`
do not read RAR); each error lists the choices:

- `members`: leave it out, or give a glob that matches nothing, and the error lists the archive's folders as
  ready globs with file counts: `'ema2_2classseperation_5CV/train/negative/*.jpg' (149), ...,
  'ema2_4classseperation_5CV/train/grayzone/*.jpg' (50), 'ema2_4classseperation_5CV/train/negative/*.jpg' (149),
  ...`. A glob may join folders: `ema2_4classseperation_5CV/train/*/*.jpg`.
- `size`: give `members` alone. Where the images differ the error lists the sizes as the values to give (the
  30 with the most files, and how many more there are), each with its file count and first files, and names the
  canvas: `[980, 1177] (12 files: 'ema2_4classseperation_5CV/train/grayzone/x7.jpg', ...); [984, 1177] (12
  files: ...); ... and 60 more. Set params.size to one of them ..., or to 'canvas' for all 368 members on planes
  of [988, 1182]`. A size no member has gives the same list. Few sizes: one raw per size and nothing is padded.
  Many sizes close to each other (the example): `canvas`, on globs whose members are close in size, so that the
  fill stays small; a folder or a name prefix is the only way a glob can split a set.
- `channel`: leave it out unless the images are one stain in one colour. The harness draws each crop from one
  channel of one plane, so where two of the three hold nothing (the example: a green stain, red and blue near
  0), two crops in three of a `zcyx` array are JPEG residue stretched to noise. The record's stains and
  `harness describe --binding` on the binding without `channel` (min, percentiles and max of each channel on
  the middle plane) show which channel holds the picture. A value that does not fit raises and names the
  samples: `params.channel 3 does not fit the chosen members, 8-bit colour JPEGs: their pixels have three
  samples as decoded, 0 (red), 1 (green) and 2 (blue)`; for grey JPEGs it says to leave the param out.
- The array's shape, which `harness smoke` prints, shows the planes and the canvas.

## What the fill means (`size: canvas` only)

- The 0 beyond an image is not data, and an image may hold real 0 pixels too (the example's green samples go
  down to 0), so the fill cannot be told from data by its value. A plane's image extent is
  its file's height and width; the plane does not carry it.
- The harness draws crops anywhere on the canvas. A crop at the right or bottom edge of a plane can show the
  image's edge with 0 beyond it, and its intensity stretch includes the fill. A crop wholly in the fill is
  constant and the harness's content filter drops it.
- One large image sets the canvas for all members of the glob. Images of very different sizes belong in
  different arrays.
- The planes are independent images; position on the canvas says nothing about where two images lay.

## The RAR 5 reader

The reader of `png-rar5-glob-i525`, unchanged but for the shared reads at open:

- **Container.** The signature, then headers with a CRC-32 each (checked): main, file, service, end. Files are
  taken from the file headers (name, packed and unpacked size, CRC-32, method, flags); directories and service
  records are passed over. Where the main header locates a quick open record, the headers are read from its
  copies, each checked by the record's own CRC-32; a record that is not whole is ignored and the archive walked.
- **Stored members** (method 0) are read where they lie: their first bytes at open, the whole member at `read`.
- **Compressed members** (methods 1 to 5, compression version 0, any dictionary size) are unpacked by an
  implementation of RAR 5's algorithm: blocks with a checksummed header, Huffman code lengths coded by a
  20-symbol code, the four Huffman tables (306 literal/length, 64 distance, 16 low-distance, 44 repeat-length
  symbols), matches with the four last distances, and the filters delta, x86 E8, x86 E8/E9 and ARM. Decoding is
  resumable block by block: open unpacks a member as far as its frame header, `read` to its end.
- **CRC-32.** Every member read to its end, stored or compressed, is compared with the CRC-32 of its header and
  raises when it differs.
- **Refused**, with the reason: at open a RAR 4 archive (`Rar!\x1a\x07\x00`), a file that is no RAR archive, a
  volume of a multi-volume archive, encrypted headers, a header that fails its CRC-32; and for a matched
  member: solid packing, encryption, compression version 1 (RAR 7 dictionaries), a link, a missing CRC-32 or
  unpacked size. Members the glob does not match may be any of these.

## Known limits

- With `canvas`, the fill, above. With one array per size, as many raws as there are sizes.
- Open reads the start of every matched member, for each array. For a set of small images that is most of the
  archive's bytes under the glob (the example: 130.7 MB of the 137.2 MB its 368 members take, 132 blocks),
  since `io`'s 1 MiB blocks hold two or three such members each; it is slow on a host that limits requests
  (Zenodo answered most requests with 429 during the tests; `io` waits and asks again). The blocks are cached,
  so the reads of a job cost nothing more.
- Each image is decoded whole and each plane is in memory whole, with the member's bytes (twice the unpacked
  size while a compressed member's filters are undone); reading a z range stacks that many planes.
- The unpacker is pure Python: about 5 MB of output a second on data that does not compress, as a JPEG's does
  not.
- No pairing params: an array of masks read with this snippet pairs with an array of images only by the order
  of the names, and with `size` only where each mask has its image's size. A JPEG is lossy, so a mask stored as
  one is not exact ids. No labels are made, and a class given by the folder name (the example) has no
  representation in an array: z ranges by folder are in the binding's reasons.
- No CMYK or YCCK, no 12- or 16-bit samples, no PNG or TIFF members (`png-rar5-glob-i525`,
  `tiff-rar5-glob-krokicki-133`); one archive per array; an Exif orientation is ignored.
- Tested on real data: one archive, not solid, with a quick open record, of baseline 8-bit colour JFIF files:
  984 stored members and 20 compressed with method 3 (all 20 unpack to their CRC-32), read as `zcyx` and with
  `channel: 1`. Grey JPEGs, `size: [height, width]`, each `channel`, a frame header behind 200 kB of APP1
  segments, members of both kinds, the refusals (CMYK, 12 bits, a file that is no JPEG, a JPEG cut before and
  after its frame header, a member that fails its CRC-32, a channel that does not fit) and the shared reads
  (members one behind the other, 300 kB apart and over 1 MiB apart) were exercised on synthetic archives of
  stored members. Progressive JPEGs were not met (libjpeg decodes them; the environment has no encoder for one);
  the x86 and ARM filters and methods 1, 2, 4 and 5 (which share method 3's format) were not met either; a
  defect there would show as a CRC-32 error, not as wrong pixels.

## Example

`examples/zenodo-17153082-iga-ema-monkey-liver-if.yaml`: IgA endomysial antibody immunofluorescence images on
monkey liver substrate (Zenodo 17153082), graded for coeliac disease serology. One archive `data.rar` of
381,426,001 bytes, RAR 5, not solid: 1004 JPEGs in three folders that hold the same images grouped for a 2-, a
3- and a 4-class task (every member of the first two has the CRC-32 of a member of the third). The binding takes
the 4-class folder, `ema2_4classseperation_5CV/train/{grayzone,negative,positive-strong,positive-weak}/`: 368
members (367 distinct files; `negative/n26.jpg` and `n27.jpg` are one), 165 kB to 694 kB each, all baseline
8-bit colour JFIF, 360 stored and 8 compressed with method 3 (`grayzone/x31`, `x49`, `negative/n120`, `n133`,
`n146`, `positive-strong/d8`, `d42`, `positive-weak/b9`).

The 368 images have 90 sizes: heights 975 to 988 and widths 1169 to 1182, and one image of 796 x 1178
(`grayzone/x19.jpg`); no size has more than 12 files. Bound with `size: canvas`: planes of 988 x 1182, 1.23%
fill, up to 13 rows at the bottom and 13 columns at the right of a plane, 192 rows under `x19.jpg`.

The pictures are one green stain: over the 368 images green has a mean of 96.8 and values 0 to 255, red a mean
of 2.0 and blue of 2.1, with 0.6% of the red and blue samples above 20 (every 8th image). Bound with
`channel: 1` as `zyx` (368, 988, 1182), `uint8`. Without `channel` the array is `zcyx` (368, 3, 988, 1182); a
`harness crop --n 8` of that reading drew all 8 crops from blue, which are noise. Whether red and blue are
kept is the reviewer's call; the binding's reasons say so.

| z | folder | files |
|---|---|---|
| 0 to 49 | `grayzone/` | `x1.jpg` ... `x50.jpg` |
| 50 to 198 | `negative/` | `n1.jpg` ... `n150.jpg` (149) |
| 199 to 283 | `positive-strong/` | `c1.jpg` ... `d54.jpg` (85) |
| 284 to 367 | `positive-weak/` | `a1.jpg` ... `b43.jpg` (84) |

Tested on all 368 members, from a downloaded copy of the archive: every plane read through the snippet equals
a reading that parses no RAR for the 360 stored members (the JPEG found by its signature in the archive's
bytes at the place the snippet's listing gives, decoded with `imagecodecs.jpeg8_decode`), with the file at the
top left of its plane and 0 beyond it, and a region read equals that region of the plane (read as `zcyx`;
the `channel: 1` array equals c = 1 of it on the planes compared, `x19`, `x31` and `n85` among them). The 8
compressed members unpack to the CRC-32 of their headers and to whole JPEGs (SOI to EOI) that decode to the size their
frame headers state. The reads the issue asks for were made in its order: `grayzone/x1.jpg` (981 x 1171, z 0),
then `negative/n85.jpg` (983 x 1174, z 134), and the method 3 member `grayzone/x31.jpg` (985 x 1176, z 30).
The environment has no second JPEG decoder and no `unrar`, so the decoder itself and the unpacker
are checked by the archive's CRC-32s and the frame headers, not against another implementation.

`harness smoke` on the binding, by range from zenodo.org: ok, shape `[368, 988, 1182]`. That run fetched
102,760,448 bytes in 14 range requests in 4 min 42 s, with 34 of the archive's 1 MiB blocks already in the
job's cache from a run that was stopped; nearly all of the time was waiting on Zenodo's 429 answers (102 of
them). A whole open is 132 blocks, 138,156,369 bytes; through `io` against a local range server with the same
archive it is 21 requests. Read one member at a time, the same open got 31 blocks from Zenodo in 11 minutes
(179 answers of 429) before it was stopped, which is why neighbouring members share reads. Without `channel`
the binding smokes as `[368, 3, 988, 1182]`, by range from zenodo.org as well.

Through the harness on the local range server: `harness describe --binding` measured the middle plane, z 184,
the plane the issue's draft failed on (min 0, p1 30, p50 54, p99 72, max 199); `harness crop --n 8` made 8
crops, none rejected for content and one for overlap, which show the tissue; `harness verify` found nothing in
them but `crop.json has no licence`, the record block of the issue having no licence field.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
