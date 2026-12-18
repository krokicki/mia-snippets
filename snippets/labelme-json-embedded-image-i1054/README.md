# labelme-json-embedded-image-i1054

Reads the images that [LabelMe](https://github.com/wkentaro/labelme) JSON annotation files embed, one
`<stem>.json` per image as the labelme tool saves them with the image stored inside: each file's `imageData`
(the base64 text of an image file) is decoded as the image it is, one file per z plane. It is the raw side of
`labelme-json-polygons-rectangles-i545`, which fills the `shapes[]` of the same files and drops the image; a
dataset that ships LabelMe files and no image files is bound with both over the same urls.

- **URLs.** Each URL is a plain file, a zip member `<zip url>::<member>`, a zip member glob
  `<zip url>::<pattern>` or a glob over an HTTP directory index `<dir url>/::<pattern>` (`fnmatch` syntax; `*`
  also crosses `/`). A glob is expanded with `io.expand` and its files are sorted **by stem** (the url without
  its extension, then the extension), the order `labelme-json-polygons-rectangles-i545` gives the same files
  (the code is the same), so over the same urls plane i of this array and plane i of that label are one file.
  Several URLs are concatenated in binding order. A URL that names a zip and no file inside it raises with what
  the zip holds (files by folder and extension), to write the glob from.
- **The image.** `imageData`, base64-decoded, is a JPEG or a PNG **by its first bytes**. `imagePath`, the file's
  extension and what a README says are not used: the example's archive README says PNG and its files embed
  JPEGs. Read are a JPEG of 8 bits a sample with one component (grey) or three (colour, decoded to R, G, B), and
  a PNG of colour type 0 (grey) or 2 (RGB) with 8 or 16 bits a sample. Anything else raises and says what the
  file holds: a CMYK or 12-bit JPEG, a PNG with a palette, with alpha or of 1, 2 or 4 bits, data that is neither
  format (its first bytes are given), `imageData` that is not base64. A file whose `imageData` is `null` (labelme
  saved without the image) raises naming the file and its `imagePath`: its image is a separate file, read by an
  image snippet.
- **Size.** The embedded image's height x width, from its header. `imageHeight` and `imageWidth` of the file,
  the grid its shapes are drawn on, must be that size, or the file raises with both. A file that states neither
  (old labelme versions) takes the image's size. All files of one array must hold an image of the first file's
  size, grey or colour, and sample type; a file that differs raises at `read`, names itself and says what it and
  the first file are. Files of another kind are bound as another array.
- **Axes.** A colour image's samples are the c axis, R, G, B: `czyx` (`cyx` for a single file). A grey image has
  no c axis: `zyx` (`yx`). c comes first, so the array differs from the label's `zyx` only by c. **dtype** is the
  image's sample type, `uint8` or `uint16` (a 16-bit PNG). **Voxel size:** `None`; a LabelMe file states no pixel
  size, and a JPEG's JFIF density is a print size.
- **`samples`** (optional): which samples of a colour image become the c axis, as distinct letters of `rgb` in
  that order (`rg`, `bgr`); one letter gives planes with no c axis (`zyx`). Default: all three. How it is chosen:
  from what the record says the samples hold. A single stain photographed in colour (a green fluorescence
  micrograph saved as RGB) fills one sample, and the other two hold only what JPEG's chroma coding leaves in
  them; the record's per-sample value ranges show it (`R 0..24, G 0..242, B 0..23`), and then that one letter is
  the array. A colour picture (a stained section, brightfield) keeps the default. Embedded images that are grey
  have no sample axis: `samples` then raises and says so, and is dropped.
- **Access.** `plane`: a LabelMe file has no header to read by range and its image is one compressed picture, so
  any region of a plane costs the whole JSON file and one decode of its image. A stored member or Range-capable
  URL is read through `io.open`, a deflated member (`NeedsFetch`) is staged with `io.fetch`. `open_array` reads
  the first file, base64-decodes its `imageData` and parses the image's header (a JPEG's frame header, a PNG's
  IHDR); it decodes no pixel. `read` decodes the images of the planes it is asked for and returns the region.
  The last decoded image is kept, so the c planes of one file are one decode.

## Known limits

- The whole JSON is loaded and parsed for its `imageData`; `shapes[]` are not read (the label snippet reads them)
  and `imagePath` is used only in the error for a file without an image.
- Checks beyond the first file (size, kind, `null` `imageData`, an image that does not decode) happen at `read`,
  not at `open`: opening every file of a set would fetch all of it.
- No EXIF orientation is applied: the pixels are those of the embedded image file as stored. The example's 187
  images hold no EXIF data. An image embedded with an orientation tag is read unrotated; where that swaps
  height and width, the size check against `imageHeight` x `imageWidth` raises.
- A JPEG is lossy: the values are those the decoder (libjpeg-turbo, through `imagecodecs`) gives for the stored
  file. The originals the files were made from are not in a LabelMe file.
- A PNG that names a transparent colour (`tRNS`) decodes with a sample more than its header says and raises
  at `read`. Palette and alpha PNGs are refused rather than expanded or stripped.
- Only JPEG colour images in deflated zip members were read on real data (the example's 187 files, every plane,
  with the default samples and with `samples: g`). PNG, grey and 16-bit images, a stored member, a plain URL, a
  single file, an HTTP directory glob, files without `imageHeight`/`imageWidth` and the refusals were tested on
  synthetic files only.

## Example

`examples/enseg-enteric-neurons-rat.yaml`: ENSeg, 187 fluorescence micrographs of enteric neurons of the rat
myenteric plexus (Hugging Face `gustavozf/enseg`, one zip of 12.3 MB). The zip holds no image files, only
`<animal>/<n>.json` LabelMe files in the folders 2C, 4C, 5C, 22TW, 23TW and 28TW (every member deflated, 73 to
204 kB each, 41 to 104 kB of the zip), each with a 1384 x 1036 RGB JPEG in `imageData` and one polygon per neuron. Raw is this snippet on
`*/*.json` with `samples: g` (`zyx`, 187 x 1036 x 1384 `uint8`; without `samples` it is `czyx`,
3 x 187 x 1036 x 1384); the label is `labelme-json-polygons-rectangles-i545` on the same glob, instance ids on
the same grid. The pictures are of one green stain: over the 187 files the green sample has a mean of 58.7 of
255 and the red and blue samples 1.6 and 0.9.
