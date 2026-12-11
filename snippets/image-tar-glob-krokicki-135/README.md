# image-tar-glob-krokicki-135

Reads the PNG and JPEG members of a plain, uncompressed tar archive (`.tar`) as one array: the members a glob
over their names matches, one per z plane. It is `image-targz-glob` for a tar that is not compressed, so its
members are read where they lie instead of out of a gzip stream. A member with samples (RGB) is returned as a `c`
axis, `zcyx`; a grey member is one plane of its stored values, `zyx`. The format is taken from each member's first
bytes, not its name.

- **URL.** Exactly one per array: the tar's plain URL. The members are named by a param, not by `<url>::<glob>`,
  because `io` reads `::` as a zip member.
- **`members`** (needed): a glob over the full member names in the tar (`fnmatch` syntax, case-sensitive: `*`,
  `?`, `[...]`; `*` also crosses `/`), e.g. `pbcseg_final_v1/*_ccrop.jpg`. A name without glob characters is one
  member. A leading `./` is dropped from the member names and from the glob, so a tar written with `tar -cf x.tar
  ./folder` (members `./folder/...`) and one written without the `./` are bound alike. Only regular files match;
  folders and links are passed over, and of a name the tar holds twice the later entry is read, as `tar -x` leaves
  it.
- **Choosing `members`.** Left out, or matching nothing, `open_array` raises an error that lists what the tar
  holds: its files grouped by folder and extension, each group written as the glob that selects it, with the
  number of files and one of their names, e.g. `'pbcseg_final_v1/*.jpg' (10298, e.g.
  'pbcseg_final_v1/BA_100102_ccrop.jpg'), 'pbcseg_final_v1/*.png' (10298, e.g.
  'pbcseg_final_v1/BA_100102_ccrop_mask.png')`. `harness smoke` on a binding without `members` shows it; nothing
  else has to read the tar.
- **Plane order and pairing.** The matched members are sorted by full name, whatever order the archive stores
  them in. **`key`** (optional) is a regular expression searched in each matched name: the planes are then sorted
  by its groups (the whole match when it has none), compared as text. Use it when two arrays name the same image
  differently, e.g. `<id>_ccrop.jpg` and `<id>_ccrop_mask.png`: `([^/]+)_ccrop\.jpg$` and
  `([^/]+)_ccrop_mask\.png$` give both the key `<id>`, so z index k of the label is the mask of z index k of the
  raw when both arrays hold the same ids. A name `key` does not match, or two members with one key, raise.
- **`pair_members`, `pair_key`** (optional, on a label): the `members` and `key` of the raw it pairs with, in the
  same tar. `open_array` then computes the raw's keys too and raises unless the two sets of keys are equal,
  naming the members that have no partner. With them the pairing is checked on every open instead of resting on
  the binding's `reasons`; the harness itself compares only the shapes. The raw's own binding stays as it is.
- **Reaching the members.** A tar has no index: each member is a 512-byte header followed by its bytes.
  `open_array` opens the tar with `io.open` and walks the headers from the first to the last, once, to learn
  each member's name, offset and size. Where the members are long, the walk reads one 1 MiB block (`io`'s unit)
  at each header and steps over the member's bytes. Where the next header lies less than 1 MiB on, the members
  are small and the tar is read through, in steps that double up to 32 MiB (`io` asks for those in several
  requests at once). So a tar of many small images costs all of its bytes once, and a tar of long members costs
  about 1 MiB per member plus the members that are read. The tar is staged whole with `io.fetch` only where the
  server has no Range or Content-Length (`NeedsFetch`).
- **Files.** PNG (8 or 16 bit, grey or colour) or JPEG. Every member of one array must give the same shape and
  dtype as the first; one that differs raises at `read`, naming both members.
- **Axes.** A member without samples is `zyx`. A member with samples is `zcyx`, `c` in the file's sample order
  (R, G, B). With one member the `z` axis is dropped (`yx`, `cyx`). z is the order of the members, a stack of
  independent images, not a depth.
