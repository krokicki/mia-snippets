# tiff-png-nested-zip-staged-glob-i715

Reads grey or RGB images, TIFF or PNG, one per member of a zip that lies **inside another zip whose server sends
no `Content-Length`**, chosen by glob and stacked along z. It reads masks that were saved as RGB or RGBA
pictures as one integer or boolean plane, pairs an image folder with its mask folder, and splits a folder of
mixed image sizes into one array per size.

Why it exists: the snippets that read a nested zip (`tiff-palette-nested-zip-canvas-krokicki-75`,
`png-zip-canvas-glob-i333`) open the inner zip with `io.open` or `io.fetch` of `<outer zip url>::<inner zip>`.
Both need the outer zip's central directory by range, and so its size from a HEAD request. The UCI repository's
static zips (`archive.ics.uci.edu/static/public/<id>/<name>.zip`) are sent chunked, without `Content-Length`,
and every one of those calls, and `harness list`, stops with `NeedsFetch`; only `io.fetch(<outer zip url>)`
works. `tiff-png-zip-staged-glob-krokicki-39` stages a zip that way but reads grey images of the staged zip
itself, not of a zip inside it, and no colour. This snippet stages the outer zip, takes the inner zip out of it
and does the rest locally.

- **URL.** One url per array: `<outer zip url>::<inner zip member>`. The part after `::` is the exact name of
  one zip inside the outer zip, no glob. A plain `<zip url>` is read too, for a zip that holds the images
  itself. An inner member that is not there raises with the outer zip's members; a second `::`, or a glob
  after `::`, raises.
- **`glob`** (required) chooses the images among the member names of the zip the url names: `fnmatch` syntax
  (`*`, `?`, `[...]`; `*` also crosses `/`), or one member name. Every match is one z plane. The pattern is a
  param and not part of the url because the harness cannot resolve a member of this zip itself.
- **Files.** Every member is one image, told apart by its first bytes and not by its name:
  - TIFF with one page, grey (`YX`) or RGB (`YXS`, or `SYX` stored as planes), any dtype `tifffile` decodes,
    with or without extra samples. Several pages, a palette or a volume raise at open and say what is there.
  - PNG, 8 or 16 bit, grey or RGB, with or without alpha. Palette and 1/2/4-bit PNGs raise at open.
  - **Alpha** (a PNG's alpha, a TIFF's extra samples) is dropped when it says nothing: it must be the largest
    value of the dtype (255, 65535) at every pixel. Any other alpha raises at `read` and names the file; the
    snippet does not read a mask kept as transparency.
- **Axes of an image array.** `zcyx` when the files are RGB (c = red, green, blue, as stored), `zyx` when they
  are grey. `z` is there for one member too. z is a file index, not a depth.
- **`mask: true`** reads the members as masks: the array is `zyx` whatever the files' samples are, and a pixel
  is the largest of its colour samples, in the file's dtype. A mask saved as an RGB or RGBA picture (white on
  black) is then one integer plane, 0 where every sample is 0, which a label needs: it has no c axis. RGB and
  RGBA files can sit in one such array. A float mask needs `threshold` (a label is integer or boolean).
- **`threshold: N`** (with `mask: true`) makes the array boolean: `True` where the largest colour sample is
  above `N`. It is for masks that are not two-valued, where nonzero is not the object.
- **One shape per array.** All members of an array must have one height, width and dtype, and image arrays one
  number of colour samples. Members of several sizes raise at open, and the error lists each size with its
  count and first file names. **`size: [height, width]`** keeps only the members of that size, so a folder of
  mixed sizes is bound as one array per size, raw and label with the same `size`. Nothing is padded or resampled.
- **Order and `key`.** The planes are ordered by each member's key, digit runs comparing as numbers (`9.tif`
  before `10.tif`). Without `key` the key is the base name (the member name after its last `/`) without its
  extension. `key` is a regular expression matched against the whole base name, extension included; the key
  is what its capture groups hold. Arrays bound with the same key rule over folders that hold the same keys
  are in the same order, which is what pairs a mask plane with its image plane. A name the expression does not
  match raises, and so do two members with one key (a glob over several folders that reuse names).
- **`partner`.** A member name or glob in the same zip (not a url). Only the members whose key is the key of a
  file it names are kept: the images that have a mask. Every file it names must have a member of the array;
  one without raises and is listed. `partner` is applied before `size`.
- **Values** are the decoder's (`tifffile`; `imagecodecs` for PNG), unchanged, apart from `mask` and
  `threshold`. PhotometricInterpretation is not applied: a MINISWHITE TIFF is returned as stored.
