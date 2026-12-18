# png-grey-rgb-palette-zip-canvas-glob-i1098

Reads a set of grey pictures that **differ in height and width** and are stored as **PNGs of mixed kinds**,
members of a zip, as one array: one picture per z plane, `zyx`, `uint8`. It is for sets in which the same grey
picture was saved now as a grey PNG, now as an RGB PNG with three equal samples, now as a palette PNG whose
palette is greys, in one folder set and with nothing in the file names to tell them apart.
`png-zip-canvas-glob-i333` reads the grey files only and raises on the first RGB one;
`png-zip-canvas-glob-krokicki-73` raises on a palette file; the colour readers return three channels. This one
returns one grey plane per file whatever its kind, and refuses a file that is not grey.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas (height,
width). A picture's pixels sit unchanged in the centre of its plane; the rest of the plane is 0. See *What the
fill means*.

- **URLs.** Each URL names one zip that holds pictures: a plain `<zip url>`, or `<outer zip url>::<inner zip
  member>` for a zip nested in another. Several URLs are concatenated in binding order; a zip named twice
  raises. A URL whose `::` part is a pattern raises: the pattern goes in `glob`, so that the URL is the zip (one
  download for `harness fetch` and `stage`, not one request per picture).
- **`glob`** picks the pictures inside each zip: an `fnmatch` pattern over member names (`*` also crosses `/`,
  letters match in their own case), matches sorted by name within a zip, as strings. Only the pattern decides
  what a picture is. A missing pattern, or one with no match, raises and lists the zip's folders with the number
  of files of each extension and a first file of each (the first 20 folders, and how many more there are).
- **Kinds of PNG read**, in any mixture within one array:
  - grey of 8 bits (colour type 0): the samples as stored;
  - RGB of 8 bits (colour type 2): the value that R, G and B share;
  - palette of 1, 2, 4 or 8 bits (colour type 3): each index as the grey of its palette entry, not the index
    (a palette need not be the ramp 0, 1, 2, ...).

  **A pixel whose R, G and B differ raises** at `read`: the file is a colour picture, and this snippet chooses no
  channel and takes no mean. The error names the file, how many of its pixels differ and the first of them with
  its position. Only the pixels are judged: a palette entry that no pixel uses may be any colour. Interlaced
  files are read. Not read, raising with the file's name and what it is: grey of 1, 2, 4 or 16 bits, RGB of 16
  bits, grey or RGB with alpha (colour types 4 and 6), any file with a tRNS chunk (transparency), and files
  that are not PNG.
- **The canvas.** Without `params.canvas`, `open_array` reads the PNG header (IHDR: width, height, bit depth,
  colour type) of every matched file, and the canvas is the largest height and the largest width among them
  (not always those of one file). A file of a kind that is not read raises there, with the number of files of
  each kind. By range this costs the 1 MiB blocks of the zip that hold the matched members: members less than
  1 MiB apart are read in runs of up to 32 MiB, so a glob over a whole zip costs the zip (1.58 GB for the
  example), once per job, and nothing over the network when the zip is in the raw cache. The header does not
  show whether an RGB or palette file is grey, nor a tRNS chunk: those are found when the file is read.
- **`canvas: [height, width]`** (optional) gives the canvas and spares that read: open then reads the zip's
  directory only, and every file is checked when `read` decodes it. A picture of `h x w` occupies rows
  `(height - h) // 2` to `+ h` and columns `(width - w) // 2` to `+ w`; every other pixel is 0. A picture
  taller or wider than a given canvas raises at `read`, naming the file and its size: nothing is ever cropped.
- **Axes.** `zyx`; `z` is there for one picture too. The z axis is a stack of independent pictures in name
  order, not depth.
- **Access.** `plane`: a PNG is decoded whole whatever the region (`imagecodecs.png_decode`). A member's local
  header and bytes are one read of the zip; a deflated member is inflated, and every member's length and CRC
  are checked against the zip's directory. The last plane built is kept. A zip that `io.open` reads by range (a
  plain URL, a stored member of an outer zip) is read that way; a deflated inner zip, or a server that ignores
  Range, is staged whole with `io.fetch` at open. No pixel is decoded at open.
- **dtype.** `uint8`, always. **Voxel size:** `None`. A PNG's only calibration is the pHYs chunk, which is a
  print or screen density where it is present (the example's RGB and palette files say 3779 pixels per metre,
  96 dpi; its grey files have none); the snippet does not read it. Gamma and colour-space chunks (gAMA, sRGB)
  are not applied: the array holds the stored samples.

## What the fill means

- The 0 around a picture is not data. A picture may hold real 0 pixels too, so in general the fill cannot be
  told from data by its value; a picture's extent can be recomputed from its height and width only. (In the
  example no picture pixel is 0: the 2,239,260,405 pixels of its 71,606 files range from 1 to 255, so there
  every 0 is fill.)
- The harness draws crops anywhere on the canvas. A crop therefore shows a picture, or a part of it, with black
  around it, and its intensity stretch includes the fill. A crop that holds no picture pixel is constant and
  the harness's content filter drops it; so is a crop whose picture covers less than 5% of it, which a picture
  of fewer than 3,277 pixels always does in a 256x256 crop.
- A few large pictures make every other plane of the array mostly fill, and most draws then miss. The glob is
  this snippet's only way to divide a set into arrays with tighter canvases, so that helps only where the
  member names tell the sizes apart. The harness draws from several arrays in proportion to their planes times
  the positions of a crop on one, so arrays with large canvases take most of the crops; within one array every
  picture is as likely to be drawn as any other.
- The planes are independent pictures. z is the order of the member names, not depth, and position on the
  canvas says nothing about where a picture lay in the field it was cut from.

