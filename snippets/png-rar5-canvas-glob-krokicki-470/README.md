# png-rar5-canvas-glob-krokicki-470

Reads the PNG images inside a **RAR 5 archive** as one array, one image per z plane, where the images **differ
in height and width**. It was written for `Dataset-Bacteria.rar` (Hugging Face, 3.5 GB): 2034 RGBA PNGs of
Gram-stained bacteria in 33 species folders, square, in 100 different sizes from 739 x 739 to 1532 x 1532.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). An image's pixels sit unchanged at the **top left corner** of its plane: plane
pixel (y, x) is the file's pixel (y, x). The rest of the plane, below and to the right of the image, is 0 in
every sample. Nothing is cropped or resampled. See *What the fill means*.

The other RAR 5 snippets decode TIFF, NRRD or JPEG and want members of one size; the PNG canvas snippets read
zip and tar.

## What it reads

- **URL.** One: the archive's plain URL. The images are named by `glob`, never by `<url>::<member>` (a zip
  member's address, which the harness expands through a zip directory).
- **Images.** Every member `glob` matches is one z plane, sorted by member name as strings. PNGs of 8 or 16
  bits: grey, grey + alpha, RGB or RGBA. All members of one array have the first one's colour type and bit
  depth. Refused, with an error naming the member: a palette PNG, a 1-, 2- or 4-bit PNG, a PNG with a `tRNS`
  chunk (a transparent colour, which a decoder turns into an alpha sample), a member that is not a PNG.
- **Axes.** A grey PNG is `zyx`. A PNG with samples is `zcyx`, the samples in file order as c (red, green,
  blue, alpha), or the ones `channels` names. `z` is there for one image too; it is a stack of independent
  images in name order, not depth.
- **Values** are the stored samples in the file's dtype (`uint8`, `uint16`): no gamma, no background, and alpha
  is not applied to the colours. **Voxel size** `None`: nothing in a PNG is read as a pixel size.
- **Access** `plane`: one member is one plane.

## Params

Every choice can be made from this snippet's own errors, which `harness smoke` shows. `harness list` and
`harness describe` do not read RAR.

- **`glob`**: an `fnmatch` pattern over the full member names (case-sensitive, `*` also crosses `/`), e.g.
  `Dataset-Bacteria/Escherichia coli/*.png`. Bind without it, or with a guess that matches nothing, and the
  error lists the archive's folders with the kind and number of their files, as patterns to copy:
  `'Dataset-Bacteria/*/*.png' (2034 files in 33 folders, the first 'Dataset-Bacteria/Acinetobacter baumannii')`.
- **`canvas: [height, width]`**: needed when `glob` matches more than one member (one member is its own size,
  with nothing added). At least the largest height and the largest width among the members. Bind without it
  and the error states the sizes, read from the members' PNG headers:

  ```
  The 60 members are, as height x width (members): 1225 x 1225 (30), 739 x 739 (5), 938 x 938 (4), ...;
  the smallest canvas that holds them all is [1225, 1225]
  ```

  A header costs one range read, which the harness makes in 1 MiB blocks, so this is done for every member
  only when the glob matches 128 at most. For more, 128 members spread evenly through the name order are read
  and the error says so: its `the canvas is at least [H, W]` is then a lower bound. **A glob of one folder at a
  time gets the full statement**, and a tighter canvas (see below).
- **`channels`**: the 0-based samples that become c, in this order. `[0, 1, 2]` drops the alpha of an RGBA PNG.
  Decide from what alpha is in the files: bind without `channels` and look at the last channel in `harness
  describe --binding`, or at a crop. An index the files do not have raises and names the samples
  (`0 = red, 1 = green, 2 = blue, 3 = alpha`). A grey PNG takes no `channels`.

## Sizes are read late

Only the first member's header is read at open (it gives dtype and samples). The header of every other member
is read when a read first reaches its plane: reading all of them at open would cost a 1 MiB block per member,
2 GB for the example. So two errors come at `read`, not at open, each naming the member:

- a member **larger than the canvas** (`... is 1532 x 1532 (height x width) and does not fit params.canvas
  [1225, 1225]; ... give a canvas of at least [1532, 1532]`);
- a member of another colour type or bit depth than the first.

A canvas taken from the full statement of the `canvas` error (128 members at most) cannot meet the first one.

## What the fill means

- The 0 below and to the right of an image is not data, and it cannot be told from a real 0 by its value. An
  image's extent on its plane is rows 0 to its height, columns 0 to its width, which its PNG header states.
- The harness draws crops anywhere on the canvas. A crop can show an image's lower or right edge with 0 beside
  it; a crop with no image pixel is constant, and the harness's content filter drops it.
