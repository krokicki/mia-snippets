# png-json-points-yolo-boxes-hf-folders-i1004

Reads a set of PNG tiles that a **Hugging Face dataset repository** holds one file each, with the annotation
files written for them one per tile under the same file name stem in other folders (NEEDL-Bench's layout:
`yolo/images/<split>/<stem>.png`, `keypoint/<split>/out_annotations/<stem>.json`,
`yolo/labels/<split>/<stem>.txt`). One array is

- **the images**: one 8-bit PNG per z plane, decoded with `imagecodecs`; an RGB PNG's samples are c (`zcyx`,
  c = R, G, B), a grey PNG has no c axis (`zyx`); `uint8`; or
- **their class points** (`.json`): one JSON object per image whose keys are class names, each a list of
  `[x, y]` points in pixels of the image,
  `{"pseudothecia": [[419, 241], ...], "stoma": [[470, 312], ...], "Human Annotated": true}`. The pixel that
  holds a point is its class id, the 1-based position of its key in `classes`; every other pixel is 0 (`zyx`,
  `uint16`). A points table, not masks: 0 means no point here; or
- **their YOLO box tables** (`.txt`): rows `class x_center y_center width height`, the four numbers as fractions
  of the image, painted on the image's grid (`zyx`, `uint16`, 0 = background).

Written for two things no catalog snippet does: JSON class points as `[x, y]` pixel lists beside PNG images
(with a key that is no class), and choosing the files of a folder of huggingface.co, which serves no directory
index (`harness list <folder url>/` answers 404), so that no glob url can name them.

## The url is the repository's file list

```
https://huggingface.co/api/datasets/<owner>/<name>/revision/<revision>?expand%5B%5D=siblings
```

This is the Hub's API: one JSON document that names every file of the repository at the revision (`siblings`,
each with its path as `rfilename`), in one request. It is the array's one url, and the files are chosen from it
by the globs `images` and `annotations`. Each chosen path is read from
`<host>/datasets/<owner>/<name>/resolve/<revision>/<path>` (percent-encoded), a request of its own.
`?expand%5B%5D=siblings` (`expand[]=siblings`) limits the answer to the id and the file names, which change only
when the repository's files do; without it the answer also carries download counts, so its size and ETag change
from day to day (it is read all the same).

