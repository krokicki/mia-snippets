# tiff-rar5-canvas-csv-boxes-i991

Reads a **RAR 5 archive of image folders**: each folder holds one single-page grey TIFF, a CSV table of the boxes
drawn on it and a text file about it, all three named with the folder's number
(`spine000001/spine_image000001.tif`, `spine_bounding_boxes000001.csv`, `spine_info000001.txt`). It presents

- the **images** as one array, one image per z plane in member name order (`zyx`, the files' dtype), or
- with `tables`, the **boxes** of the same images as instance ids, plane for plane (`zyx`, `uint16`).

The images differ in height and width. An array has one shape, so every plane is a canvas: an image sits
unchanged in the centre of its plane and the rest of the plane is 0. Nothing is cropped or resampled.

It exists because `tiff-rar5-glob-krokicki-133` stacks TIFFs of one shape only (this archive has 30),
`tiff-yolo-boxes-rar5-krokicki-149` pairs a table with the image of the same stem and reads YOLO rows, and
`jpeg-rar5-csv-box-rows-krokicki-213` reads JPEGs and tables that name their image in a column. No dependency on
the allowlist reads RAR and a snippet may not run `unrar`, so the container and its compression are read in
`snippet.py`.

## Params and how to choose them

No param needs `harness describe`: every choice is listed by the snippet's own error.

- **URL.** `urls` holds the one plain URL of the archive. A `<url>::<member>` URL is refused (that is a zip
  member's address).
- **`members`** (needed by every array): an `fnmatch` pattern over the full member names (case-sensitive, `*`
  also crosses `/`) that chooses the TIFF images, e.g. `Labeled_Spines_Tavita/spine*/spine_image*.tif`. Every
  match is one z plane, sorted by member name as strings. **How to choose it:** bind without it, or with any
  pattern. A missing glob, or one that matches nothing, raises with the kinds of member the archive holds, their
  names with every run of digits as one kind, each with its number and its first member:
  `the archive's 5508 members are 1836 like '.../spine000001/spine_bounding_boxes000001.csv', 1836 like
  '.../spine000001/spine_image000001.tif', 1836 like '.../spine000001/spine_info000001.txt'`. A match that is
  not a TIFF raises with its name and first bytes. A box array takes the `members` of the image array it pairs
  with.
- **`canvas`** (needed to read): `[height, width]` of every plane, the same for the images and their boxes.
  **How to choose it:** leave it out once. Open then unpacks every chosen image, reads its size and raises with
  the sizes, how many images have each and the canvas that holds them all:
  `the 1836 images have 30 size(s), height x width: 205 of 128x128, 150 of 136x132, ... and 18 more sizes, so
  the canvas that holds them all is [244, 212]`. With a canvas given only the first image is unpacked at open;
  an image larger than the canvas raises when it is read, naming the file.
- **`tables`** (label form): an `fnmatch` pattern that chooses the CSV box tables,
  e.g. `Labeled_Spines_Tavita/spine*/spine_bounding_boxes*.csv`. The array is then the boxes, on the planes of
  the images that `members` chooses. **How to choose it:** from the kinds of member the error above lists. The
  tables and the images must pair one to one by `key`; open raises with the number and the first keys of the
  images without a table and of the tables without an image, so a glob over other folders than `members`' is
  seen.
- **`info`** (optional, either form): an `fnmatch` pattern that chooses the text files which state each image's
  scale, e.g. `Labeled_Spines_Tavita/spine*/spine_info*.txt`. `voxel_size_nm` is then `1000 / <px per um>` for y
  and x. **How to choose it:** give it when the archive has such files and the array should state a voxel size.
  Open reads the text file of every chosen image; when they state several scales it raises with each scale and
  the number of images that state it (an array has one voxel size), and a file that states none raises with how
  it starts.
- **`key`** (optional, only with `tables` or `info`): a regular expression searched in each member's full name;
  what its one group matches (the whole match without a group) is the member's key, and a table or text file
  belongs to the image with the same key. Default `(\d+)\.[^./]*$`: the number that ends the file name before its
  extension, `000001` of `spine_image000001.tif` and of `spine_bounding_boxes000001.csv`. **How to choose it:**
  keep the default when image and table end in the same number. When they share only their folder,
  `([^/]+)/[^/]+$` is the folder's name. A member in which the expression finds nothing, and two images (or two
  tables) with one key, raise at open with their names.

## What the files hold

- **Images.** TIFFs of one page, grey (`MINISBLACK`, one sample per pixel), integer or float, any compression
  tifffile decodes. Anything else (several pages, RGB, a palette, `MINISWHITE`) is refused, naming the file. The
  images of one array have one dtype, the first image's; another raises at read. Values are the stored samples.
- **Placement.** Image k of height h and width w is at rows `(H - h) // 2` to `+ h` and columns `(W - w) // 2`
  to `+ w` of plane k; its boxes are placed the same way. The canvas around it is 0, which is not data.
- **Box tables.** Text without a header, one row `x,y,width,height` per box, four numbers. A line that is not
  four finite numbers with width and height above 0 raises with the file, the line number and the line (so a
  table with a header line, or with another column layout, is not read as something it is not). A table without
  rows, an empty file, is a plane of zeros.
- **Coordinates.** MATLAB's pixel coordinates: x runs along the columns and y down the rows, a whole number is
  the centre of a pixel, the first pixel is 1, and `x, y` is the corner of the box with the smallest
  coordinates. The box covers `[x, x + width)` by `[y, y + height)`, and pixel (row r, column c), counted from
  0, is in it when its centre `(c + 1, r + 1)` is: columns `ceil(x - 1)` to `ceil(x + width - 1) - 1`. See
  "How the convention was checked".
- **Ids.** A box is filled with its 1-based row number in its table, so an id is one box of one image; 0 is
  background. Boxes are filled largest first; of two of one size the later row is on top where they overlap. A
  box is cut at the edge of its image (never painted on the canvas around it); one with no pixel inside its
  image raises. A box thinner than a pixel keeps the pixel its middle lies in.
- **Voxel size.** With `info`: the text files' `Scale:` followed by `<number> px per um`, as nanometres per
  pixel for y and x. Without it `None`. The TIFFs' resolution tags are not read (72 per inch in the files this
  was written for: a print size). z is the order of the files, not a depth, and has no size.
