# tiff-colour-lut-zip-canvas-ids-i1169

Reads a set of single-plane TIFFs that **differ in height and width** and are **not of one kind**, members of a
zip, as one array: one image per z plane. The kinds it reads together:

- 8-bit grey and 16-bit grey (PhotometricInterpretation MINISBLACK, with or without a ColorMap tag beside it),
- **palette** files (PhotometricInterpretation PALETTE) whose colormap is a **colour display LUT**: what ImageJ
  writes when an 8-bit image is saved while it is shown in a LUT.

It is for sets that `tiff-grey-lut-zip-canvas-glob-i493` stops at: that one reads a palette file only when its
colormap is grey. Here the images are shown in green, red, blue and magenta, and the masks in a label LUT.

**This snippet adds pixels the files do not hold.** An array has one shape, so every plane is a canvas (the
largest height, the largest width of the set). An image's pixels sit unchanged in the centre of its plane, at row
`(height - h) // 2` and column `(width - w) // 2`; the rest of the plane is 0.

## What a palette file's values are

The stored indices, unchanged. **No colormap is ever applied.** The colormap only decides whether the file is
read, and the binding says which of two readings the array is:

- **An image array** (no `ids`). A palette file is read when its colormap is a *rising display LUT*: none of
  red, green and blue falls as the index rises, and at least one rises. A larger index is then never shown darker
  in any channel, so the indices are the intensities and the LUT is a display setting: a ramp of one hue, a grey
  ramp, a ramp that starts a few indices late. Any other colormap (a channel falls somewhere: a label LUT, an
  inverting LUT, fire, spectrum) is refused, because such indices need not be intensities.
- **A label array** (`ids: true`). A palette file is read whatever its colormap. The binding states that the
  stored values are ids, 0 the background, as the record says of the array; a LUT of many colours is how a label
  image is shown, and its colours carry nothing.

A ColorMap beside MINISBLACK is not looked at: the samples are grey values by the file's own word.

## What open checks, and what its error says

Open reads the header of every matched file. No pixel is decoded. Every file it does not read is named in **one**
error, grouped by reason, so one `harness smoke` shows all that stands in the way and not the first file only.
The error ends with the whole set by kind, and every distinct colormap of its palette files in words with the
number of files and the first file that carry it:

```
15 of the 109 files of https://.../2D_enteric_neuron_Hu_train_test.zip are not read. [1: train/masks/Human_confocal.tif]
a palette TIFF whose colormap is not a rising display LUT, so its indices are not known to be intensities; colormap:
256 entries (r, g, b) of 16 bits, the first (0, 0, 0), (65280, 65280, 0), (65280, 6400, 65280), the last (4352, 25856,
20992): red falls at 137 of the 255 steps (first from 65280 at index 2 to 0 at index 3); green falls at ... [14:
train/masks/Mouse_confocal_18.tif, ...] a palette TIFF ... A palette file is read as intensities only when ...; where
these files are label masks whose stored indices are the ids (0 the background), say so with params.ids true ...
The files params.glob '*/masks/*.tif' matches: 109 files: 94 uint16 grey, 15 uint8 palette; the colormaps of the
palette files, 2 distinct: [1 file, the first train/masks/Human_confocal.tif] 256 entries ... | [14 files, ...] ...
```

The same statement of kinds and colormaps is on the opened array as `kinds`, for a test or a debugging round
that opens it (the harness does not print it). Also refused, each with what the file is: a file that is no TIFF
(a macOS `._` sidecar), a stack, RGB, inverted grey (MINISWHITE), signed, 32-bit or float samples.

## URLs and params

- **URLs.** Each url names one zip at a plain URL; the pattern for the images is a param, so that the url is the
  zip (`harness fetch` and `stage` fetch every binding url: one download instead of a request per image). A url
  with a `::` part raises. The images of several zips are one set.
- **`glob`** (required): `fnmatch` pattern over member names (`*` also crosses `/`); every match is one plane. A
  pattern with no match raises with the zip's file counts by folder and extension.
- **`ids`** (optional, default false): `true` for an array the record calls label ids. See above. It changes
  nothing but which palette files are read: grey files, values and dtype are the same either way.
- **`key`** (optional): a regular expression matched against the whole base name; a file's key is what its
  groups capture. Planes are ordered by key, digit runs comparing as numbers (`confocal_9` before `confocal_10`).
  Without it the key is the base name without its extension, which pairs two folders that name an image alike. Two
  files with one key raise, so one array cannot take in two folders that repeat a name.
- **`pictures`** (optional, for masks): the `glob` of the images the masks belong to. Open then also reads the
  images' headers and fails unless masks and images have the same keys and every mask has its image's height
  and width, naming the pairs that differ. Without it a mask of another size than its image would be centred by
  itself, off its image, and nothing would say so. The images may be of any kind (RGB too): only their size is
  read.
