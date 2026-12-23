# txt-xy-outline-fill-zip-image-grid-i1692

Reads the outline that a text file holds for each image of one zip and fills it on that image's grid: a label of
one plane per image (`zyx`, `uint8`), **1 on the pixels whose centre is inside the outline or on it, 0 elsewhere**.

An outline file is headerless text with one point per line, two whole numbers `x y` separated by spaces or tabs
(CRLF or LF line ends): x is the column and y the row of a pixel of the image, rows counted from the top of the
picture. The points are joined in file order, and the last to the first.

```
404 84
403 85
402 85
...
```

It was written for the surface damage set of Zenodo 25238615 (`SD_Dataset.zip`): 97 confocal images
(`SD_Dataset/Images_SD_Dataset/<n>_Einschlag_2Dbild.bmp`, 905 x 1206) and two label sets with one file per image,
`SD_Dataset/Labels_ExtendedDamageArea/<n>_Sensofar_Konturdata_LabelStudio.txt` and
`SD_Dataset/Labels_RingDamageArea/<n>_Sensofar_Konturdata_LabelStudio.txt`. No other snippet reads them: the
text readers mark `class x y` points and fill nothing, and the outline readers take CSV rows, JSON or XML.

The raw is read by another snippet (`png-bmp-zip-mat5-control-points-krokicki-245` reads the 32 bit BMPs). This
one reads no image pixel: only the first image's header at open, for the grid.

## Params

- **URL.** One url: the zip, and nothing inside it (a `::` part raises). The patterns go in params.
- **`images`** (needed always): `fnmatch` pattern over the zip's member names (`*` also crosses `/`) that chooses
  the images the outlines were drawn on, e.g. `SD_Dataset/Images_SD_Dataset/*.bmp`. **Give the pattern of the raw
  the label pairs with.** Each match is one z plane, in the order of the member names sorted **as strings**
  (`100_`, `10_`, `11_`, ..., `9_`), which is the order a raw reader that sorts the same members has. Each must be
  a PNG or a BMP by its first bytes.
- **`outlines`** (needed always): pattern that chooses the text files of one label set, e.g.
  `SD_Dataset/Labels_RingDamageArea/*.txt`.
- **`origin`**: what the coordinates count the first pixel as, 0 or 1. Leave it out first; see below.

Without `images` or `outlines`, or when one matches nothing, open fails and lists the zip's folders with the
number of files of each extension, which is what the patterns are written from.

**Pairing.** An image and an outline file belong together when their file names begin with the same whole number
(`10_Einschlag_2Dbild.bmp`, `10_Sensofar_Konturdata_LabelStudio.txt`; the record's README: "The first number
before the '_' corresponds to the image number and the associated label-id"). Every image must have one file and
every file an image; a name without a leading number, two files with the same number, an image without a file and
a file without an image all fail open, naming the files. Plane k is therefore the outline of the k-th image.

## What the files do not say, and how it is settled

**What the coordinates count from.** Decided over all files of the set, at open:

- a coordinate 0 somewhere: the first pixel is 0 (pixel indices);
- an x equal to the image's width or a y equal to its height somewhere: the first pixel is 1, and 1 is taken off;
- neither: the files cannot tell (the two readings differ by one pixel), open fails with the ranges of x and y
  beside the image's size, and the binding sets `origin` with its reason;
- both, or a point past the width or height: the points are not pixels of these images, and open fails with the
  same ranges. Where exchanging x and y would make every point fit, the error says so (`row column` files are
  not read).

An `origin` that contradicts the files fails too. For Zenodo 25238615: the extended set has x = 0 in two files
(images 11 and 59) and opens without `origin`; the ring set has x from 1 to 1194 and y from 10 to 904, shows
neither, and is bound with `origin: 0`, as the extended set of the same images and the record's downscaled copies
of both sets (24 sets, which reach 0 and size - 1 on both axes and never the size).

**Which way y counts** cannot be seen in the numbers. It is from the top of the picture: drawn over images 10, 11
and 65 as the raw reader presents them, the outlines follow the crater rim and the spalled shell; mirrored in y
they do not. (The BMPs store their bottom row first, which the raw reader turns; that is storage, not the picture.)

**Whether a file is one outline.** A file has no separator, so several outlines written one after the other would
look like one list. Each file is classed by the steps between its successive points, the step from the last point
to the first included:

- **traced**: every step goes to a neighbouring pixel (at most 1 in x and in y). The file is one closed chain of
  pixels: there is no place in it where a second outline could begin. All 97 extended files are this kind (552 to
  2894 points), and all files of the downscaled copies.
- **drawn**: fewer than half of the steps go to a neighbouring pixel. The points are the corners of one polygon,
  closed by a straight edge from the last corner to the first. All 97 ring files are this kind: 40 to 158 corners,
  3 to 242 pixels apart, the closing edge 13 to 43 pixels long, like the others.
- a file in which at least half of the steps go to a neighbouring pixel and some do not is **refused**, with the
  lines of its breaks: a trace with breaks is several outlines, or one that is not closed, or one with its
  straight runs left out, and the file does not say which.

Either kind must go round its inside once: at open, the number of times the path goes round each pixel centre off
the path is computed over the outline's box, and a file with a pixel the path goes round twice, or the other way
(a path that crosses itself or lies over itself), is refused, naming the pixel. A path that passes over the same
pixels twice, there and back (a spur one pixel wide, in 5 extended files), encloses nothing there and is read. An
enclosed part that the path goes round zero times is left empty.

What this cannot show for a drawn file: two areas lying side by side, each drawn the same way round and written
one after the other, are a valid polygon with a thin bridge between them. For the ring set this was looked at
otherwise: no two edges of any of the 97 polygons cross (tested pair by pair), the polygons drawn over images
10, 11 and 65 are the one crater rim (the longest step, 242 pixels in image 65, is a straight edge of it), and the
record's own reduced labels agree, below.

**Whether the outline's own pixels belong to the area.** They do here: a pixel is 1 when its centre is inside the
path or exactly on it. For a traced file those are the listed pixels and what they enclose. The record's
downscaled copies say the same of their makers' reading: the full-size fills reduced to the grid of a copy (a
pixel on when at least half of it is filled) match the copy's own outlines filled this way with a median IoU of
0.99 for both sets at 190 x 253 (minimum 0.97), 0.97 at 43 x 58 and 0.95 at 17 x 23; filled without the outline's
pixels the same comparison gives 0.96, 0.82 to 0.83 and 0.59 to 0.62.

