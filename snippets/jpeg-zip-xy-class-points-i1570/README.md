# jpeg-zip-xy-class-points-i1570

Reads colour JPEG images from one zip, one image per z plane, and the point text files that belong to them,
marked on the images' grid as class ids. Written for Chula RBC-12
(`https://zenodo.org/api/records/5656057/files/Chula-PIC-Lab/Chula-RBC-12-Dataset-v1.1.zip/content`): 706 blood
smear images and, for 591 of them, a file of `x y class` lines, one per marked red blood cell.

It does for JPEGs what `png-zip-xy-class-points-krokicki-85` does for PNGs, and differs from it in three places:
the origin of x and y is a param (`origin`), a points file of 0 bytes chooses no image, and two points of
different classes in one pixel raise instead of the later one being dropped.

## What it reads

```
Chula-RBC-12-Dataset-v1.1.zip
  Chula-PIC-Lab-Chula-RBC-12-Dataset-1750676/Dataset/<n>.jpg    the images: 8 bit colour JPEG, 640x480
  Chula-PIC-Lab-Chula-RBC-12-Dataset-1750676/Label/<n>.txt      the marked cells of image <n>
```

- **The url** is the zip: a plain URL read by range, or `<outer zip>::<inner zip member>`. Exactly one url; it
  takes no glob url. The files inside the zip are chosen by the params.
- **An image** is an 8 bit JPEG of three components. The array is `zcyx` uint8, c being red, green, blue as
  libjpeg decodes them (`imagecodecs.jpeg_decode`). A grey, CMYK or 12 bit JPEG, a file that is not a JPEG, and a
  JPEG whose Exif orientation is not 1 (the points files would not say which way up their x and y are) raise at
  open.
- **A points file** is headerless text, one line per point: `x y class`, three whole numbers separated by spaces
  (`594 95 0`). x is the pixel column and y the pixel row of the image; class is a class id from 0. Blank lines
  are passed over; any other line raises at open, with the file and the line.
- **A points file belongs to the image of the same file name**, without folders and extension: `Label/12.txt` to
  `Dataset/12.jpg`.
- **The label** (`params.points`) is `zyx` uint8 on the planes of the raw: 0 where there is no point and
  **class id + 1** at a point's pixel `[y - origin, x - origin]`, so class 0 is 1 and is not lost in the
  background. With the twelve classes of Chula RBC-12 the values are 1 normal cell to 12 hypochromia. Bind it as
  `segmentation_type: semantic`.

`open_array` reads the zip's directory, the JPEG frame header of every image that `images` and `tiles` choose and,
for a label, its points files. `read` inflates and decodes the image of each plane it is asked for (`access` is
`plane`); a label plane is painted from the points held in memory.

## Which images an array holds

Only some of the images have a points file, and an array has one shape, so:

1. `images` matches the images.
2. `tiles` keeps the images whose name a file under that pattern has. It is a pattern over the points files, and
   only the zip's directory is used: their names and sizes. **A file of 0 bytes keeps no image** (below).
   Without `tiles` every image is kept.
3. `size` keeps the images of one height and width.

The planes are the images that are left, in the order of their member names sorted as strings (`10.jpg` before
`2.jpg`). **A label takes its raw's `images`, `tiles`, `size` and `count`** and adds `points`, `classes`, `origin`
and perhaps `radius`, so both hold the same images in the same order. `points` then names the files that are
read, exactly one per image.

**Empty points files.** `Label/53.txt` and `Label/56.txt` are 0 bytes, and `Dataset/53.jpg` and `Dataset/56.jpg`
each show some 35 cells. An empty file here is an image that nobody marked, not an image without cells, and a
label plane of zeros would say the second. So `tiles` passes over empty files, in the raw and in the label alike,
and the array has 589 planes, not 591. A points file that holds no point and is not 0 bytes (blank lines only)
raises at the open of the label, since `tiles` cannot see it.

## Params and how each is chosen

None needs `harness describe`: every one is chosen from `harness list <zip url>` or from the error this snippet
raises at open (`harness smoke` shows it).

