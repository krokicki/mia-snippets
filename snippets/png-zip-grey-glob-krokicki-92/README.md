# png-zip-grey-glob-krokicki-92

Reads a set of grey PNG pictures (images or masks) as one `zyx` array, one file per z plane, whatever PNG colour
type each file was saved with. It is for folders whose files are the same kind of grey picture but went through
different programs, so that plain grey files, grey files with an alpha sample, and RGB or RGBA files with three
equal samples sit side by side.

Why it exists: the other PNG stack readers take the first file's layout for the whole array. In
`mostwiedzy-segsperm-sperm-segmentation` the training masks `0.png` to `361.png` are plain grey and `362.png` to
`431.png` grey with alpha; the test images are grey with alpha, one test mask is RGBA and the GT1 tail masks are
RGB. Read as stored, the alpha became a second channel (`zcyx`, 2 or 3 channels) and a later file of another
colour type raised. `smoke` did not see it, because it reads plane 0 only.

## What a file becomes

| PNG colour type | plane |
|---|---|
| 0, grey | the stored values |
| 4, grey with alpha | the grey sample; the alpha must be opaque on every pixel, or `alpha: ignore` |
| 2, RGB | the value the three samples share; samples that differ raise, or `rgb: red`, `green` or `blue` |
| 6, RGB with alpha | both rules |

8 bit files give `uint8`, 16 bit files `uint16`. Values are never scaled, mixed or thresholded: every pixel of a
plane is a sample the file stores. A grey or RGB file that names a transparent colour (a `tRNS` chunk) is
treated as a file with alpha: the pixels of that colour are the ones that are not opaque.

Every file must have the height, width and bit depth of the first. `open_array` expands the urls and reads the
first file's PNG header, nothing else; a file that differs, has a pixel that is not opaque or has RGB samples
that differ raises at `read` of its plane. The error names the file, says what it holds (its size; how many
pixels are not opaque, their alpha range and the values under them; on how many pixels R, G and B differ and
the first of them) and names the params that read it or leave it out.

- **URLs.** Each url is a zip member glob `<zip url>::<pattern>`, a zip member `<zip url>::<member>`, a glob
  over an HTTP directory index `<dir url>/::<pattern>` or a plain PNG url (`fnmatch` syntax; `*` also crosses
  `/`). A glob is expanded with `io.expand` and sorted by name as strings (`0.png, 1.png, 10.png, 100.png`);
  several urls are concatenated in binding order, and a file named twice raises. A zip glob that matches
  nothing raises with the zip's folders and their file counts. A raw and its label bound with globs over
  sibling folders (`images/*.png`, `GT1_full/*.png`) pair plane for plane when both folders hold the same file
  names; the snippet cannot check that across arrays, so the binding's `reasons` say why they pair.
- **Axes.** Always `zyx`, also for one file (a stack of one plane).
- **Access.** `plane`: one file is one z plane and any region of it costs the file. A stored member or a plain
  url is read by range through `io.open`; a deflated member raises `NeedsFetch` and is staged with `io.fetch`,
  one request for the member. The last decoded file is kept, so the patches of one plane decode it once.
- **Voxel size.** `None`. A PNG's `pHYs` chunk is a print resolution (the example's files say 72, 96 and 300
  dpi), not the microscope's pixel size.

## Params and how they are chosen

No param is needed for files that are fully opaque and grey in every sample; bind without params first. Each
param answers one error of `read`, and the error gives the numbers to judge it by. `smoke` reads one plane, so
read more of them before trusting an array: `harness describe --binding ... --planes N` reads N planes of each
label array, and a crop round reads the planes it draws.

- **`alpha: ignore`**: the alpha sample is left out whatever it holds. Choose it when the error shows that the
  pixels that are not opaque are few and that reading the colour sample under them is right: masks painted in
  an image editor have erased pixels (alpha 0 over a stored 0) and soft brush edges (partial alpha over the
  mask value). Do not choose it when transparency carries the picture, e.g. a mask whose shape is only in the
  alpha over a constant colour; that is not a grey picture and belongs to another reader.
- **`rgb: red | green | blue`**: every RGB or RGBA file's plane is that sample alone. Choose it when the error
  shows a few pixels that are almost grey (the example has one pixel storing 123, 119, 123) and any sample
  serves; say in `reasons` why the choice does not matter. A real colour image is not for this snippet.
- **`skip: [pattern, ...]`**: files left out of what the urls name, by `fnmatch` pattern over the zip member's
  whole name (or a plain file's url), e.g. `['*/196_6615_2.png']`. Choose it for a file of another height and
  width or bit depth than the rest (the error states both sizes), or one that is not a grey picture. A pattern
  that matches no file raises with the first and last names the urls give. The array a skipped file pairs with
  needs the same `skip`, or its planes shift by one.

## Known limits

- Only the first file is looked at when the array is opened. A later file that does not fit shows at `read` of
  its plane, so a binding is safe only once every plane has been read, or the files are known to be alike.
- An array has one height and width. Files of other sizes are left out with `skip`, not padded or cropped;
  `png-zip-canvas-glob-krokicki-73` places images of differing size on a canvas, for grey and RGB files.
- Palette PNGs raise: a pixel there is an index into a colour table, and the file does not say whether the
  index or the colour is the value. 1, 2 and 4 bit grey PNGs raise: the decoder rescales them to 0..255 (a
  4 bit 4 reads as 68), so the stored values would be lost.
- Mixed bit depths raise; 8 and 16 bit files are usually two intensity scales and belong to two arrays.
- Each file is fetched and decoded whole (`imagecodecs`), so this is for tiles, not for large images.
- Over HTTP every deflated member is its own request, made when its plane is first read.
- The PNG library prints a warning to stderr for an RGB file that carries a grey ICC profile (`iCCP: ... Gray
  color space not permitted on RGB PNG`, `bKGD: invalid`); the pixels decode all the same.

## Example

`examples/mostwiedzy-segsperm-sperm-segmentation.yaml`: SegSperm, a 28.7 MB zip of 512x512 greyscale frames of
human sperm from ICSI videos with binary masks. Three raws (`train` 431 planes, `test` 114, `test_small` 23) and
five labels (the whole sperm for each split, head and tail for `test_small`), all `zyx` `uint8`. Every file of
the eight bound folders was decoded while the snippet was written, and every plane of the eight arrays was read
through the snippet and compared with the file's grey sample. What that showed, and the binding answers:

- 33 mask files have 1 to 45 pixels that are not opaque, 25 of them in the bound folders (`alpha: ignore` on
  the four grey-with-alpha label arrays; the images are opaque throughout);
- `test/GT1_full/199_1003_1.png` is RGBA with one pixel that is not grey (`rgb: red`);
- five test images and their masks are 486 to 510 pixels high instead of 512 (`skip`, on the raw and its
  label);
- the mask `train/GT1_full/429.png` holds a strip of 1403 pixels of 3 and 4 that is not sperm, which binary
  encoding would mark (`skip`, on the raw and its label);
- mask values are 255, or 244 in 51 training masks, plus a few stray nonzero pixels listed in the binding's
  `reasons`; the snippet returns them as stored and the binding's `binary` type reads nonzero as sperm.

The binding's `snippets_commit` is the commit before this snippet's own (a binding cannot name the commit that
adds it); a binding written by the worker names a commit that contains the snippet.
