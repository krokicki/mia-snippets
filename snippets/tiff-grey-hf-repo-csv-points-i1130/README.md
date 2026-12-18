# tiff-grey-hf-repo-csv-points-i1130

Reads the single-page grey TIFFs of a **Hugging Face Hub dataset repository**, found through the repository's own
file listing, one file per z plane (`zyx`, the files' own type), and, as a label, the points each image has in a
**headerless two-column CSV of its own** in another folder (`<split>/x/NN.tif`, `<split>/y/NN.csv`: the Piscis
`20251212` layout). It is for a collection that the other snippets cannot bind:

- the files are separate objects of a Hub repository, which has **no directory index**: `harness list` of
  `https://huggingface.co/datasets/<owner>/<repo>/resolve/<revision>/<folder>/` is a 404, so no glob url can stand
  for them, and the repository holds no table that names them;
- the pictures of one folder **differ in height and width** (edge tiles) and those of different folders in
  **type** (uint16, uint8, float32);
- the points are **`np.savetxt` floats** in scientific notation with subpixel values, some just below 0
  (`-6.122592282101225980e-10,9.044296717429806165e+01`), in a plain file beside the images, where
  `tiff-pages-glob-txt-points` looks the text file up in the image's zip and takes whole numbers only.

z has no spatial meaning: plane k is the k-th file, a picture of its own.

## URL

One url per array, the Hub's **repo-info document** of the repository:

```
https://huggingface.co/api/datasets/<owner>/<repo>?expand[]=siblings&expand[]=sha
https://huggingface.co/api/datasets/<owner>/<repo>/revision/<revision>?expand[]=siblings&expand[]=sha
```

It is a JSON object whose `siblings` are `{"rfilename": <path in the repository>}`, one per file of the
repository, all in one answer, and whose `sha` is the commit they are of. It is staged whole with `io.fetch`
(80,830 bytes for the example's 1,272 files).

- **Write the query `?expand[]=siblings&expand[]=sha`.** The document then holds `_id`, `id`, `sha` and `siblings`
  and nothing else. Without a query it also holds the download count, which changes from day to day and with it
  the document's validators and its cache entry. The snippet reads either.
- **`/revision/<revision>`** (a branch, a tag or a commit) reads that state of the repository; without it the Hub
  answers for `main`. A commit there makes a binding read the files it was tested on whatever is pushed later.
- **A file's url** is `<origin>/datasets/<owner>/<repo>/resolve/<sha>/<path>`, the path percent-encoded part by
  part (the example's folder names hold commas): the commit that the listing states. The Hub redirects the TIFFs
  to its CDN (`us.aws.cdn.hf.co` for the example), which the job must be allowed as well.
- **Plain urls of TIFF files** are taken instead of a listing (the record's sample url), in the order the
  binding gives them; `glob` is refused with them. Only dataset repositories (`/api/datasets/`).

## Params and how each is chosen

No param needs `harness describe`: each is chosen from the snippet's own errors.

- **`glob`** (needed with a repo-info url): an `fnmatch` pattern over the **whole path** of a file in the
  repository, case-sensitive; its `*` crosses `/`. `20251212/A3_GFP1_A594/*/x/*.tif` takes the TIFFs of the `x`
  folders of `test`, `train` and `val`. The matching paths in natural order (runs of digits by value: `2.tif`
  before `10.tif`) are the planes. **How to choose it:** bind without it once. The error lists the repository's
  folders that hold `.tif` files (the first 60) with the number in each: `the repository holds 1272 files, 598
  of them .tif or .tiff, in 39 folders: ...; 20251212/A3_GFP1_A594/test/x/ 11; 20251212/A3_GFP1_A594/train/x/
  48; ...`. A glob that matches nothing gives the same list.
- **`size`** `[height, width]`: the array holds the files of **exactly that size**, each plane its file and
  nothing added; one array per size. **How to choose it:** bind with `glob` alone. Files of one size are the
  array as they are and need no `size`; files of several sizes raise with what is there: `the 94 files are, as
  height x width and type, the most frequent first: 256x256 uint16 x81 (e.g. .../test/x/00.tif); 256x154 uint16
  x8 (e.g. ...); 150x256 uint16 x5 (e.g. ...). The smallest canvas that holds them all is canvas: [256, 256]`.
  Open measures: it reads the TIFF header of every file the glob matches.
- **`canvas`** `[height, width]`: the array holds every file the glob matches, each unchanged at the top left of
  a plane of that size (file pixel (y, x) is plane pixel (y, x)) and 0 beyond it; a label's points keep their
  coordinates. Open reads the listing and the first file's header, no other file; a larger file raises when its
  plane is read. Not together with `size`. Take it from the error above.
- **`count`** (optional): the number of planes the array must have after `glob` and `size`, from smoke's
  `shapes`. Open fails on another number, so a repository that changed is noticed instead of shifting z.
- **`points`** (makes the array the label): the place of an image's CSV relative to the image's folder, with
  `{name}` for the image's file name without its extension and `..` for the folder above: `../y/{name}.csv`. The
  label takes the urls, `glob`, `size`, `canvas` and `count` of its raw, so both have the same planes. With a
  listing, every image must have its CSV in it; a template that names no file raises at open with the images
  concerned and what the repository does hold: `Beside 20251212/A3_GFP1_A594/train/x/00.tif, the repository
  holds under 20251212/A3_GFP1_A594/train/ these other files of the same name:
  20251212/A3_GFP1_A594/train/y/00.csv`.
- **`columns`** (required with `points`): `yx` when a line is `row,column` of the image, `xy` when it is
  `column,row`. The files do not say. **How to choose it:** bind the label without it. The error reads the first
  image and its CSV and says how the points lie on the image each way: `the table holds 111 points, its first
  column running -1.01921e-08 to 66.5818 and its second 89.1309 to 204.79; the image is 256x256 (height x width)
  with a mean of 931.71; read as yx (row,column) 111 of them lie on the image, where its mean is 5241.49; read as
  xy (column,row) 111 of them lie on the image, where its mean is 766.495`. Spots lie where the image is brighter
  than its mean; and of an image that is not square, a table whose points reach past the shorter side fits one
  way only (the wrong way raises when that plane is read).
- **`origin`** (default `centre`): `centre`: a whole coordinate is the centre of a pixel, so a point marks pixel
  `floor(coordinate + 0.5)`, the pixel nearest to it, and coordinates run from -0.5 to size - 0.5; `corner`: a
  whole coordinate is a pixel's top left corner, a point marks pixel `floor(coordinate)`, and coordinates run
  from 0 to size. A point that is off its image under the origin bound raises with the range of each column and
  the number of points that fit each way; nothing is clamped or left out.
- **`radius`** (default 0): pixels, 0 to 64. With radius r every pixel whose centre is within r pixels of a
  point's pixel is marked too (cut at the image's edges), a pixel in reach of several points taking the nearest.
  The files state a position and no size: a marker size, not an object size.

## What it returns

- **Images:** `zyx`, `(files, height, width)`, in the type of the files (the first file's; uint8, uint16,
  float32 or any other integer or float type, in native byte order), values as stored. Each file must be a TIFF
  of one page with one sample per pixel, min-is-black, in any compression tifffile decodes; an RGB, palette or
  multi-page TIFF, a file of another type than the first, and a file that is not a TIFF raise, naming the file.
- **Label:** `zyx` uint16 on the same planes. The pixel that holds a point is the 1-based number of the point's
  line in its CSV (blank lines are not counted), every other pixel 0: a points table, not masks, and ids restart
  in every plane. Two points in one pixel: the later line is kept. An empty CSV is an image without points (an
  all-0 plane). A line that is not two numbers separated by a comma (a header, a third column, NaN) raises with
  its number; more than 65,535 points in a file raise.
- **Reading.** An image plane decodes the rows it is asked for: of an uncompressed file those rows, of a
  compressed one the strips that hold them; a tiled file is decoded whole. A file of at most 8 MiB is staged
  whole with `io.fetch` (one request, and it stays in the dataset cache); a longer one is read by range. A label
  plane fetches its CSV; its image's size is the one open measured or, with `canvas`, read from the image's
  header (the image is not decoded). **Access** is `plane` (`chunk` for images whose first file is longer than
  8 MiB and is read by rows or strips).
- **Voxel size.** `None`. The resolution tags of such files are the writer's default (1/1 with no unit in the
  example).

## Limits

- The listing is taken at its word: the snippet cannot tell a `siblings` list that the Hub cut short. For the
  example it holds the 1,272 files of the record's listing.
- **`size` measures in every job**: open asks the Hub for every file the glob matches (a HEAD, redirected, for a
  file the dataset cache holds; the file itself otherwise), each file once in a job. The Hub counts file requests
  in windows of five minutes (3,000 for an address when `tiff-rgb-hf-repo-sizes-i1029` was tested), shared by
  every job behind the same address, and answers 429 with the seconds to wait beyond that, which `io` waits. The
  example's 46 arrays ask about 598 files. Measured: `harness smoke` with an empty cache, 40 seconds; with every
  file cached, 846 requests to huggingface.co and 403 to its CDN, no file bytes, and 6 minutes 46 seconds, nearly
  all of it waits after six 429 answers (other jobs of that hour, mine among them, had used the window);
  `harness crop --n 4`, 4 minutes 42 seconds for the same reason. `canvas` alone reads one header at open: where
  0 beside the edge tiles is acceptable, it costs a job a few requests instead of hundreds.
- With `canvas`, a file larger than the canvas or of another type, and with either, a CSV this snippet refuses
  or a point off its image, is found when its plane is read, not at open (the first plane excepted). With
  `columns` the wrong way round, square images raise nothing: the points are transposed.
- One type per array: a glob across folders of different types raises; bind them apart.
- Private and gated repositories are not read: `io` sends no token.
- A binding names the listing, not the files: crop.json's source validators are the listing's.
- The label is points, not masks. Whether a binding may call it `instance` is a human's decision.

## Tested on

`huggingface-wniu-piscis-rna-fish-spots` (`examples/`): the Piscis `20251212` folder, 598 crops with their spot
tables in 13 subsets (9 experimental RNA FISH, uint16; 4 synthetic, uint8 and float32), bound as 23 raws, one per
subset and size (256x256, and the edge tiles 254x256, 256x154, 150x256), each with its label.

Checked on the real data:

- **Every one of the 598 TIFFs** read through the snippet (listing url, `glob` per subset, `size`) equals
  tifffile's own decoding of the file, whole and in a sub-region with a step; all are single-page YX,
  min-is-black, uncompressed, one strip. One subset (94 files of three sizes) was also read on `canvas:
  [256, 256]`: each file at the top left, 0 beyond it.
- **Every one of the 598 CSVs** (47,990 points, 2 to 542 per image) read through the snippet equals a second
  marking of the file read with `np.loadtxt`. Both columns run from -0.494 to size - 0.506 over all files (235
  coordinates below 0), so no point is off its image with `origin: centre`.
- **`columns: yx`**: of the 77 crops that are not square, 31 have points that lie on the image only as
  row,column and none only as column,row. Laid over the images, 91 to 93 percent of the points of the
  experimental subsets sit on a 3x3 local maximum as yx and 7 to 11 percent as xy.
- `harness smoke`: ok, 73,903,646 bytes with an empty cache (the listing, 598 TIFFs for their headers, 23 first
  CSVs). `harness crop --n 4`: four crops with their labels; `harness verify` passes them except for `crop.json
  has no licence` (the issue's Record block carries none).

Exercised on synthetic repositories over the harness's local range server only: plain urls, paths that need
percent-encoding, `origin: corner`, `radius`, an empty CSV, two points in one pixel, compressed strips (deflate,
LZW with predictor), tiles, big-endian files, a repo-info document without `expand`, and every refusal named
above.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
