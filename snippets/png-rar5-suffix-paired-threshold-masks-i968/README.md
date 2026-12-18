# png-rar5-suffix-paired-threshold-masks-i968

Reads PNG images that are members of one **RAR 5 archive** at a plain URL, and the **black and white mask
files that pair with them by file name less a suffix**, each as one array: one file per z plane.

It exists because the catalog's RAR 5 PNG readers do not read such a set. `png-rar5-paired-value-masks-i422`
pairs files of identical names only, wants the mask files of an array to be PNGs of one kind, and reads stored
values, not smoothed edges; `png-rar5-glob-i525` reads images only; `png-rar5-canvas-glob-i495` reads stored
members only. No dependency on the allowlist reads RAR and a snippet may not run `unrar`, so the snippet
carries its own RAR 5 reader, headers and decompression (the one of `png-rar5-paired-value-masks-i422`,
unchanged).

- **URL.** One url: the archive's plain URL. A `<url>::<member>` url is refused (a zip member's address).
- **`members`** (needed by every array): a glob over the full member names (`fnmatch` syntax, case-sensitive,
  `*` also crosses `/`, names may hold spaces), e.g. `EMDS-6/EMDS5-Original/*/*.png`, or one member's full
  name. macOS sidecars (`__MACOSX/...`, `._name`) are left out. Every match must be a PNG.
- **`pair_members`**: the `members` glob of the array this one pairs with. Give the raw its label's glob and the
  label its raw's. The array then holds the members that have a **partner**, in the order of the names that
  pair them (digit runs as numbers), so both arrays have the same planes in the same order.
- **`suffix`, `pair_suffix`**: the name that pairs two files is the file name without folders and extension,
  less the text that the files of one side carry at its end. `suffix` is that text for this array's files,
  `pair_suffix` for the partner's: masks `x-GTM.png` beside images `x.png` are `suffix: "-GTM"` on the label and
  `pair_suffix: "-GTM"` on the raw. A member whose name does not end with its suffix raises. Open also raises
  when
  - a member has no partner: the error names the members without one on both sides. `unpaired: N` then leaves
    this array's N out; each array states its own number, and any other number raises again;
  - two matched files share a name (two folders in one glob);
  - a member's height and width differ from its partner's (open reads both PNG headers).

  Without `pair_members` the array is every matched member in the order of the full names.
- **Raw form** (no `threshold`): the samples as stored, `uint8` or `uint16`. A grey PNG is `zyx`, an RGB PNG
  `zcyx` with c = R, G, B. All members of the array are of one kind.
- **Label form** (`threshold`): the array is `zyx`, `uint8`, a binary mask: **255 where a mask pixel's stored
  value is at least the threshold, 0 elsewhere**. The files of one array may be of several kinds, of one bit
  depth:
  - grey: the pixel's value is its sample;
  - with alpha (grey or RGB): the alpha must be opaque at every pixel and is then left out. A file where it
    is not raises at read with the alpha values it holds: what a transparent mask pixel means no file says;
  - RGB: a pixel is foreground when its three samples are all at least the threshold, background when all are
    below it. A pixel whose samples fall on both sides raises at read, with their number, where they lie and
    what each reading makes of them, unless **`rgb`** names the reading: `mean` (R + G + B at least 3 x
    threshold), `red`, `green` or `blue` (that sample alone). Where the samples agree every reading is the same.
- **`size`**: the images may differ in height and width. `[height, width]` takes the members of that size, each
  plane exactly its file. `canvas` takes members on planes of their largest height and their largest width: a
  file sits unchanged at the **top left** (file pixel (y, x) is plane pixel (y, x)) and the rest of the plane
  is 0, **pixels the files do not hold**. A raw and its label take the same `size`.
- **`fits`, `skip_fitting`** (with `size: canvas`): `fits: [h, w]` keeps only the members no taller than h and
  no wider than w; `skip_fitting: [h, w]` leaves exactly those out. A few arrays then hold every member once,
  each on a canvas near its members' sizes: `fits: [338, 507]`; `fits: [512, 768]` with
  `skip_fitting: [338, 507]`; `skip_fitting: [512, 768]`. One large image no longer sets the canvas for all.