- **Axes** `zyx`; z is the order of the keys, not depth. **dtype** `uint16` when any file is 16-bit, else
  `uint8`; values are never rescaled, so an 8-bit file keeps 0..255 beside 16-bit files. **Voxel size** `None`:
  the files of one array need not share a pixel size (the example's do not).
- **Access** `plane`: a member is inflated and its image decoded whole whatever the region; the last plane is
  kept. At open a TIFF's tags are looked for in the member's first 64 KiB (where ImageJ puts them) and the member
  is read whole only where they are not there. By range that is one request per member (a 1 MiB block of the
  zip), and a host that limits requests answers few a minute: zenodo.org answered 429 to most of them and let 4
  or 5 through a minute in this snippet's test. So a zip is taken whole with `io.fetch` (8 MiB pieces, kept in
  the dataset cache) when that is no more requests than one per matched member, `pictures` included, or when
  those blocks are half of it or more; a large zip of which the images are a small part is read by range.

## Choosing params

No param needs `harness describe`'s format parsers: the snippet says what the zip offers.

- `glob`: the record's path pattern, anchored at the folder; a wrong one raises with the folders to choose from.
- `ids`: from the record, not from the files: `true` where the record's array is a label (`encoding:
  instance-ids`, class ids, binary). Leave it out for raws. Bound without it, a mask folder with palette files
  raises with the error above, which says what to set; an image folder that raises that way holds a LUT that is
  not a rising one, and `ids` is not the answer to it.
- `pictures`: give it on every label; an error names the files without a partner or the pairs of unequal size.
- `key`: only when the folders name an image differently; the error names the first base name it fails on.

## Known limits

- The fill: 0 around each image is not data and cannot be told from data by its value. One large image makes
  every other plane mostly fill; bind folders or name patterns of very different sizes as separate arrays.
- 8- and 16-bit files in one array are on different intensity scales; nothing brings them to one.
- The colormap alone decides whether an image array reads a palette file. Class numbers shown in a rising LUT
  would be read as intensities; an intensity image saved under a LUT that falls somewhere (fire, an inverting
  LUT) is refused although its indices are pixel values.
- With `ids: true` the stored values are returned as they are. They need not be 1..N: the example has masks with
  gaps and one mask whose ids were rescaled to 0..65535.
- Each image is decoded whole and each plane is a full canvas in memory.
- One plane per file: no stacks, no RGB (the example's RGB pictures are read by another snippet), no PNG.
- The example is deflated members of zips at plain URLs holding big-endian uncompressed ImageJ TIFFs with 8-bit
  palettes. Stored members, little-endian and compressed TIFFs, the refusals other than a falling colormap, and
  a mask not of its picture's size were exercised on a synthetic zip only; a 16-bit palette, BigTIFF and a
  server without Range not at all.

## Example

`examples/zenodo-15314214-gut-analysis-toolbox-enteric-neurons.yaml`: Zenodo record 15314214, the Gut Analysis
Toolbox training data, three zips at `zenodo.org`.

| zip | arrays of this snippet | files |
| --- | --- | --- |
| `2D_enteric_neuron_Hu_train_test.zip` (84.7 MB) | train and test images, train and test masks | images: 94 uint16 grey, 8 uint8 grey, 7 uint8 palette; masks: 94 uint16 grey, 15 uint8 palette |
| `2D_neuronal_subtype_train_test_data.zip` (27.9 MB) | train and test images, train and test masks | images: 60 uint16 grey, 11 uint8 palette; masks: 71 uint16 grey |
| `2D_enteric_ganglia_v3_training.zip` (766 MB) | `data/Train/Mask` | 73 uint8 grey, 3 uint8 palette; values 0 and 255 |

The 18 palette images carry five colormaps, all rising: a green ramp (9 files), a red ramp (6), a magenta ramp
(1), a blue ramp (1) and a green ramp that starts one index late (1). The 15 palette masks of the Hu zip carry two
label LUTs (`glasbey_on_dark` in one, another in 14) over ids 0..N, N from 49 to 252; the 3 palette masks of the
ganglia zip carry `glasbey_on_dark` over the values 0 and 255. The ganglia zip's RGB pictures and its Test and
eval_data masks (all grey) are bound to `tiff-png-zip-canvas-mask-values-i721`, which refuses the Train masks for
their 3 palette files.

Tested:

- `harness smoke` on the example binding: see the pull request for the summary (14 arrays, `ok`, no warning).
- All 360 planes of the Hu and subtype arrays and the 76 planes of the ganglia Train masks were read through the
  snippet (the real loader and `io`) and compared with a decoding of every member that uses neither `tifffile`
  nor the snippet (IFD and strips read by hand): each plane holds its file's pixels at the stated place and 0
  elsewhere, palette files' planes hold their stored indices, and planes are in key order. That reads
  `train/images/Human_confocal.tif` and `test/masks/confocal_10.tif` of the Hu zip and
  `test/images/_Calb_confocal.tif` of the subtype zip (all palette), each after a 16-bit file. Four planes of the
  ganglia Train raw (read by the other snippet) are the images of the masks at the same z.
- The Hu masks bound without `ids` raise the error quoted above; the masks bound to the other split's images
  raise with the files that have no partner.
- In the 15 palette masks each stored index is one compact blob: 2,453 ids with a median bounding box of 25 to 40
  pixels a file, and one id whose box spans 654 pixels. `harness describe --binding` on five planes of each of the
  four instance arrays finds one 4-connected component for 425 of 426, 548 of 550, 63 of 64 and 143 of 144 ids.
- A synthetic zip (stored and deflated members; grey, rising and label palettes; a falling and an inverting LUT,
  RGB, a stack, float, a sidecar) for the reads and for every refusal.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