## Choosing params

No param needs `harness describe`: the snippet says what the zip offers.

- `glob`: the record's path pattern for the pictures, anchored at their folder. Bound without it, or with a
  pattern that matches nothing, the snippet's error lists the folders of the zip to write it from.
- `canvas`: leave it out, and `harness smoke` reports the array's shape `[n, height, width]` as the snippet
  measured it. To spare later jobs the read of every header, put that height and width in the binding as
  `canvas`, with a reason. A canvas that is too small cannot give a wrong plane, only an error that names the
  first picture read that does not fit; a canvas larger than measured only adds fill.
- Whether the RGB and palette files of a set are grey is not a param: the snippet finds out file by file and
  raises on the first that is not. A set with colour pictures belongs to a colour reader
  (`png-rgba-palette-zip-canvas-glob-i1041`, `png-zip-canvas-glob-krokicki-73`).

## Known limits

- The fill, above. A set whose pictures share one shape belongs to a reader that adds nothing.
- With a given `canvas`, the size and kind of every file are checked at `read`, file by file, not at open.
  Whether an RGB or palette file is grey, and whether a file has a tRNS chunk, is checked at `read` either way.
- An RGB or palette file is decoded to three samples a pixel and compared before one is kept; each picture is
  decoded whole and each plane is a full canvas in memory (`height x width` bytes); reading a z range stacks
  that many canvases.
- Read by range, a picture costs the 1 MiB blocks it lies in (one or two for a small picture); measuring the
  canvas of a glob over the whole zip costs the zip's size.
- A deflated inner zip is fetched whole at open even when one picture is wanted, since its directory is at its
  end.
- No labels and no class: this snippet reads pictures only. A class given by the folder name (the example) is
  not an array; the folder of plane z is that of the z-th matched name, sorted.
- Exercised on synthetic zips over a local range server only (through the harness's loader and `IO`): palettes
  of 1 and 4 bits, a palette that is not the ramp, a coloured palette entry that no pixel uses, interlaced
  files, colour pictures (RGB and palette) and the refused kinds and their errors, tRNS chunks, nested zips
  (stored and deflated), a server without Range, several URLs, and pictures more than 1 MiB apart in a zip. The
  example is 8 bit grey, RGB and palette files without interlacing, 65,226 stored and 6,380 deflated members of
  a zip at a plain URL. A local header whose extra field is longer than 1 KiB more than the directory's takes a
  second read of the zip; that path was not exercised.

## Example

`examples/zenodo-17601020-syke-baltic-ifcb-phytoplankton.yaml`: Zenodo record 17601020
(SYKE-plankton_IFCB_2025), `Syke-plankton_IFCB_2025.zip` (1.58 GB): 71,606 PNG crops of single phytoplankton
cells, chains and filaments from an Imaging FlowCytobot in 152 class folders, each cut to its object, heights 18
to 1023 and widths 56 to 1359 pixels (median 74x168; 2,356 are at least 256 pixels both high and wide). By their PNG
headers 57,744 are grey, 13,362 RGB and 500 palette, all of 8 bits; RGB files occur in 93 folders and under both
instrument tags (3,431 `IFCB114`, 9,931 `IFCB167`), the palette files in 3 folders. Bound as one raw,
`(71606, 1023, 1359)`: the largest height is that of 983 pictures, the first
`Bubble2/D20220326T083839_IFCB114_05402.png` (1023x852), the largest width that of
`Aphanizomenon_flosaquae/D20170506T174339_IFCB114_00112.png` (114x1359). 97.8% of the array is fill.

What was tested:

- From zenodo.org by range requests, with `canvas`: `harness smoke` passes with shape `[71606, 1023, 1359]`
  (13,300,467 bytes, of which the zip's directory is 12.3 MB; 55 s). Read after the grey z=0
  (`Akinete/D20160902T073358_IFCB114_00068.png`, 50x112): z=190
  `Amphidinium-Katodinium/D20230508T161658_IFCB167_01768.png` (RGB, 66x112), z=7189
  `Apocalathium_malmogiense/D20220314T110026_IFCB167_1003.png` (palette, 114x160) and z=7744
  `Bubble2/D20220326T083839_IFCB114_05388.png` (RGB, 961x883), the files the other readers fail on; each plane
  equals a separate decoding of the file at the stated place and is 0 elsewhere. `harness describe --binding`
  read the middle plane z=35803. `harness crop --n 4` made 4 crops (33 boxes rejected for content, 1 for
  overlap; 22.7 MB, 88 s).
- Without `canvas` the snippet measured `[1023, 1359]` from the 71,606 headers: `harness smoke` on the binding
  without `canvas` passes from zenodo.org by range with shape `[71606, 1023, 1359]` (1,576,727,283 bytes, the
  whole zip, 14 min 25 s), and a local copy of the zip gives the same.
- All 71,606 planes were read through the snippet from a local copy of the zip and compared with a separate
  decoding of every member by pypng, which does not use libpng: each plane holds its file's grey values at the
  stated place and 0 elsewhere. In that decoding every pixel of the 13,362 RGB files has three equal samples, so
  they are grey copies, and every palette entry that a pixel of the 500 palette files uses is the grey of its
  own index (entry i is (i, i, i)).
- The fill costs draws: by the pictures' sizes, a 256x256 box drawn on a plane holds enough of its picture to
  pass the content filter in 14% of draws. `harness crop --n 4`, which stops after 40 draws, is expected to make
  all 4 crops for 76% of seeds and `--n 40` all 40 for 94% (the harness's sampler run on the sizes for 300
  seeds; the one real run above took 38 draws).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