- **`staged`**: `true` takes the archive whole with one `io.fetch`. Default: by range, see *Bytes*.
- **Files.** 8- or 16-bit PNGs, interlaced or not, decoded by libpng (`imagecodecs`). Palette PNGs, samples of
  1, 2 or 4 bits and a transparent colour (tRNS) raise and say what the file is; so does alpha in the raw form.
- **Voxel size** `None` (a PNG's pHYs is a print density; not read).
- **Access** `plane`: a PNG is one deflate stream, decoded whole. The plane decoded last is kept.

## Choosing params

No other tool has to look into the archive (`harness list` and `harness describe` do not read RAR); each error
lists the choices.

- `members`, `pair_members`: leave `members` out and the error lists the archive's folders as ready globs with
  file counts; where there are more than 30 folders, those of one parent are one glob:
  `'EMDS-6/*.md' (1), 'EMDS-6/EMDS5-Ground Truth/*/*.png' (840), 'EMDS-6/EMDS5-Original/*/*.png' (840)`.
- `suffix`, `pair_suffix`: give the two globs. Where members lack a partner and a suffix would pair more, the
  error says so: `Every file name of params.members ends with '-GTM': with params.suffix '-GTM', 840 members
  would have a partner`.
- `unpaired`: if members still lack a partner the error names them and the number to give.
- `size`, `fits`, `skip_fitting`: where the sizes differ and `size` is left out, the error lists every size
  with its file count and first files, the one canvas for all with the share of it that would be fill, and
  bounds that a half, three quarters, 90% and 97% of the members stay within:
  `all 840 on [2592, 2766], 96.5% of that array fill ... fits [338, 507]: 469 members, 34.2% fill; fits [466,
  585]: 600 members, 55.8% fill; fits [555, 768]: 744 members, 63.2% fill; fits [960, 1155]: 810 members, 83.3%
  fill`. Few sizes: one raw (and label) per size, nothing padded. Many sizes: canvases, split at such bounds
  until none is mostly fill; any bounds do, as long as each array's `skip_fitting` is the `fits` of the one
  before it.
- `threshold`, `rgb`: give `threshold: 0` once. Open then decodes every chosen mask and raises with what they
  hold: the kinds with file counts; in how many RGB files the three samples are equal everywhere, and which
  files hold pixels where they differ; whether every alpha is opaque, or the values it holds; how many pixels
  are 0, the largest value and in between (by quarter of the range, and in how many files); and how many RGB
  pixels have samples on both sides of a threshold at a quarter, half and three quarters of the range. Black
  and white with a few percent between is a smoothed mask: the half (128). If RGB pixels straddle the
  threshold, give `rgb` (`mean` unless the dataset says which sample carries the mask). Many values spread
  evenly, or colours throughout, are not a black and white mask: this snippet is then the wrong reader.
- `staged`: `true` where reading by range comes to most of the archive (see *Bytes*).

## Bytes

By range (`io.open`, 1 MiB blocks), open reads the archive's headers and the PNG header of every member and
partner; `read` the members of the planes asked for. Headers come from the quick open record at the archive's
end in one read where it has them all, else from where they lie. A PNG header is 33 bytes of a stored member,
but of a compressed member it costs the packed bytes, so where many members are compressed, open reads much of
the archive in many requests. `staged: true` is then one request of the archive's size, shared by the arrays
of a job. A host without Range raises `NeedsFetch` and the archive is staged whole as well. `threshold: 0`
reads every chosen mask.

## What the fill means (`size: canvas` only)

- The 0 beyond an image is not data and cannot be told from data by its value. A plane's image extent is its
  file's height and width; the plane does not carry it. In the label the fill is 0, background.
- The harness draws crops anywhere on the canvas. A crop at the right or bottom edge of an image shows the
  image's edge with 0 beyond it (as do crops of images smaller than the crop); a crop wholly in the fill is
  constant and the harness's content filter drops it.

## The RAR 5 reader

As in `png-rar5-paired-value-masks-i422`: the signature and the headers with their CRC-32 (main, file, service,
end; from the quick open record's copies where it has them); stored members read where they lie; compressed
members (methods 1 to 5, compression version 0) unpacked by an implementation of RAR 5's LZ77 with Huffman
codes and its delta, x86 and ARM filters, block by block (open unpacks a member as far as its PNG header);
every member read to its end is compared with the CRC-32 of its header. Refused with the reason: RAR 4,
multi-volume, encrypted headers, and for a chosen member solid packing, encryption, compression version 1,
links, a missing CRC-32.

## Known limits

- The fill, above. Canvas placement is top left only.
- The key that pairs two files is the file name without folders and extension, less one fixed suffix per
  side; no prefix, no other renaming, and one archive holds both folders.
- The label form makes one binary mask: no class values, no colour-coded masks, no palette indices, no
  instance ids from connected components. The foreground is 255.
- Alpha and RGB pixels that straddle the threshold are checked per plane at read, not at open: a binding
  written without `threshold: 0` first can open and fail later at such a file.
- Each image is decoded whole; a plane and its member's bytes are in memory. The unpacker is pure Python.
- Tested on real data: one archive, not solid, 8-bit PNGs that are not interlaced, grey, RGB and one grey
  with alpha, 805 members stored and 875 compressed with method 3. `unpaired`, `size: [height, width]`,
  16-bit files, RGB with alpha, an alpha that is not opaque, `red`/`green`/`blue`, a palette PNG, a RAR 4 and a
  cut archive and reading without `staged` were exercised on synthetic RAR 5 archives of stored members.

## Example

`examples/figshare-17125025-emds-6-microorganisms.yaml`: EMDS-6 (figshare 17125025), light microscopy images
of environmental microorganisms of 21 classes with a ground truth mask each. One archive `EMDS-6.rar`, RAR 5,
not solid, 206,388,415 bytes, 1,681 files: 840 `EMDS5-Original/NN/EMDS5-gNN-MM.png`, 840
`EMDS5-Ground Truth/NN/EMDS5-gNN-MM-GTM.png` and a README.

- **Images**: 8-bit RGB, 486 different sizes, heights 61 to 2592 and widths 76 to 2766. Bound as four raws by
  size, `zcyx uint8`: (469, 3, 338, 507) 34.2% fill, (269, 3, 512, 768) 41.4%, (76, 3, 1024, 1280) 61.0% and
  (26, 3, 2592, 2766) 68.2%; one canvas for all would be 96.5% fill.
- **Masks**: 424 8-bit RGB, 415 8-bit grey and 1 8-bit grey with alpha, each of its image's size (all 840
  checked at open). 81.86% of the pixels are 0, 16.91% are 255 and 1.22% lie between, in 796 files: smoothed
  edges. The alpha of the one file with alpha is 255 at every pixel. In 414 of the RGB masks R = G = B at
  every pixel; in 10 some pixels differ (247,980 px), because the object was painted white over the image and
  the image's dark, slightly coloured background left in place of black (8 files), or by a few grey levels
  (2 files). 600 of those pixels straddle 128. Bound with `threshold: 128`, `rgb: mean`.

Tested from a downloaded copy of the archive, all 840 planes of the four raws and the four labels: each plane
equals its member decoded apart from the snippet's array code (libpng, then numpy: grey sample or mean of R,
G, B at least 128) and placed at the top left of zeros; regions (`c`, `y`, `x` slices) equal the whole planes.
Every member unpacks to the CRC-32 of its RAR header.

`harness smoke` on the binding, from ndownloader.figshare.com (which redirects to Cloudflare R2): ok, raw
shapes `[469, 3, 338, 507]`, `[269, 3, 512, 768]`, `[76, 3, 1024, 1280]`, `[26, 3, 2592, 2766]`, the labels the
same without c, no warnings, 206,388,415 bytes, 18 s. `harness crop --n 8`: 8 crops (12 boxes rejected for
content, 3 for overlap); in the previews the outlines lie on the organisms' edges, spines and flagella.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
