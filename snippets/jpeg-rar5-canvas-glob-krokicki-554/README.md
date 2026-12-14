# jpeg-rar5-canvas-glob-krokicki-554

Reads the JPEG images inside a **RAR 5 archive** as one array, one image per z plane, where the images **differ
in height and width**. It was written for `data.rar` (Zenodo 17153082, 381 MB): immunofluorescence photographs of
monkey liver sections, 368 RGB JPEGs in four class folders, in 90 sizes from 796 x 1178 to 988 x 1176 (height x
width), nearly all within a few pixels of 982 x 1176.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas of
`params.canvas` (height, width). An image's pixels sit unchanged at the **top left corner** of its plane: plane
pixel (y, x) is the file's pixel (y, x). The rest of the plane, below and to the right of the image, is 0 in
every sample. Nothing is cropped or resampled. See *What the fill means*.

`jpeg-rar5-csv-box-rows-krokicki-213` reads the JPEGs of a RAR 5 archive too, but wants every image of an array
to have one size; `png-rar5-canvas-glob-krokicki-470` is this snippet's design for PNG members.

## What it reads

- **URL.** One: the archive's plain URL. The images are named by `glob`, never by `<url>::<member>` (a zip
  member's address, which the harness expands through a zip directory).
- **Images.** Every member `glob` matches is one z plane, sorted by member name as strings (`x1.jpg`, `x10.jpg`,
  `x11.jpg`, ..., `x2.jpg`). 8-bit JPEGs, grey or colour (three components), baseline or progressive. All members
  of one array are grey or all are colour, as the first one is. Refused, with an error naming the member: a JPEG
  of four components (CMYK, YCCK), a 12-bit JPEG, a member that is not a JPEG or does not decode.
- **Axes.** A grey JPEG is `zyx`. A colour JPEG is `zcyx`, c = red, green, blue as the decoder (libjpeg-turbo,
  through `imagecodecs`) gives them, or the ones `channels` names. `z` is there for one image too; it is a stack
  of independent images in name order, not depth.
- **Values** are `uint8`, the decoded samples. The EXIF orientation, if a file has one, is not applied: the rows
  and columns are the stored ones. **Voxel size** `None`: the JFIF and EXIF densities are print sizes.
- **Access** `plane`: one member is one plane, read and decoded whole (see *The JPEG members*).

## Params

Every choice can be made from this snippet's own errors, which `harness smoke` shows. `harness list` and
`harness describe <url>` do not read RAR.

- **`glob`**: an `fnmatch` pattern over the full member names (case-sensitive, `*` also crosses `/`), e.g.
  `ema2_4classseperation_5CV/train/negative/*.jpg`. Bind without it, or with a guess that matches nothing, and
  the error lists the archive's folders with the kind and number of their files, as patterns to copy:
  `'ema2_4classseperation_5CV/train/*/*.jpg' (368 files in 4 folders, the first
  'ema2_4classseperation_5CV/train/grayzone')`.
- **`canvas: [height, width]`**: needed when `glob` matches more than one member (one member is its own size,
  with nothing added). At least the largest height and the largest width among the members. Bind without it
  and the error states the sizes, read from the members' frame headers:

  ```
  The 50 members are, as height x width (members): 981 x 1177 (3), 983 x 1175 (3), ...; heights 796 to 986 (the
  tallest is '.../grayzone/x27.jpg'), widths 1171 to 1179 (the widest is '.../grayzone/x17.jpg'); the smallest
  canvas that holds them all is [986, 1179]
  ```

  A JPEG's size is in its frame header (SOF), near the start of the file; reading it costs the 1 MiB block of
  the archive it lies in, since the harness reads ranges in such blocks. Every member is measured when the
  headers of all of them lie in at most 256 blocks (the example's 368 members, 137 MB, lie in about 130: 138 MB
  and two to four minutes from Zenodo). For a larger set 128 members spread evenly through the name order are
  read and the error says so: its `the canvas is at least [H, W]` is then a lower bound. A glob of one folder
  at a time gets the full statement where the whole set does not.
- **`channels`**: the 0-based samples of a colour JPEG that become c, in this order: 0 = red, 1 = green,
  2 = blue. `[1]` is the green sample alone (c of length 1). Without it c is red, green, blue. Decide from what
  the samples hold: bind without `channels` and look at the three channels in `harness describe --binding`
  (the example: p50 0, 91, 0), or at crops. The harness draws one c plane per crop, so a sample that holds no
  image gives crops of nothing. An index outside 0 to 2 raises and names the samples; a grey JPEG takes no
  `channels`.

## Sizes are read late

Only the first member's frame header is read at open (it says grey or colour). The header of every other
member is read when a read first reaches its plane: reading all of them at open would fetch most of the
archive (138 MB for the example) every time an array is opened. So two errors come at `read`, not at open,
each naming the member:

- a member **larger than the canvas** (`... is 983 x 1174 (height x width) and does not fit params.canvas
  [981, 1171]; ... give a canvas of at least [983, 1174]`);
- a grey member in an array of colour ones, or the reverse.

A canvas taken from the full statement of the `canvas` error cannot meet the first one.

## What the fill means

- The 0 below and to the right of an image is not data, and it cannot be told from a real 0 by its value. An
  image's extent on its plane is rows 0 to its height, columns 0 to its width, which its frame header states.
- The harness draws crops anywhere on the canvas. A crop at the bottom or right edge of a plane can hold rows
  or columns of 0; a crop with no image pixel is constant, and the harness's content filter drops it.
- Keep the canvas tight: one large image makes every other plane of the array partly fill. The glob is the
  only way to split a set, so bind folders (or name patterns) of similar sizes as arrays of their own.