Plain file urls are taken instead of a file list (the record's sample urls): the images in binding order, and
for a label array the same image urls followed by the annotation files' urls. A url whose name ends `.json` or
`.txt` is an annotation file, any other an image. `images` and `annotations` are refused with them.

## Params and how each is chosen

No param needs `harness describe`: each raises with what the repository or its files hold.

- **`images`** (with a file list, required): a glob over the repository paths that chooses the images
  (`Needl-Bench/yolo/images/train/*.png`; `fnmatch` syntax, case-sensitive, `*` also crosses `/`). The planes
  are the matches sorted by path. Left out, or matching nothing, it raises with the repository's folders and
  their file counts by extension (`Needl-Bench/yolo/images/train/ (2443 .png), ...`), which is the listing
  `harness list` cannot give for this host.
- **`annotations`** (with a file list; makes the array a label): a glob that chooses the annotation files of
  those images, all `.json` or all `.txt`. A label takes the `images` of the raw it pairs with, so z follows
  the images: plane k is the annotation of image k. An annotation file belongs to the image of the same file
  name stem, whatever the folders are called; an image without one, one without an image, and two of one stem
  raise at open and name the files.
- **`classes`**: for point files (required), the class keys of the files in id order; for box tables with
  `boxes: semantic` (required), the class names in class id order from 0. Either way a pixel's value is a
  1-based position in this list. Bound without it, the error says which class keys (with their point counts,
  and the keys that hold no list) or class ids (with their box counts) the array's files hold; it reads every
  file of an array of up to 25, else 25 or fewer evenly spaced ones, and says which.
- **`boxes`** (box tables, required): `instance` fills each box with its 1-based row number in its table (ids
  restart in every plane); `semantic` fills it with its class id + 1.
- **`radius`** (point files; default 0): with radius r every pixel whose centre is within r pixels of a point's
  pixel is marked too, a pixel in reach of several points taking the nearest. The files give positions and no
  sizes, so a disc is a choice of mark, not the object's extent.
- **`count`**: the number of images the array must have (smoke's `shapes` gives it, and so does the error of a
  wrong count), so a changed repository fails at open instead of shifting z.

## What is read, and how

- **Points.** Every key of a file that holds a list is a class; a key that holds anything else
  (`"Human Annotated": true`) says something about the file and is not read. A class key that is not in
  `classes` raises with the file's keys, so no annotation is left out unseen; a listed key a file does not have
  marks nothing there. A point `[x, y]` marks pixel `(floor(y), floor(x))`. It must be two numbers on the image
  (`0 <= x < X`, `0 <= y < Y`); a point off the image raises and is not moved onto it. Two points in one pixel:
  the later one, in the order of `classes` and then of the file, is kept.
- **Boxes.** A box covers every pixel it touches: its edges `(centre -+ size / 2) * image size` are moved
  outwards to pixel boundaries (an edge within 1e-6 px of a boundary is on it), then clipped to the image. Boxes
  are painted largest first, so where two overlap the smaller is on top. Every row is checked: five fields (more
  is a polygon or an oriented box and raises), a whole class id, the centre in 0..1, width and height in 0..1 and
  not 0. An empty table is an all-background plane. (The rules of `png-yolo-boxes-http-dirs-i793`.)
- **At open:** the file list, the first image's PNG header (33 bytes of the fetched file; nothing is decoded),
  which is the grid of every plane, and for a label the first annotation file.
- **At read:** a raw plane fetches and decodes its image; a label plane fetches its annotation file and its
  image, for the header alone (it is the file the raw plane of the same image reads, so a job that reads both
  fetches it once). An image of another shape than the first raises, naming both. The last plane made is kept.
- **Access** `plane`. **Voxel size** `None`: the annotations carry none and a PNG's `pHYs` chunk is not read.

## Known limits

- **A binding names the file list, not the tiles.** `harness fetch` puts a binding's urls into the raw cache,
  which here is the file list alone: the tiles and annotation files are fetched by `io.fetch` when their planes
  are read. A job that may not reach huggingface.co reads only the planes an earlier job with a writable cache
  has read. crop.json's source validators are the file list's.
- **The file list's validators cover the names, not the contents**: a file replaced under its name leaves the
  list as it was (each file fetched has its own validators in `io`). `<revision>` may be a commit id to pin
  both; only `main` was read while testing.
- Dataset repositories only (`/api/datasets/`), public ones. Whether the API cuts the list of a very large
  repository was not tested; this one's 13,009 paths are the record's 13,009 files.
- Every file is a request of its own (a HEAD and a GET, each redirected once), and huggingface.co allows an
  address 3,000 resolve requests in 300 s. A crop reads a handful; reading every plane of the example is about
  13,000 requests.
- **The labels are points and boxes, not masks.** Whether a binding may call them `semantic` or `instance` is a
  human's decision. Overlapping boxes hide each other.
- A plane is checked when it is read (the first annotation file excepted): a file this snippet refuses in plane
  150 is found when plane 150 is read.
- One shape: every image of an array must have the first image's shape. Grey and RGB cannot share an array.
  8-bit grey or RGB PNGs only; palette, alpha and 16-bit raise, naming the kind.
- Point files of other layouts (`{x, y}` objects, fractions, a list of records) and YOLO polygon, oriented-box
  and pose rows are not read. More than 65,535 classes or boxes raise.

## Example

`examples/hf-benjamincblake-needl-bench-snc-stomata.yaml`: NEEDL-Bench (Douglas-fir needle tiles, stomata and
pseudothecia), all three splits: three `zcyx` raws of 2443, 403 and 404 tiles, 512 x 512 RGB `uint8`, each with
its box tables (`boxes: semantic`) and its point files as labels.

Checked on the real data:

- **The file list**: 1,239,859 bytes, 13,009 paths. `yolo/images/<split>`, `yolo/labels/<split>`,
  `keypoint/<split>/out_annotations` and `keypoint/<split>/out_images` hold the same stems in each split (2443,
  403, 404), no stem is in two splits, and no path needs percent-encoding.
- **760 point files and the 760 box tables of the same tiles** were read separately (all 403 of validation,
  every 8th of train and of test). Every point file has the keys `pseudothecia` and `stoma`, both lists;
  `Human Annotated` is in 435 of them, always `true`, and absent from 325. 16,156 points, all whole numbers
  with x and y in 0..511: 14,117 `stoma`, 2,039 `pseudothecia`; 128 files have no point; 5 points share their
  pixel with another point of their file. The tables have 16,156 rows of five fields: class 0 in 14,117 and
  class 1 in 2,039, the counts of `stoma` and `pseudothecia`, so class 0 is the stomata; 128 are empty; no box
  reaches past its tile.
- **PNG headers** of 327 tiles (every 10th of each split): all 512 x 512, 8-bit RGB.
- **Planes through the snippet against a second reading** (validation z 0, 57, 200, 402; train z 0, 1600): the
  point planes equal the files' points set one pixel each; the box planes, `semantic` and `instance`, equal a
  second implementation (boolean masks instead of slices). The points lie in a box of their own class (21 of
  21, 47 of 47, 13 of 13; 11 of 14 at validation z 200, where smaller boxes of the other class lie on top), so
  the two annotations and the tile share one grid, x across and y down. Train z 0 is the record's sample tile:
  values 0..253, mean 66.1, the record's numbers.
- `harness smoke`: ok, 2,130,340 bytes (the file list, three first tiles, six first annotation files).
  `harness crop --n 4`: four crops with both labels, 1,946,406 bytes; `harness verify` passes them except for
  `crop.json has no licence` (the issue's Record block carries none); the overlays show a point inside each box.

Exercised on synthetic repositories over the harness's local range server only: grey PNGs, plain urls, paths
that need percent-encoding, `radius`, `boxes: instance` with several rows, a glob across folders, the full API
answer (no `expand`), and every refusal named above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