- **Access.** `plane`. `open_array` stages the whole outer zip with `io.fetch` (its full size counts against
  the job's byte cap once; later arrays and later jobs with the same dataset cache hit the cache), inflates the
  inner zip into memory (kept for the other arrays of the job, which name the same inner zip) and reads the
  header of every member the array takes: 29 bytes of a PNG, the tags of a TIFF, for which a deflated member is
  inflated. No pixel is decoded. `read` inflates and decodes the members of the planes it is asked for, cuts
  the region and keeps the last decoded plane. A deflated member, and a PNG, cannot be read in part.
- **Voxel size.** `None`. The files this was written for state none (no resolution tags, no pHYs chunk), and
  plain TIFF and PNG resolution fields describe print size.

## Choosing the params

Nothing here needs `harness list` or `harness describe <file>`, which cannot read such a zip. The errors say
what the zip offers.

- **The url's inner zip.** Bind the outer zip url alone with any `glob`: the error lists the outer zip's
  members (`'(top level)': 1 .zip ('An eye on the vine.zip')`) and says how to name one in the url.
- **`glob`.** Bind any pattern that cannot match, e.g. `glob: nothing-matches-this`. The error lists the inner
  zip folder by folder: file counts by extension and the first three names
  (`'An eye on the vine/Original images/Microscope 2/images/': 11 .png ('M2_1.png', 'M2_2.png', 'M2_3.png', ...)`).
  Bind one array per image folder and one per mask folder, anchored at the folder.
- **`mask`.** Bind a mask folder without it first, as a raw: `harness smoke` reports its shape, and a
  shape with a c axis (`[n, 3, h, w]`) is a mask saved as a picture, which needs `mask: true` to be a label.
  For a grey mask `mask` changes nothing but states the intent.
- **`threshold`.** `harness describe --binding` of the label bound with `mask: true` alone gives, per plane,
  `ids` (distinct nonzero values) and `fraction_nonzero`. One id is a two-valued mask and needs no threshold.
  Hundreds of ids is a soft mask, and a `fraction_nonzero` far above what the object covers says its background
  is not exactly 0. Half the largest value (127 for 0..255) cuts a soft edge where it is half covered, but
  breaks lines thinner than a pixel into pieces (`median_components` rises); a value just above the
  background's keeps them whole. Look at the values and say which was chosen.
- **`size`.** Leave it out. If the folder mixes sizes the error lists them
  (`[1040, 1392]: 6 ('M2_1.png', 'M2_4.png', 'M2_5.png', ...); [2304, 2304]: 5 (...)`); bind one raw and one
  label per size.
- **`key` / `partner`.** Start without `key`. Give each raw `partner: <its masks' glob>`: it keeps the images
  that have a mask and raises on a mask without an image, listing those files and the array's first names. If
  the two folders spell one field differently, write a `key` whose groups hold what identifies a field and
  give it to both arrays.

## Tested on

`uci-966-vine-wood-fungi-fluorescence` ("An eye on the vine", UCI dataset 966): the download zip (163,461,403
bytes, no `Content-Length`) holds one deflated member, `An eye on the vine.zip` (164,034,154 bytes), with 2,649
files: 16 full-size fluorescence images of vine wood sections with their fungus masks (`Original images`, PNG:
5 of 1536 x 2048 from one microscope, 6 of 1040 x 1392 and 5 of 2304 x 2304 from another), 881 real and 427
synthetic 256 x 256 thumbnails with masks (`Thumbnail images`, TIFF, LZW). Every image is 8-bit RGB; every mask
is a picture too, RGB TIFF or RGBA PNG (alpha 255 everywhere; one plain RGB). The original and real thumbnail
masks hold 0 and 255 only; the synthetic masks are soft (0 to 255, background 0 or 1).

The example binds the 16 originals as three raws (one per size) and the synthetic thumbnails as a fourth, each
with its masks; it leaves out the real thumbnails, which are tiles of the originals (see its `reasons`). From
archive.ics.uci.edu: `harness smoke` staged the outer zip and passed (163,461,403 bytes, 7 s; 3 s once the zip
is cached); `harness crop --n 16` made 16 crops that `harness verify` accepted, with the record's licence filled
in by hand (the issue's record block carries none, and without it `crop.json has no licence` is verify's one
complaint); the label outlines of the crops lie on the filaments; `harness describe --binding` ran. Every plane
of all six image folders and their masks (3,972 planes: image, mask as uint8, mask above 127) was read through
the snippet and compared with a separate decoding of the member. About 1 s of opening the first array is the
inflating of the inner zip, done once a job.

Grey and 16-bit files, planar and extra-sample TIFFs, 1-bit and float masks, an alpha that is not opaque, a
stored inner zip, a plain (not nested) zip and every error above were exercised on synthetic zips over a local
range server only.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.

## Known limits

- The job's byte cap must admit the whole outer zip, even for one small member. Where the server reports the
  zip's size, the range-reading nested-zip snippets cost less.
- The inner zip is held in memory, inflated, for as long as the job runs (164 MB here). An inner zip of many
  GB does not fit the job's memory limit and fails with `MemoryError`; a stored inner zip is read into memory
  as well, although it could be read in place.
- One level of nesting: a zip inside a zip inside a zip is not opened.
- Harness commands that resolve urls themselves still meet `NeedsFetch` on such a server: `harness list`, and
  `harness fetch`, which by its code reports the url as `stream` instead of caching it (read, not run).
  `smoke`, `crop` and `describe --binding` go through the snippet and work.
- One image per member: no stacks, no palette or 1/2/4-bit PNG, no JPEG, no two-sample or four-colour images.
- No fill: images of different sizes are never put on one canvas, so a folder with many sizes needs as many
  arrays (`png-zip-canvas-glob-i333` pads instead, for grey PNGs on a server that reports sizes).
- `open_array` inflates every TIFF member once to reach its tags; with thousands of large members that is
  seconds per array. Each `read` of a plane inflates its member again.
- `mask` takes the largest colour sample, so a mask whose object is dark on a bright background is read as
  stored (the background nonzero), and `threshold` only keeps what is above it. Alpha is never the mask.
- `partner` takes one name or glob, in the same zip as the array; there is no complement (the images without
  a mask).