- In the example 99.0% of the canvas pixels are image pixels: the fill is 0 to 12 rows and 0 to 13 columns on
  every plane but one (`grayzone/x19.jpg`, 796 rows on a canvas of 986).

## The JPEG members

- **A plane is its member, whole.** A baseline JPEG's rows are one entropy coded stream without an index, and
  `imagecodecs.jpeg_decode` decodes a file whole, so any region of a plane costs reading the member (the
  example's are 373 KB on average, in one or two 1 MiB blocks) and decoding it (5 to 10 ms for an image of
  this size). A region that lies wholly in the fill reads the header only.
- The image decoded last is kept, so the c planes of one image, and further boxes on it, are one decode.
- The decoded array is checked against the frame header (height, width, samples, `uint8`) before it is placed.
- The frame header is looked for in the member's first 4 KiB, then in four times as much, and so on: an EXIF
  thumbnail or a colour profile can put it far into the file.

## The RAR 5 archive

No RAR decoder is on the harness allowlist, so `snippet.py` reads the container itself (the reader of
`jpeg-rar5-csv-box-rows-krokicki-213`, copied unchanged: snippets share no code).

- **Listing.** From the copies of the file headers that RAR keeps at the end of an archive (the quick open
  record; the example has one, so its 1004 members are listed from reads at the archive's two ends, 1.8 MB),
  else by walking the archive from header to header, which touches every block that holds a header. Every
  header is checked against its CRC32.
- **Stored members** (method 0, what RAR does with JPEGs it cannot shrink; 984 of the example's 1004) are read
  where they lie, by range.
- **Compressed members** (methods 1 to 5 of RAR 5.0, not solid; 20 of the example's, method 3) are unpacked
  by the snippet's own decoder.
- Every member read whole is checked against the CRC32 of its RAR header, stored or compressed.
- **Refused**, with the reason: a member packed solid, an encrypted member or encrypted headers, a volume of a
  multi-volume archive, a member without a CRC32, the RAR 7 compression, RAR 1.5 to 4 archives.
- A host that serves no ranges gets the archive fetched whole (`io.fetch`), once.

## What was tested

On `data.rar` (1004 members; the 368 of `ema2_4classseperation_5CV/train/`: 360 stored, 8 compressed, all
baseline 8-bit RGB JFIF without EXIF):

- The frame headers of all 368 were read: 90 sizes, heights 796 to 988, widths 1169 to 1182; one image under 975
  rows.
- The issue's case, on one array over all 368 (`canvas: [988, 1182]`): `grayzone/x1.jpg` (981 x 1171), then
  `negative/n85.jpg` (983 x 1174), each compared with `imagecodecs.jpeg_decode` of the member's bytes read
  through `io.open` (not through the snippet's reader): the whole plane with three samples, each c plane, and
  10 random 256 x 256 boxes. The same for 14 more stored members: the tallest, the widest, the lowest, the
  narrowest and 10 spread through the name order. All equal. `channels: [1]` equals c = 1 of the same plane.
- The 8 compressed members were unpacked (CRC32 checked), decoded to the size of their frame header and
  placed with 0 outside it.
- Every plane of the example's first raw (grayzone, 50 members) was read whole: each decodes, fits its canvas,
  and is 0 outside its image. The same read of the other three raws stopped at Zenodo answering 503.
- `harness smoke` on the example binding: ok, 4,987,217 bytes (the listing, and the block of each raw's first
  member), 9 s. `harness describe --binding --planes 12` (which failed with `-213` at `n85.jpg`): ok.
  `harness crop --n 8`: 8 crops made, none rejected, 9.2 MB, 23 s. `harness verify`: its only error is
  `crop.json has no licence` on each crop, because the record block of the issue carries no licence; sizes,
  bit depth, boxes, content and checksums pass.
- Each of the four folder globs, bound without `canvas`, raises with the sizes of all its members and the
  smallest canvas, which is the one the example binds.

On hand-made archives (17 tests over the harness's range server): colour and grey members of differing size,
whole and by 200 random regions with steps, negative steps and integer indices against numpy indexing of the
padded stack; `channels`; one member without a canvas; a region in the fill (no member read); a frame header
behind 328 KB of APP1 segments and fill bytes; compressed members written as RAR 5.0 blocks of literal codes,
one with a wrong CRC32 and one marked solid; a server without ranges; and every error above (glob, canvas,
channels, mixed grey and colour, CMYK, 12-bit, not a JPEG, a damaged JPEG, not RAR 5).

## Limits

- A plane always costs its whole member: nothing of a JPEG is read in part.
- A canvas cannot be checked at open against members whose headers were not read (*Sizes are read late*).
- The colour conversion is the decoder's (YCbCr to RGB, chroma upsampled). A colour JPEG stored as RGB (Adobe
  marker) or with an unusual component layout was not met.
- Progressive, arithmetic-coded and lossless JPEGs go to the same decoder but were not met; a file it cannot
  decode raises with the decoder's message.
- One archive per array. Unpacked members are kept up to 64 MiB for the process.
- A class that only the folder name gives (as in the example) is not an array: bind one raw per folder to keep
  it with the crops.

## Example

`examples/zenodo-17153082-iga-ema-monkey-liver-if.yaml`: four raws, one per class folder of the 4-class copy
(grayzone 50, negative 149, positive-strong 85, positive-weak 84 images), each with the canvas of its folder's
largest height and width and `channels: [1]`: the stain is photographed in green, and the red and blue samples
hold only what JPEG chroma subsampling leaves of it (medians of 1), which a crop would show stretched to a
full image.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
