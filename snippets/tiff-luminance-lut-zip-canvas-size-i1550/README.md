# tiff-luminance-lut-zip-canvas-size-i1550

Reads a set of single-plane TIFFs that are **not of one kind** and **not of one size**, members of a zip, as one
array: one image per z plane. The kinds it reads together:

- 8-bit grey and 16-bit grey (PhotometricInterpretation MINISBLACK, with or without a ColorMap tag beside it),
- **palette** files (PhotometricInterpretation PALETTE): what ImageJ writes when an 8-bit image is saved while it
  is shown in a LUT.

It extends `tiff-colour-lut-zip-canvas-ids-i1169` and supersedes nothing. That one reads a palette image only
when no channel of its colormap falls, which stops at the perceptual display LUTs (inferno, plasma, viridis,
magma: blue falls while the colour gets brighter), and it has one shape for a set of several sizes, the canvas.
Here the rule for a palette image is the luminance of the colormap, the binding can say what a palette file's
indices are (`palette`), and a set of several sizes can be read as one array per size (`size`).

## What a palette file's values are

The stored indices, unchanged. **No colormap is ever applied.** The colormap only decides whether the file is
read:

- **Without `palette`.** A palette file is read when its colormap is a *rising display LUT*: the luminance of its
  entries never falls as the index rises, and the last entry is brighter than the first. A larger index is then
  never shown darker, so the indices are the intensities and the colormap is a display setting. The luminance is
  the relative luminance of the entry as an sRGB colour (CIE Y: each channel made linear, then 0.2126 R + 0.7152
  G + 0.0722 B), the quantity lightness is a rising function of. A colormap in which no channel falls and one
  rises passes (a ramp of one hue, a grey ramp, a ramp that starts a few indices late), and so does a perceptual
  LUT in which single channels fall. A colormap whose luminance falls somewhere (a label LUT, an inverting LUT,
  spectrum) is refused, because such indices need not be intensities.
