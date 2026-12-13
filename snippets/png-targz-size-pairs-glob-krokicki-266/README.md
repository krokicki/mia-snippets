# png-targz-size-pairs-glob-krokicki-266

Reads a set of PNG images, members of a gzip-compressed tar archive, as one array: the members a glob over their
names matches, one image per z plane, in name order. It was written for a deposit of two archives, images and
masks under the same file names, whose images differ in height, width, bit depth and colour type and whose masks
are 1-bit PNGs for some images and 8-bit RGB PNGs for the others. The other tar.gz readers need every member to
have the first one's shape, refuse 1-bit PNGs, or return an RGB mask as three channels.

Three things it does that they do not:

- **One array per size.** `size` (and `bits`) choose the images of one height and width (and bit depth), so an
  archive with several is bound as several arrays. Nothing is padded, rescaled or resampled.
- **Masks as 0 and 1.** A 1-bit grey PNG is read as its stored 0 and 1, not as the 0 and 255 a decoder shows. An
  8 or 16 bit mask is 1 where its value is `threshold` or more. Both kinds can be in one array.
- **Pairs by file name.** A label array names the archive of the images (`pair_url`); its planes are then the
  masks of its raw's planes, in the raw's order, whatever order and number of members the two archives have.

## What it reads

- **URL.** Exactly one per array: the archive's plain URL, a gzip stream (`.tar.gz`, `.tgz`). A plain tar, a zip
  or another compression raises and says what the file starts with. The members are named by a param, not by
  `<url>::<glob>`, because `io` reads `::` as a zip member.
- **Images** (`members`). The regular members whose full names the glob matches, all PNGs: grey of 1, 8 or 16
  bit, and RGB, RGB with alpha or grey with alpha of 8 or 16 bit. A match that is not a PNG, or is a palette
  PNG or a grey PNG of 2 or 4 bit (whose stored values a decoder replaces or rescales), raises at open and says
  what the file is.
- **Planes.** Plane k is the k-th chosen image, sorted by full member name as strings, whatever order the
  archive stores them in (`A1_10.png` before `A1_2.png`). `z` is there for one image too; it is a stack of
  independent images, not depth. `access` is `plane`. Voxel size `None`: nothing in a PNG is read as a pixel
  size (pHYs is a print resolution).
- **Samples**, one of three forms:
  - stored (neither `grey` nor `threshold`): a grey image is one sample per pixel, `zyx`; a colour image its
    samples as c, `zcyx` (3 for RGB, 4 for RGB with alpha, 2 for grey with alpha). uint8 or uint16 as stored; a
    1-bit image is uint8 0 and 1. All images of the array must be of one colour type and bit depth.
  - `grey: true`: one sample per pixel, `zyx`, for grey images and for **grey images stored as colour**: an RGB
    or RGBA image is read as its first sample, and reading a plane raises, naming the member, when a pixel's
    colour samples differ or its alpha is not opaque. No colour is converted. All images must have one bit
    depth.
  - `threshold: T`: a mask, `zyx`, uint8, 0 and 1. A 1-bit image is its stored 0 and 1 whatever T is; an image
    of 8 or 16 bit (grey, or colour as with `grey`) is 1 where its value is T or more.

## Pairing a label with its raw

The raw is bound to the images' archive with `members`, `size`, and where needed `bits` and `count`. Its label
is bound to the masks' archive with its own `members` and

```yaml
pair_url: <the raw's url>
pair_members: <the raw's members>
pair_count: <the raw's count, if it has one>
size: <the raw's size>
bits: <the raw's bits, if it has one>
```

The label's planes are then the members of the masks' archive that have the file names (the member name without
its folders, extension included) of the raw's images, in the raw's order. `size` and `bits` are those of the
images, not of the masks. Open raises, with the names, when an image has no member of its file name among the
masks the glob matches, when a mask's height and width differ from its image's, or when two matched members of
one archive have the same file name (in two folders). The scan of the masks' archive stops at the last name
wanted; the scan of the images' archive is the raw's own, made once for the job.

## Reaching the members

