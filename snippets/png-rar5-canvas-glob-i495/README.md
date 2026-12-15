# png-rar5-canvas-glob-i495

Reads PNG images that are **stored members of a RAR 5 archive** at a plain URL and presents them as one array:
one image per z plane, in member name order. The images may differ in height and width. An array has one shape,
so every plane is a canvas: an image's pixels sit unchanged in the centre of its plane and the rest of the plane
is 0 in every sample. Nothing is cropped or resampled.

It exists because the catalog's RAR 5 snippets decode JPEG or TIFF members (they fail on a PNG's first bytes) and
its PNG snippets read zip, tar and 7z. No dependency on the allowlist reads RAR and a snippet may not run
`unrar`, so the container is read in `snippet.py`.

- **URL.** `urls` holds the plain URL of the archive; several archives are concatenated in the order given. A
  `<url>::<member>` URL is refused: that form is a zip member's address, and `harness list` fails on a RAR
  (`BadZipFile`).
- **`glob`** (needed): an `fnmatch` pattern over the full member names (case-sensitive; `*` also crosses `/`),
  e.g. `Dataset-Bacteria/*/*.png` for every folder or `Dataset-Bacteria/Escherichia coli/*.png` for one. Every
  match is one z plane, sorted by member name as strings (`01.png`, `02.png`, ..., folder by folder).
  **How to choose it:** bind without it, or with any pattern. A missing glob, or one that matches nothing, raises
  with the archive's folders, the extension and the number of their files, folders beside each other as one
  entry with their names:
  `the archive's 2034 members are 'Dataset-Bacteria/*/*.png' (2034 files in 33 folders: 'Acinetobacter baumannii', ...)`.
  A match that is not a PNG raises with its name and first bytes.
- **`channels`** (optional): the 0-based samples of each pixel that become the `c` axis, in the order given.
  Without it `c` holds every sample in file order: red, green, blue for RGB; red, green, blue, alpha for RGB with
  alpha; grey, alpha for grey with alpha. **How to choose it:** from what the samples are. The snippet does not
  judge an alpha sample: it is returned as stored unless the binding leaves it out (`[0, 1, 2]`). An index the
  files do not have raises with their samples
  (`the files are RGB with alpha, 8 bits a sample: 0 = red, 1 = green, 2 = blue, 3 = alpha`); grey PNGs have
  no samples and refuse the param.
- **`canvas`** (optional): `[height, width]` of every plane. Without it the canvas is the largest height and
  the largest width among the matched images, which open reads from every image's PNG header. **How to choose
  it:** leave it out, run `harness smoke`, and take y and x of the shape it reports; give it afterwards only to
  spare the header read (see Known limits). With a canvas given only the first image's header is read at open,
  and an image larger than the canvas raises when it is read, naming the file; nothing is cropped.
- **Placement.** Image k of height h and width w is at rows `(H - h) // 2` to `+ h` and columns
  `(W - w) // 2` to `+ w` of plane k. The canvas around it is 0 in every sample (alpha included), which is not
  data.
- **Files.** 8 or 16 bit PNGs of colour type grey, grey with alpha, RGB or RGB with alpha, interlaced or not.
  All files of one array must have one colour type and bit depth (checked on every header read at open, and at
  read otherwise). Palette PNGs, grey PNGs of 1, 2 or 4 bits and PNGs with a transparent colour (`tRNS`) are
  refused, naming the file.
- **Axes.** With samples: `zcyx`; grey: `zyx`. z is there for one image too. z is the order of the files, not a
  depth.
- **Values** are the stored samples, unchanged (`uint8` or `uint16`). Colours are not premultiplied by alpha.
- **Voxel size.** `None`: not read from the files (a `pHYs` chunk, where there is one, is a print density).
- **Access.** `plane`: one member per plane. A read takes the member's bytes by range (the 1 MiB blocks it
  lies in), checks them against the CRC32 of its RAR header and decodes the image whole. The plane read last is
  kept, so the `c` planes and further crops of one image cost one decode.