- **Values** are the decoder's (`imagecodecs`), unchanged: a mask PNG returns its stored ids. JPEG is lossy, so
  a JPEG is fit for raw images, not for ids.
- **Access.** `plane`: one member is one z plane, and PNG and JPEG have no part that can be decoded alone, so any
  region of a plane costs its whole member, and `read` cuts the region out of it. A plane is read from its own
  byte range in the tar, served from `io`'s block cache where the walk has read it. `open_array` decodes the
  first plane only (shape and dtype). The last decoded member is kept, so the three `c` planes of one image are
  decoded once.
- **dtype.** The file's. **Voxel size:** `None`; PNG and JPEG resolution fields describe print size.

## Known limits

- Bytes and time: the walk goes through every header of the tar on every job (the block cache is per job), and
  where the members are small that is the whole tar. There is no param to stop the walk early, so a multi-GB tar
  of small files can pass the job's byte cap (`BudgetExceeded`).
- Each array walks the tar itself. Two arrays on one tar share the bytes through `io`'s cache, so the second walk
  uses no network.
- A palette PNG or a 1/2/4-bit grey PNG raises: the decoder would turn palette indices into colours and rescale
  low bit depths to 0..255, so stored ids would be lost.
- Samples are exposed as stored: an RGBA member has 4 `c` planes. There is no param to pick or drop a sample.
- A crop holds one `c` plane (the harness samples a plane per crop), so a colour image yields single-sample
  crops.
- Each member is read whole into memory, so this is for tiles, not for large images. Members of differing shape
  (e.g. crops of varying size) cannot be one array.
- Only a plain tar: a `.tar.gz`, `.tar.bz2`, `.tar.xz`, `.tar.zst` or a zip raises, naming what the first bytes
  are (`image-targz-glob` reads a tar.gz). One tar per array. Sparse members are passed over.
- `pair_members` looks in the same tar only; a raw in another archive cannot be checked this way.
- Keys are compared as text, so `frame_10` sorts before `frame_9`; a `key` cannot order unpadded numbers.

## Example

`examples/hf-apple2373-wbcattplus-wbc-attributes-segmentation.yaml`: WBCAtt+, 10,298 brightfield images of
white blood cells from peripheral blood smears (JPEG, RGB `uint8`, 360x360) and one `uint8` semantic mask per
image (grey 8-bit PNG, ids 0..5: background, cytoplasm, nucleus, platelets, red blood cells, vacuoles), all in
`pbcseg_final_v1.tar` (190,085,120 bytes, 20,596 files and one folder entry, images and masks interleaved, names
`./pbcseg_final_v1/<id>_ccrop.jpg` and `./pbcseg_final_v1/<id>_ccrop_mask.png`). The binding reads the images as
`zcyx` (10298, 3, 360, 360) and the masks as `zyx` (10298, 360, 360), paired by `<id>` with `key`, the label
checking its ids against the raw's with `pair_members`/`pair_key`.

Checked on the data while the snippet was written: every one of the 10,298 image planes and 10,298 mask planes
read through the snippet equals the member read from a downloaded copy of the tar with `tarfile` (the masks
decoded there with `pypng`, another decoder); all 20,596 members have one header shape each (baseline 8-bit
3-component JPEG 360x360; 8-bit grey PNG 360x360); the masks hold the ids 0..5 and nothing else (49.2% 0, 6.5%
1, 5.3% 2, 0.3% 3, 38.7% 4, 0.1% 5); and on every tenth pair the mask's nucleus overlaps the dark part of its
own image (median IoU 0.80) far more than that of the next image (0.39). Smoke fetched 190,085,120 bytes, the
tar once, and opened both arrays in about 10 s. The example binding's `snippets_commit` is the commit before
this snippet's own (a binding can't name the commit that adds it); a binding written by the worker names a
commit that contains the snippet.