A tar.gz has no index and cannot be read by range. `open_array` opens the archive with `io.open` and inflates the
gzip stream from its first byte, once, reading each member's tar header and the first 29 bytes (the PNG header)
of each matched member: that costs every compressed byte up to the last member wanted, and nothing behind it.
The scan asks `io` for 1 MiB, then 2, 4, ... up to 32 MiB at a time. The archive is never fetched whole, unless
the server has no Range or Content-Length (`NeedsFetch`), where `io.fetch` stages it.

The scan keeps no pixels. For each matched member it keeps what its header states and a copy of the inflater's
state at the 1 MiB step of the archive the member starts in (about 40 kB per step). `read` re-enters the gzip
stream there, so a plane costs its own member and at most 1 MiB of compressed bytes before it, served from
`io`'s block cache: no network after the scan. The last decoded member is kept, so the patches of one image
cost one decoding.

Arrays of one job that ask the same of an archive (the same url, glob and count: the raws of an archive's sizes
and the labels paired with them) share one scan.

## Choosing params

Every choice can be made from this snippet's own errors (`harness smoke` shows them) and from
`harness describe --binding`, which reads the bound arrays through the snippet.

- `members`: a glob over the full member names (`fnmatch` syntax, case-sensitive: `*`, `?`, `[...]`; `*` also
  crosses `/`), e.g. `images_collective/*.png`. A name without glob characters is one member, and the scan stops
  at it. Bind without it, or with a glob that matches nothing, and the error lists the archive's folders in
  archive order with the number of files in each (that reads the archive to its end; with `count: N` and no
  `members`, only its first N files).
- `count`: how many members the glob is to match. The scan stops at the `count`-th match in archive order;
  fewer matches raise. Without it the archive is inflated to its end, which is all of its bytes on every job.
  It counts matches before `size` and `bits` leave any out, so the arrays of every size take the same `count`.
  Give it for a large archive and say in the binding what part of the archive it is.
- `size`: bind without it. If the matched images differ in size the error states them, e.g. `of the 100
  images, 48 are [1103, 1536] 8 bit RGB with alpha, 17 are [1103, 1536] 16 bit RGB with alpha, 14 are [768,
  1024] 16 bit grey, 11 are [768, 1024] 16 bit RGB with alpha, 5 are [1536, 2048] 16 bit grey, 5 are [1894,
  2048] 8 bit grey ([height, width])` (the example with `count: 100`). Bind one array for each `[height, width]`.
- `bits`: where the images of one size have two bit depths (the same statement shows it, and open says `not of
  one kind` with the numbers of each), bind one array per depth: `bits: 8`, `bits: 16`.
- `grey`: `true` for a raw whose colour images are grey images stored as RGB or RGBA (a record that says one
  channel; an SEM, EM or X-ray image). If an image is in colour after all, the read raises and names it: bind
  the stored samples instead (`zcyx`), or leave the image out by the glob.
- `threshold`: for a label whose masks are not all 1-bit. The files do not state it. Bind the masks as a raw
  with `grey: true` first: `harness describe --binding` gives that array's `min`, `p1`, `p50`, `p99` and `max`.
  A mask that holds two values (0 and one top value) and a few between them along its outlines takes any
  threshold between the two, e.g. 128 for 8-bit masks of 0 and 236; a mask whose values are spread (a
  probability or a distance map) has no threshold a file gives, and a person decides. Say in the binding what
  values the masks hold. A label whose masks are all 1-bit needs none.
- `pair_url`, `pair_members`, `pair_count`: as above, for every label whose masks are in another archive than
  its raw's images. A label in the same archive under another folder is paired the same way, with `pair_url`
  the same url.