- **`palette: intensities`.** The binding states that the array is an intensity image saved while shown in a
  display LUT, and a palette file is read whatever its colormap. It is for a LUT whose luminance does not rise
  all the way (ImageJ's Fire and the like); `reasons` gives the evidence, e.g. the ImageJ `Info` of the file
  (`PixelType = uint8`, `IsRGB = false`) or the record.
- **`palette: ids`.** The binding states that the stored values are label values, 0 the background, as the record
  says of the array. A palette file is read whatever its colormap: a LUT of many colours, or an inverting grey
  LUT, is how a mask is shown, and its colours carry nothing.

`intensities` and `ids` read the same bytes the same way; they differ in what the binding states. A ColorMap
beside MINISBLACK is not looked at: the samples are grey values by the file's own word.

## One shape for files of several sizes

- **Without `size`: a canvas.** The array holds every matched file and every plane is a canvas (the largest
  height, the largest width of the set). An image's pixels sit unchanged in the centre of its plane, at row
  `(height - h) // 2` and column `(width - w) // 2`; the rest of the plane is 0. **That adds pixels the files do
  not hold.**
- **With `size: [height, width]`: one array per size.** The array holds the matched files whose header states
  exactly this size, in key order, and each plane is the file's own pixels. Nothing is added. A set of three
  sizes is three raws, each with its labels, all with the same `glob` and `key` and their own `size`.

## What open checks, and what its error says

Open reads the header of every file `glob` matches (with `size` too: the size is in the header). No pixel is
decoded. Every file it does not read is named in **one** error, grouped by reason, and the error ends with the
whole set: its kinds, its sizes with the number of files of each, and every distinct colormap of its palette
files in words (the first and last entries, each channel's course, the luminance's course):

```
21 of the 21 files of https://zenodo.org/records/19828297/files/training_dataset.zip are not read. [21:
training_dataset/original_masks/A14-tile02_ignore.tiff, ...] a palette TIFF whose colormap does not show a larger
index brighter all the way, so its indices are not known to be intensities; colormap: 256 entries (r, g, b) of 16
bits, the first (65280, 65280, 65280), (65024, 65024, 65024), (64768, 64768, 64768), the last (0, 0, 0): red falls
at 255 of the 255 steps (first from 65280 at index 0 to 65024 at index 1); ...; the luminance falls at 255 of the
255 steps (...). Without params.palette a palette file is read only when the luminance of its colormap never falls
as the index rises and rises from the first entry to the last. Where these files are label masks whose stored
indices are the label values (0 the background), say so with params.palette 'ids'; where they are intensity images
saved while shown in a display LUT (...), say so with params.palette 'intensities'. ... The files params.glob
'training_dataset/original_masks/*_ignore.tiff' matches: 21 files: 21 uint8 palette; their sizes [height, width]:
[250, 250]: 9 files, the first ...; [300, 300]: 2 files, ...; [500, 500]: 10 files, ...; the colormaps of the
palette files, 1 distinct: [21 files, the first ...] 256 entries ...
```

The same statement of kinds, sizes and colormaps is on the opened array as `kinds`, for a test or a debugging
round that opens it (the harness does not print it), and a `size` no file has raises with it. Also refused, each
with what the file is: a file that is no TIFF (a macOS `._` sidecar), a stack, RGB, inverted grey (MINISWHITE),
signed, 32-bit or float samples. Every matched file must be one this snippet reads, also with `size`.

## URLs and params

- **URLs.** Each url names one zip at a plain URL; the pattern for the images is a param, so that the url is the
  zip (`harness fetch` and `stage` fetch every binding url: one download instead of a request per image). A url
  with a `::` part raises. The images of several zips are one set.
- **`glob`** (required): `fnmatch` pattern over member names (`*` also crosses `/`); every match is one plane. A
  pattern with no match raises with the zip's file counts by folder and extension. Names are matched as the
  zip's directory lists them: a name the zip does not flag as UTF-8 is read as cp437, so a non-ASCII letter lists
  as other characters (the example's Cyrillic `Е16-tile00.tif` as `╨ò16-tile00.tif`). `*` passes them, and so
  does the key: a picture and its masks carry the same characters.
- **`palette`** (optional): `intensities` or `ids`, see above. It changes nothing but which palette files are
  read: grey files, values and dtype are the same whatever it is.
- **`size`** (optional): `[height, width]`, see above.
- **`key`** (optional): a regular expression matched against the whole base name; a file's key is what its
  groups capture. Planes are ordered by key, digit runs comparing as numbers (`tile9` before `tile10`). Without it
  the key is the base name without its extension, which pairs two folders that name an image alike. Two files
  with one key raise, so one array cannot take in two folders that repeat a name.
- **`pictures`** (optional, for masks): the `glob` of the images the masks belong to. Open then also reads the
  images' headers and fails unless masks and images have the same keys and every mask has its image's height
  and width, naming the pairs that differ. The check is made on the whole set, before `size` chooses: the masks
  of one size are then the masks of the images of that size, in the same order. The images may be of any kind
  (RGB too): only their size is read.
- **Axes** `zyx`; z is the order of the keys, not depth. **dtype** `uint16` when any file of the array is 16-bit,
  else `uint8`; values are never rescaled, so an 8-bit file keeps 0..255 beside 16-bit files. **Voxel size**
  `None`: the files of one array need not share a pixel size, and the example's do not (below).
- **Access** `plane`: a member is inflated and its image decoded whole whatever the region; the last plane is
  kept. At open a member that lies within one 1 MiB block of the zip is read whole (by range that is the request
  its first bytes cost); of a longer member the TIFF's tags are looked for in its first 64 KiB (where ImageJ puts
  them) and it is read whole only where they are not there. By range that is one request per member, and a host
  that limits requests answers few a minute (zenodo.org). So a zip is taken whole with `io.fetch` (8 MiB pieces,
  kept in the dataset cache) when that is no more requests than one per matched member, `pictures` included, or
  when those blocks are half of it or more; a large zip of which the images are a small part is read by range.

## Choosing params

No param needs `harness describe`'s format parsers: the snippet says what the zip offers.

- `glob`: the record's path pattern, anchored at the folder; a wrong one raises with the folders to choose from.
- `palette`: from the record, not from the files. `ids` where the record's array is a label (`encoding:
  instance-ids`, class ids, binary); set it on every label, since it changes nothing for grey files. Leave it
  out for raws. A raw that raises for its colormap holds a LUT whose luminance falls: the error gives the
  colormap in words; set `intensities` only where the file or the record says the samples are intensities, and
  never `ids` on an image.
- `size`: bind without it once. Where the set has one size, leave it out. Where it has several, the opened
  array's `kinds`, or the error of a `size` no file has (`size: [1, 1]`), lists them: bind one raw per size, with
  its labels, where the fill of a canvas would be a large part of the planes; leave it out where one canvas is
  wanted.
- `pictures`: give it on every label; an error names the files without a partner or the pairs of unequal size.
- `key`: only when the folders name an image differently; the error names the first base name it fails on.

## Known limits

- The canvas's fill: 0 around each image is not data and cannot be told from data by its value. One large image
  makes every other plane mostly fill; `size` avoids it.
- The colormap alone decides whether an image array without `palette` reads a palette file. Class numbers shown
  in a rising LUT would be read as intensities. A LUT that is rising to the eye but whose luminance dips at a
  step (rounding to 8 bits can do that) is refused, and needs `palette: intensities`.
- With `palette` the stored values are returned as they are, whatever the colormap: a palette file that is a
  colour picture reduced to 256 colours would be read as its meaningless indices. The binding answers for it.
- Label values need not be 1..N or 0/1: the example's cluster masks hold 0 and 2.
- 8- and 16-bit files in one array are on different intensity scales; nothing brings them to one.
- Each image is decoded whole and each plane is held whole in memory.
- One plane per file: no stacks, no RGB, no PNG.
- The example is deflated members of one zip at a plain URL holding uncompressed 8-bit TIFFs: big-endian ImageJ
  palette and grey files and little-endian grey files, every member within one block, the zip taken whole.
  Stored members, members longer than a block, compressed TIFFs, 16-bit grey files, `palette: intensities` on a
  LUT whose luminance falls, the refusals other than a falling luminance, and a mask not of its picture's size
  were exercised on a synthetic zip only; a zip read by range, a 16-bit palette, BigTIFF and a server without
  Range not at all.

## Example

`examples/zenodo-19828297-nephrocyte-slit-diaphragm.yaml`: Zenodo record 19828297, `training_dataset.zip` (43.8
MB, 1,581 deflated members) at `zenodo.org`. The binding reads the 21 tiles of `original_images/` and their 63
masks of `original_masks/` as three raws by size, each with its `_mem`, `_clusters` and `_ignore` labels.

| size | tiles | images | pixel size the files state |
| --- | --- | --- | --- |
| 250 x 250 | 9: E10 (6), PN1 (3) | 6 green ramp, 1 plasma, 2 grey | 29.35 nm (E10), 35.28 nm (PN1) |
| 300 x 300 | 2: A14 | 2 green ramp | 29.50 nm |
| 500 x 500 | 10: A15 (3), E13 (3), Е16 (4) | 3 green ramp, 7 inferno | 29.50 nm (A15), 29.36 nm (E13, Е16) |

The 19 palette images carry three colormaps: a green ramp (11 files), a LUT of the inferno kind (7, first
entries (0, 0, 768), (0, 0, 1024), last (64512, 65024, 41984): red falls at 10 of the 255 steps, green at 3, blue
at 92) and one of the plasma kind (1, `PN1-tile20-4.tif`: red falls at 14 steps, green at 7, blue at 135). The
luminance of all three never falls, so all are read without `palette`. That their stored indices are the
intensities was checked three ways: the ImageJ `Info` of 18 of the 19 (all but `PN1-tile20-4.tif`, which has
none of the microscope's) says `PixelType = uint8`, `IsRGB = false`; `E13-tile00`, `-tile02` and `-tile10` (green
ramp) hold the same stored values, pixel for pixel, as `Е16-tile00`, `-tile02` and `-tile10` (inferno); and the
authors' own `augmented/images_plus30/` copy of each of the 21 tiles, a grey file, is the tile's stored value plus
30, cut off at 255.

The masks: 36 grey little-endian files without ImageJ metadata, and 27 big-endian ImageJ palette files with an
inverting grey LUT (stored 0 shown as grey 255): all 21 `_ignore` masks, and the `_mem` and `_clusters` masks of
the three PN1 tiles. Stored values: `_mem` 0 and 1; `_clusters` 0 and 2 (the zip's
`README.md` says 0/1); `_ignore` 0 and 255, 255 in 3 of the 21 (`A15-tile21`, `Е16-tile01`, `Е16-tile10`).

What a reviewer of the dataset may want to know, and the snippet does not change: the three E13 tiles and three
of the four Е16 tiles are the same pictures with masks that differ (`_mem` of tile00 in 7,080 pixels, of tile10
in 12,004), and the three PN1 tiles, which are different pictures, carry the same `_mem` mask.

Tested:

- `harness smoke` on the example binding: see the pull request for the summary (3 raws, 9 labels, `ok`, no
  warning).
- All 84 planes of the 12 arrays were read through the snippet (the real loader and `io`, the zip from
  zenodo.org) and compared with a decoding of every member that uses neither `tifffile` nor the snippet (IFD and
  strips read by hand): each plane holds its file's stored values, in key order, and label plane k is the mask
  of raw plane k's tile. Region reads (a box, a row, a stepped z range) equal the same part of the whole array.
- Without `size`, the 21 images and the 21 `_ignore` masks open as (21, 500, 500): each plane holds its file in
  the centre and 0 around it. `palette: intensities` on the raws reads the same values as no `palette`.
- The `_ignore` masks bound without `palette` raise the error quoted above; a `size` no file has, a `glob` that
  matches nothing and masks bound without `key` each raise with what the zip offers. `tifffile` logs nothing at
  open or read (the issue reports `TiffTag 50839 invalid value offset` logged on some of these files by
  `tiff-colour-lut-zip-canvas-ids-i1169`, which looks at a member's first 64 KiB; the images' ImageJ `Info` is up
  to 420 KB long).
- A synthetic zip, once with stored and once with deflated members: grey, 16-bit, rising, late-rising, inverting
  and label palettes, a LUT whose luminance dips, big- and little-endian, zlib-compressed, members over 1 MiB
  with and without ImageJ metadata, RGB, a stack, float, a sidecar; the reads on a canvas and by size, and every
  refusal.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