| param | chosen from |
|---|---|
| `images` | The folder of the images in the zip's listing, e.g. `Chula-PIC-Lab-Chula-RBC-12-Dataset-1750676/Dataset/*.jpg`. Without it, or when it matches nothing, the error lists the zip's folders with the number of files of each extension. It must match one folder and one extension: two images of one name raise. |
| `tiles` | The folder of the points files whose images are wanted, e.g. `.../Label/*.txt`. A file it matches that has no image raises (`Label/*` also matches `Label/.DS_Store`). |
| `size` | `[height, width]`. Leave it out first: when the images chosen by name are of several sizes, the error lists each size, the number of images of it and the first, e.g. `2 of 48x64 (size: [48, 64], the first is i/1.jpg); 1 of 32x40 (...)`. One binding entry per size. Chula RBC-12 needs none: all its images are 480x640. |
| `count` | The number of planes smoke reports for the array, stated so that a changed zip is noticed. A wrong one raises with the number of files each pattern matches and the names of the empty points files: `params.count is 591, but ... choose 589 images: params.images ... matches 706 images, params.tiles ... 591 files, of which 2 are empty (0 bytes) and choose no image: 53.txt, 56.txt`. |
| `points` | Label only, and what makes the array a label: the pattern of the points files to read, here the pattern of `tiles`. Every image of the array needs exactly one. An image without one raises (the images must then be chosen with `tiles`, in the raw too); an image with several raises and lists the folders the pattern matches. |
| `classes` | Needed with `points`: the class names in id order. The files hold ids only, so the names come from the dataset's description (the zip's `README.md` lists 0 Normal cell to 11 Hypochromia). A list shorter than the ids in the files raises and states every id with its number of points. |
| `origin` | Needed with `points`: 0 when the files count pixels from 0, 1 when from 1. Leave it out first: the error states the ranges and what each choice costs, e.g. `over the 21054 points of the 589 files x runs from 0 to 637 and y from 1 to 474, on images 640 wide and 480 high; counted from 0 (origin: 0) 0 points lie outside their image, counted from 1 (origin: 1) 2`. An x or y of 0 rules out 1; an x equal to the width or a y equal to the height rules out 0; when neither occurs the files cannot tell and the dataset's description has to. A point outside its image with the origin given raises; nothing is clipped. |
| `radius` | Optional, label only; 0 by default: a point marks its one pixel. With `radius: r` every pixel within r pixels of it is marked, a pixel in reach of several points taking the nearest (the earlier line of two equally near). It is a mark size the binding chooses, not the size of a cell: the files state positions only. |

## What was checked on Chula RBC-12

The zip was downloaded and its members compared with what the snippet returns through the harness's loader and
`io` (a local range server), and the example binding was run through `harness smoke` and `harness crop` against
Zenodo.

- Every plane of the raw equals its member decoded separately (589 images), and every plane of the label equals
  a plane painted from its file line by line: 21,054 lines, 21,054 marked pixels (6,330 normal cell, 689
  macrocyte, 461 microcyte, 3,449 spherocyte, 2,753 target cell, 1,996 stomatocyte, 2,140 ovalocyte, 307
  teardrop, 785 burr cell, 897 schistocyte, 184 uncategorised, 1,063 hypochromia).
- All 706 images are baseline JPEGs (SOF0) of 8 bit, three components, 640 wide and 480 high, JFIF without Exif.
- All 21,054 lines of the points files are three whole numbers separated by single spaces; class ids are 0 to 11; no two
  lines of a file name one pixel. 115 images have no points file, 2 an empty one.
- **Origin 0.** x runs from 0 to 637 and y from 1 to 474. Two points have x = 0 (`Label/324.txt` line 2 is one),
  so the files do not count from 1. Nothing else in the files or the zip's README says it.
- **x is the column and y the row.** x exceeds 480, so it cannot be a row of these images. At the points read
  this way the images are darker than their mean by 0.67 standard deviations (averaged over the files; a cell's
  centre is paler than its rim, and 8 pixels to any side it is 0.87 to 0.94), and with either axis mirrored by
  0.00 to 0.02. Overlays of `1.jpg` and `343.jpg` show each point inside a cell.

## Limits

- **The points mark only some of the cells.** A file holds 2 to 139 points, 20 in the median; 64 of the 589
  files hold fewer than five. `Label/1.txt` marks nearly every cell of its image (117 points); `Label/343.txt`
  marks 2 of about a hundred. So 0 in the label is "not marked", never "no cell", and the label is not a count
  of the cells of an image. This is in the files, and nothing in them says which images were marked completely.
- A label says where a point is, not what a cell covers: a plane is nearly all 0, and a point lies somewhere
  inside its cell, not at a measured centre.
- **Voxel size is `None`.** The JPEGs state no pixel size (JFIF density 1:1 without a unit). Some images carry a
  scale bar drawn into their pixels: 133 of the 589 have a green bar near row 440, from column 496 to 599 or 600
  in 128 of them, and in the two such images that were looked at (`53.jpg` and `56.jpg`) its text reads 20.00 µm.
  That would be about 190 nm per pixel; it is a drawing, not a statement of the file, and the snippet does not
  read it.
- The scale bars, their text and a yellow arrow that some images carry are pixels of the raw as stored. Nothing
  is masked.
- One zip per array, read by range: its directory, the points files (they lie together at its end) and the
  frame header of every chosen image. The images fill the zip, so open reads all of it: a smoke of the example
  binding fetches 58 MB (the whole zip) in about a minute.
- JPEG is lossy and decoders differ in the last bit: the values are those of libjpeg-turbo as `imagecodecs`
  builds it. Progressive, grey, CMYK and 12 bit JPEGs were not met; the last three raise, and a progressive one
  is passed to the decoder untested.
- Points with fractions and tables with a header or other separators are not read.