- `planes`: the number of planes, from a first open (smoke's `shapes`), so a changed archive fails at open
  instead of shifting z.

## Known limits

- **Bytes and time.** The scan costs the archive's compressed bytes up to the last member wanted, on every job
  (the block cache is per job). `count` limits it to the start of the archive; there is no way to take members
  from its middle without the bytes before them. A host that limits requests (Zenodo) slows the scan further:
  `io` asks for at most 8 MiB per request and waits as the host says.
- **`count` takes the archive's first members**, whatever they are. Where the archive stores its members in an
  order that means something (by folder, by name), the first `count` are not a sample of the whole.
- **Memory.** A record per matched member and the inflater's state per MiB of archive that a member starts in
  (about 50 MB for 1,120 members of 2 MB each). Each member is read whole into memory and decoded whole, so
  this is for images of some megapixels, not for whole slides.
- `grey` and `threshold` check a colour image when it is read, not at open: an image that is in colour, or not
  opaque, fails the read of its plane in the middle of a job.
- Pairing is by the whole file name. An image `a.png` with a mask `a_mask.png` or `a.tif` is not paired.
- Only gzip-compressed tar; a plain `.tar`, `.tar.bz2` or `.tar.xz` is not read. One archive per array.
- Palette PNGs and grey PNGs of 2 or 4 bit raise at open; a PNG with a transparent colour (tRNS) decodes with
  an alpha sample and raises at read. Interlaced PNGs are whatever the decoder (`imagecodecs`) returns.
- 16-bit masks, grey with alpha, stored colour samples (`zcyx`), a server without Range and the error paths
  were exercised on synthetic archives only.

## Example

`examples/zenodo-7639190-sem-indentation-mark-masks.yaml`: Zenodo 7639190, scanning electron microscopy images
of hardness indentation marks with a ground-truth mask of the mark for each. `images.tar.gz` (2,189,724,373
bytes) holds 1,120 images as `images_collective/<name>.png`, `masks.tar.gz` (7,588,350 bytes) their masks as
`masks_collective/<name>.png`.

Measured on the two downloaded archives (the record describes two sampled images, both taken as 8-bit RGBA):

| images | size | stored as | masks |
|---|---|---|---|
| 598 (new_ind, Fe-1, Fe-2, A1-A9, phase) | 1103x1536 | 8-bit RGBA | 1-bit grey |
| 65 (new_ind) | 1894x2048 | 8-bit grey | 1-bit grey |
| 129 (fib) | 1103x1536 | 16-bit RGBA | 8-bit RGB |
| 229 (leo1, leo2) | 768x1024 | 16-bit grey (131) and RGBA (98) | 8-bit RGB |
| 99 (clara) | 1536x2048 | 16-bit grey | 8-bit RGB |

- Every RGBA image has R = G = B in every pixel and an opaque alpha, so `grey: true` loses nothing.
- Every mask has its image's file name, height and width. Both archives store their members in the same order,
  which is no name order (`leo2_74`, `new_ind_124`, `new_ind_104`, `Fe-1_28`, ...); the pairing does not rely
  on it.
- The 457 RGB masks have R = G = B and hold 0, one top value (236 in 359 masks, 239 in 98) and a few values
  between along the outline of the mark: 0.11% of their pixels lie strictly between 0 and the top value, 0.044%
  between 64 and 191. The binding thresholds them at 128; the deposit states no threshold, so its reasons ask a
  person to confirm it.

Bound as five raws and five labels, one pair per row of the table, with `count: 100`: the first 100 images of
the archive (they end at byte 181,391,256 of its tar), 48, 5, 17, 25 and 5 planes. A job fetches 201,326,592
bytes for them (the scan reads ahead in steps of up to 32 MiB, and `masks.tar.gz` to the last mask wanted). Zenodo answered most range requests with 429
while this was tested, about 20 MB a minute getting through, so the whole archive would take a job well over an
hour; raising `count` and `pair_count` (and `planes`) adds the rest.

Tested:

- All 1,120 pairs, with no `count`, read through the snippet from a local range server holding the two
  downloaded archives (md5 as Zenodo states them) and compared with a separate decoding of the archives
  (`tarfile`; `imagecodecs` for the 8 and 16 bit files, `pypng` for the 1-bit masks, which returns the stored
  0 and 1): every raw plane equals its image's grey values, every label plane its mask's 0 and 1, in the name
  order of a separate listing, shapes [598, 1103, 1536], [65, 1894, 2048], [129, 1103, 1536], [229, 768, 1024]
  and [99, 1536, 2048]. The scan fetched 2,197,312,723 bytes in 270 requests.
- `harness smoke` and `harness crop` on the example binding from `zenodo.org`: see the pull request.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
