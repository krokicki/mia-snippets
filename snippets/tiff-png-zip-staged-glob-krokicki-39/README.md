# tiff-png-zip-staged-glob-krokicki-39

Reads single-plane grey images, TIFF or PNG, that are members of one zip, chosen by glob and stacked along z,
from a zip whose server sends no `Content-Length`. Folders that name the same field differently are put in the
same order by a key the binding gives, and a raw can be cut down to the files that have a mask.

Why it exists: the zip snippets that take globs (`image-tiles-glob-krokicki-9` and others) expand them with
`io.expand` and read each member through `io.open` or `io.fetch` on the `<zip url>::<member>` url. Both need
the zip's central directory by range, and so the zip's size from a HEAD request. A Dataverse
`/api/access/datafile/<id>` (datadoi.ee) answers HEAD without `Content-Length`, and all of them, and
`harness list`, stop with `NeedsFetch`. `io.fetch(<zip url>)` of the zip itself works there.
`tiff-zip-staged-instance-masks` stages a zip that way but reads one TIFF member per array and no PNG. This
snippet stages the zip and does the rest locally: it expands the globs against the staged zip's member names
and reads every member they name.

- **URLs.** Each url is `<zip url>::<member>` or `<zip url>::<glob>` (`fnmatch` syntax: `*`, `?`, `[...]`;
  `*` also crosses `/`). All urls of one array must be in the same zip. Every member the urls name is taken
  once, whatever the order of the urls. A url that matches nothing raises.
- **Files.** Every member is one grey plane: a TIFF with one series of one page (`YX`; size-1 axes are
  dropped), or an 8 or 16 bit grey PNG. The two are told apart by their first bytes, not by the name. All
  members of one array must have the first one's shape and dtype. Anything else raises when the array is
  opened and names the member: a stack, an RGB or palette image, a low-bit PNG, a file that is neither.
- **Axes.** `zyx`, one member per z plane; `yx` for a single member. z is a file index, not a depth.
- **Order and `key`.** The planes are ordered by each member's key, digit runs comparing as numbers (field 9
  before field 10). Without `key` the key is the base name (the member name after its last `/`) without its
  extension. `key` is a regular expression matched against the whole base name, extension included; the key
  is what its capture groups hold. Use it when the folders of a raw and its label, or of two raws that share a
  label, name one field differently, and give the same `key` to all of them: arrays with the same keys are in
  the same order. A name the expression does not match raises, and so do two members with one key.
- **`partner`.** A member name or glob in the same zip (not a url). Only the members whose key is the key of a
  file it names are kept: the images that have a mask. Every file it names must have a member of the array;
  one without raises and is listed. This is the check that a mask folder pairs with an image folder.
- **`exclude`.** The complement: the members whose key is the key of a file it names are dropped. Again a
  file it names without a member of the array raises. With `partner` on one raw and `exclude` on another, the
  images with a mask and the images without are two raws that share no file. `partner` and `exclude` cannot
  be set together.
- **`invert: true`.** For boolean (1-bit) masks that store `False` on the object: the array is the logical
  NOT of the file. It changes no information, only which of the two values is the object; the harness takes
  nonzero as the object. A member of another dtype raises.
- **Values** are the decoder's (`tifffile`, `imagecodecs` for PNG), unchanged except for `invert`. A 1-bit
  TIFF is `bool`, with the stored bits as `tifffile` returns them: PhotometricInterpretation is not applied
  (see `invert`).