- **Access.** `plane`: a read unpacks the image member of each plane it is asked for (and for boxes the table
  as well, the image for its size), whole, and checks it against the CRC32 of its RAR header. The plane built
  last is kept, and unpacked members are kept up to 64 MiB, so the boxes of a plane do not unpack its image a
  second time.

## How the convention was checked

On figshare-6149207 (1,836 images, 6,928 boxes), from the files themselves:

- Every table has 0 to 7 rows of four numbers and no header; 43 tables are empty files. Every box is
  40.96 x 40.96, and its `x, y` is exactly 20.48 less than a spine centre listed in the image's `spine_info`
  text file (`x = 98, y = 58` and the row `77.52,37.52,40.96,40.96`), row for row in all 6,928: `x, y` is a
  corner, the box is centred on the spine, and the text file's centres add nothing to the boxes.
- x is the column and y the row: every centre lies inside its image that way (x at most 0.985 of the width, y at
  most 0.949 of the height, over 30 sizes that are not square), and the mean of the image around the 6,629
  centres far enough from an edge has a sharp peak; with x and y exchanged it is flat.
- Coordinates count from 1: that peak is at row `y - 1`, column `x - 1` counted from 0, one pixel wide (144
  against 130 for its neighbours and 127 at row `y`, column `x`). The smallest x among the centres is 2, the
  smallest y 6.
- Every text file states `15.36 px per um`, 65.104 nm per pixel.

## The RAR 5 reader

- **Listing.** The signature, then headers with a CRC32 each (checked). Headers that the quick open record at
  the archive's end holds copies of are taken from it; the others are read where they lie, walking the archive
  from header to header. (In the archive this was written for the record holds the TIFFs' headers only, so the
  walk reads the whole 22 MB archive, once.) Directories and service records are passed over.
- **Members.** Stored (method 0) or compressed (methods 1 to 5 of RAR 5.0: LZ77 with Huffman codes and the
  delta, x86 and ARM filters), unpacked whole and checked against the CRC32 of the member's header.
- **Refused**, with the reason: a RAR 4 archive, a volume of a multi-volume archive, encrypted headers; and, for
  a member a glob chooses: encryption, a solid archive, a link, a member without a stored size or CRC32, RAR 7's
  compression version.

## Known limits

- One archive per array. Images, tables and text files are in the same archive.
- Opening without `canvas` unpacks every chosen image (about 20 s for the 1,836 here): a TIFF's directory lies
  behind its pixels, so its size cannot be read from the member's first bytes.
- A plane is mostly canvas where the images differ much in size (here 60% of the array is canvas: 128x128 to
  244x166 and 156x212 on 244x212). The canvas is 0 in the images and in the boxes.
- Boxes overlap where the objects are near each other (on 1,465 of the 1,836 planes here): a pixel has one id,
  that of the later row, so the earlier box is not a whole square there.
- The boxes have no class; a table with a class column is refused, not guessed at.
- The spine centres of the text files are not offered as points: they are the centres of the boxes.