## The RAR 5 reader

- **Listing.** The signature, then headers with a CRC32 each (checked). When the main header's locator points
  to a quick open record (the copies of all headers that RAR keeps at the archive's end), the archive is listed
  from it in one read. Otherwise it is walked from header to header, which over the network touches one 1 MiB
  block per member. Directories and service records are passed over. No member's data is read to list.
- **Stored members** (method 0) lie in the archive as they are: a member's PNG header is the 29 bytes at its
  data offset and its bytes are one range.
- **Refused**, with the reason: a RAR 4 archive (`Rar!\x1a\x07\x00`), a volume of a multi-volume archive,
  encrypted headers; and, for a member the glob chooses: compression (methods 1 to 5: this snippet does not
  unpack RAR's LZ compression; a PNG is already deflated, so archives of PNGs are often stored), encryption, a
  link, a member split between volumes. Members the glob does not choose may be any of these.

## Known limits

- **Bytes at open without `canvas`.** `io` reads in 1 MiB blocks, so the 29 header bytes of each image cost the
  block they lie in: about 1 MiB per image, once per job (2,034 images: 2,132,553,880 bytes of the example
  archive, 3 minutes from huggingface.co). Nothing is fetched when the archive is in the raw cache. With
  `canvas` given, open costs the archive's first block and its tail (2.9 MB for the example).
- **The canvas is not data.** Crops drawn on these planes can lie on the fill or across an image's edge. A
  tighter reading needs one array per image size, which this snippet does not offer.
- A canvas given by the binding is trusted for every image but the first until that image is read.
- Compressed members are refused, not unpacked.
- Memory: one member's bytes, its decoded image and one plane (about 22 MB for a 1532 x 1532 RGB with alpha
  image of 3.5 MB).
- Tested on real data: one archive with a quick open record and stored 8 bit RGB with alpha members (below).
  Listing by walking, grey, grey with alpha, RGB and 16 bit files, several archives, a host without range
  support (the archive is then fetched whole) and the refusals were read from RAR 5 archives written for the
  test, not met in real data.

## Example

`examples/hf-mbjamshidi-bacteria-gram-stain-33-types.yaml`: Gram-stained brightfield images of 33 kinds of
bacteria (Hugging Face `MBJamshidi/Bacteria-2033Images-33TypesData`). One archive, `Dataset-Bacteria.rar`
(3,508,285,592 bytes, RAR 5 with a quick open record), holding 2,034 stored PNGs as
`Dataset-Bacteria/<species>/<NN>.png` in 33 folders of 57 to 69 files.

- Every member is an 8 bit RGB with alpha PNG, not interlaced, and square. There are 100 different sizes, from
  739 x 739 (5 files) to 1532 x 1532 (17 files); 571 files are 1225 x 1225. The array is `zcyx`
  (2034, 3, 1532, 1532) `uint8` with `channels: [0, 1, 2]`, and 47.0 % of it is canvas.
- The images are circular fields of view. In the seven files looked at (six sizes, six folders), alpha is 255
  inside the circle inscribed in the square (78.3 to 78.4 % of the pixels; pi / 4 is 78.5 %), 0 outside it
  (21.2 to 21.3 %), where red, green and blue are 0 as well, and in between on a rim one or two pixels wide.
  So the files' own corners are what the canvas continues: a field of view on black.
- Read through the harness from huggingface.co (which redirects to us.aws.cdn.hf.co): `harness smoke` with the
  example binding fetched 2,896,024 bytes; without `canvas` (and without `channels`) it reported the shape
  (2034, 4, 1532, 1532) after 2,132,553,880 bytes. `harness crop --n 8` made 8 crops (2 boxes rejected for
  content, 2 for overlap; 9.4 MB).
- Seven planes (z = 0, 31, 62, 533, 1000, 1354, 2033), read whole and as a 256 x 256 box, with `channels` and
  without, equal the same members fetched by a plain ranged request and decoded by pypng, placed in the centre
  of zeros.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