- **Access.** `plane`. `open_array` stages the whole zip with `io.fetch` (its full size counts against the
  job's byte cap once; later arrays and later jobs with the same dataset cache hit the cache) and reads the
  header of every member: 29 bytes of a PNG, the tags of a TIFF, for which a deflated member is inflated. No
  pixels are decoded. `read` inflates and decodes the members of the planes it is asked for, cuts the region
  and keeps the last decoded plane. A deflated member, and a PNG, cannot be read in part.
- **Voxel size.** From the `BTIImageMetaData` XML that a BioTek Gen5 reader (Cytation) writes into a TIFF's
  ImageDescription: `ImageHeightMicrons` / `PixelHeight` and `ImageWidthMicrons` / `PixelWidth`, when every
  member of the array states the same and for its own pixel grid. The micron values are whole numbers, so the
  result is good to about 0.3 %. Otherwise `None`: plain TIFF and PNG resolution fields describe print size.

## Choosing the params

Nothing here needs `harness list` or `harness describe`, which cannot read such a zip. The errors say what
the zip offers.

- **The globs.** Bind any glob, e.g. `<zip url>::*`. A glob that matches nothing raises with the zip's
  contents as file counts by folder and extension (`'U-Net3 training/Manual ground truth/': 10 .png; ...`).
  A glob over several folders raises too and names the members: two with one key, or the first whose shape
  or dtype differs from the first member's.
- **`key`.** Start without it. If a raw and its label then differ in length or `partner` raises, the error
  lists the files without a member and the first names of the array; compare the two spellings and write an
  expression whose groups hold the parts that identify a field and leave out the parts that differ (a channel
  number, a channel name, a suffix). Two members with one key raise and name both, which shows a key that
  leaves out too much.
- **`partner` / `exclude`.** When a label folder has fewer files than its raw's folder, the harness reports
  the two shapes. Give the raw `partner: <the label's glob>`; bind the remaining images, if they have another
  label, with `exclude: <the same glob>`.
- **`invert`.** The file does not say which value is the object. tifffile writes a boolean array as a 1-bit
  TIFF with PhotometricInterpretation MINISWHITE by default, whatever the array meant, so the tag is no
  evidence. Look at the values: `harness describe --binding` gives `fraction_nonzero` per label plane, and an
  object mask that covers most of the image (cells on 80 % of a sparse field) is stored the other way round.
  The label overlay of a test crop, or the label's overlap with a hand-drawn mask of the same field, confirms
  it.

## Tested on

`datadoi-re-305-ut-gpcr004-cho-k1-segmentation`: `U-Net3 training.zip` (776,191,689 bytes, 583 files, all
deflated) at `https://datadoi.ee/api/access/datafile/2950`. 191 fields of view of one well, 904 x 1224, each
as a bright-field TIFF (`F4_02_1_100Z4_Bright Field_001.tif`, uint16, uncompressed, with Cytation metadata),
a flat-field corrected RFP TIFF (`F4_02_2_100Z4_RFP_001.tif`, uint16, PackBits) and a U-Net3 prediction
(1-bit TIFF named like the RFP image, `True` on the background); 10 of them have a hand-drawn mask (PNG,
uint8, 0/1). Two of the 10 masks name another focal plane than the images in the zip (`189Z5`, `190Z5` for
`189Z4`, `190Z4`), so the example's `key` holds well, read, field and cycle and leaves the focal plane out.
The example binds four raws, the RFP and the bright-field images of the 10 fields with a manual mask and of
the other 181, and six labels. Every plane of the ten arrays was read once; `harness smoke`, `harness crop`
and `harness describe --binding` ran on it. Opening the ten arrays took 10 to 15 s with the zip staged, and
reading all 784 planes 17 s.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.

## Known limits

- The job's byte cap must admit the whole zip, even for one small member. Where the server reports the zip's
  size, the range-reading zip snippets cost less.
- Harness commands that resolve member urls themselves still meet `NeedsFetch` on such a server:
  `harness list` stops with it (run here), and `harness fetch` expands each glob url with `io.expand`, so by
  its code it reports the url as `stream` instead of caching it (read, not run). `smoke`, `crop` and
  `describe --binding` go through the snippet and work.
- One grey plane per member: no stacks, no colour, no channels, no palette or 1/2/4-bit PNG, no JPEG.
- `open_array` inflates every TIFF member once to reach its tags (a TIFF's tags may follow its pixels); with
  hundreds of 2 MB members that is seconds per array, and it is what lets a member of another shape or dtype
  fail at open instead of at some later crop. Each `read` of a plane inflates its member again, also when the
  member is stored and its TIFF uncompressed, where rows could be read in part.
- `partner` and `exclude` take one name or glob, in the same zip as the array.
- `invert` is for `bool` files only. An integer mask that stores 0 on the object is not handled, and a
  MINISWHITE TIFF of more than one bit is returned as stored.
- The voxel size is read from the Cytation XML only; an array whose members disagree, or of which only some
  carry it, states none.