## What is read, and when

- **At open:** the zip's directory, the first 54 bytes of the first image (a PNG's IHDR or a BMP's
  BITMAPINFOHEADER; the height and width only, whatever the pixels are), and every outline file of the set. They
  are small (here 1.5 MB of text for the 97 extended files, 0.36 MB deflated, and 74 KB for the ring files, all
  in the last MiB of the zip), and reading them all lets every refusal above come from open. An empty file is an
  image without an outline: an empty plane.
- **At read:** the outline is filled for the rows and columns asked for, in whole numbers (an edge counts for the
  rows from its upper end up to, not including, its lower end, on the pixels left of where it crosses). Nothing
  is kept between reads. The first time a plane is read, its image's header is read as well and must give the
  first image's size (one 1 MiB block of the zip, which a raw read of the same plane takes anyway); another size
  raises, naming both.
- **Access** is `plane`: an outline is a deflated zip member, inflated whole for any region. The zip is read by
  range; a server without Range raises `NeedsFetch` and the zip is staged whole.
- **Voxel size** is `None`: the text files hold pixels, and the images' headers state no pixel size (the BMPs'
  pixels-per-metre fields are 0). The record's README gives 0.21 um per pixel.

## Known limits

- One zip per array; images and outlines in the same zip, one outline file per image and per label set.
- Whole, unsigned numbers only: a header line, an empty line between points, other separators, further columns
  and fractional coordinates fail open with the line.
- One area per image, 0 and 1. Two label sets of the same images are two arrays (here the ring area lies within
  the extended area, so they overlap).
- A traced outline whose straight runs were left out (corners only on straight parts, pixel steps on curves) is
  refused when at least half of its steps are pixel steps, although it is one polygon.
- All images of an array have one size; nothing is padded or resampled.
- Pairing is by the leading number of the file names only.

## Other sets of the record

`SD_Dataset_scaled.zip` (11 levels, `SD_Dataset_scaled/<NN>_<PPI>PPI_Images/*.png` with
`<NN>_<PPI>PPI_Label_ExtendedDamageArea/*.txt` and `..._Label_RingDamageArea/*.txt`) and `SD_RC_Dataset.zip`
(`SD_RC_Dataset/Images_SD_RC_Dataset/*.png` with `Labels_ExtendedDamageArea/` and `Labels_RingDamageArea/`) hold
the same 97 images reduced to 17 x 23 up to 190 x 253 pixels, with outline files of the same format. All 24 of
their label sets open and read through this snippet without `origin`, every file traced. The example binding
leaves them out: they are copies of the full-size images.