- Keep the canvas tight: one large image makes every other plane of the array partly fill. The glob is the
  only way to split a set, so bind folders (or name patterns) of similar sizes as arrays of their own.
- In the example the files hold their own 0: each image is a circular field of view with RGB 0 and alpha 0
  outside the circle (21% of every file), so the fill continues what the files have in their corners.

## The RAR 5 archive

No RAR decoder is on the harness allowlist, so `snippet.py` reads the container itself (the reader of
`jpeg-rar5-csv-box-rows-krokicki-213`, copied: snippets share no code).

- **Listing.** From the copies of the file headers that RAR keeps at the end of an archive (the quick open
  record; the example has one, so its 2034 members are listed from reads at the archive's two ends, 1.8 MB),
  else by walking the archive from header to header. Every header is checked against its CRC32.
- **Stored members** (method 0, what RAR does with PNGs it cannot shrink, and all of the example) are read
  where they lie. A PNG's pixels are one zlib stream of rows, each filtered against the row above, so a region
  costs the stream from its start to the region's last row and no more: `read` fetches the member in blocks up
  to that row, checks each `IDAT` chunk's CRC, inflates that far, and has libpng unfilter the rows (wrapped
  unchanged into a PNG of that many rows, cut at the region's last column). A region that reaches the image's
  last row reads the member whole, checks it against the CRC32 of its RAR header and decodes it.
- **Compressed members** (methods 1 to 5 of RAR 5.0, not solid) are unpacked whole by the snippet's own
  decoder and checked against their CRC32, then decoded. So is an interlaced PNG, which has no row order.
- The image decoded last is kept, so the c planes of one image, and further boxes on it, are one decode.
- **Refused**, with the reason: a member packed solid, an encrypted member or encrypted headers, a volume of a
  multi-volume archive, a member without a CRC32, the RAR 7 compression, RAR 1.5 to 4 archives.
- A host that serves no ranges gets the archive fetched whole (`io.fetch`), once.

## What was tested

On `Dataset-Bacteria.rar` (all 2034 members stored, 8-bit RGBA, not interlaced):

- The headers of all 2034 members were read once (2.0 GB of blocks) to choose the example's canvases: all are
  PNG, 8-bit RGBA, square, 739 to 1532 pixels, 100 sizes; 571 are 1225 x 1225, 17 are 1532 x 1532.
- Members of four sizes (739, 832, 1225, 1532) were compared with `imagecodecs.png_decode` of the member's
  bytes: the top 256 rows, 25 random 256 x 256 boxes each (each on a newly opened array, so through the partial
  read), the whole plane with all four samples, and with `channels: [0, 1, 2]`. All 60 planes of the first
  folder, and four planes of one array over all 2034 members (`canvas: [1532, 1532]`), likewise. All equal.
- `harness smoke` on the example binding: ok, 35,401,880 bytes (the listing, and one block per array for its
  first member's header), 5 s. `harness crop --n 8`: 8 crops made, 1 box rejected for content, 43.8 MB;
  `harness verify`: every crop ok.
- Each of the 33 folder globs, bound without `canvas`, raises with the sizes of all its members and the
  smallest canvas, which is the one the example binds (33 of 33).
- A whole 1225 x 1225 plane decodes in 0.06 s; a 1532 x 1532 one in 0.09 s.

On hand-made archives: stored members of every colour type at 8 and 16 bits, random regions with steps,
negative steps and integer indices against numpy indexing of the padded stack; a server without ranges; a
region above an image's last row (1.0 MB read of a 2.5 MB member); every error above; and compressed members
written as RAR 5.0 blocks of literal codes only, with a damaged one failing its CRC32.

## Limits

- The RAR 5.0 unpacker met no real compressed member here (the example's are all stored). It is the code
  `-213` ran on 176 real members; the CRC32 check stands behind it, so a stream it gets wrong raises.
- Interlaced PNGs were not met and not tested; they go to libpng whole.
- One archive per array. Unpacked members are kept up to 64 MiB for the process.
- A PNG whose image data is one large `IDAT` chunk is read to the end of that chunk, whatever the region.
- A canvas cannot be checked at open against members whose headers were not read (*Sizes are read late*).
- A class that only the folder name gives (as in the example) is not an array: bind one raw per folder to keep
  it with the crops.

## Example

`examples/hf-mbjamshidi-bacteria-gram-stain-33-types.yaml`: 33 raws, one per species folder, each with the
canvas of its folder's largest image (1090 to 1532) and `channels: [0, 1, 2]`. Over the 33 arrays 77% of the
canvas pixels are image pixels and 61% lie inside a circular field.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
