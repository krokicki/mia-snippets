# jpeg-hf-repo-class-canvas-i952

Reads the RGB JPEGs of a **Hugging Face Hub dataset repository**, found through the repository's own file
listing, as one `zcyx` array with one file per z plane; and, with `classes`, the **class that a folder on each
file's path stands for** as a label on the same planes. It is for a collection that the other JPEG snippets
cannot bind:

- the files are separate objects of a Hub repository, which has **no directory index**: `harness list` of
  `https://huggingface.co/datasets/<owner>/<repo>/resolve/<revision>/<folder>/` is a 404, so no glob url
  (`jpeg-tiles-canvas-glob-krokicki-58`) can stand for them, and the Hub is no S3 bucket
  (`jpeg-png-s3-list-class-canvas-i791`);
- the pictures **differ in size**, so they are not one stack without a canvas; and
- the annotation is an image-level class given by a folder name, not a mask.

z has no spatial meaning: plane k is the k-th file of the sorted paths, a picture of its own.

## URL

One url per array, the Hub's **repo-info document** of the repository:

```
https://huggingface.co/api/datasets/<owner>/<repo>?expand[]=siblings&expand[]=sha
https://huggingface.co/api/datasets/<owner>/<repo>/revision/<revision>?expand[]=siblings&expand[]=sha
```

It is a JSON object whose `siblings` are `{"rfilename": <path in the repository>}`, one per file of the
repository, all in one answer, and whose `sha` is the commit they are of. It is staged whole with `io.fetch`
(227 kB for the example's 2,592 files) and cached by `io`, so the other arrays of a binding cost no more network
for it.

- **Write the query `?expand[]=siblings&expand[]=sha`.** The document then holds `_id`, `id`, `sha` and
  `siblings` and nothing else. Without a query it also holds the download count, the card and the tags, which
  change from day to day and with them the document's validators and its cache entry. The snippet reads either;
  a document without `siblings` (an `expand[]` list that leaves it out) raises.
- **`/revision/<revision>`** (a branch, a tag or a commit, one path part as the Hub writes it, e.g.
  `refs%2Fpr%2F1`) reads that state of the repository; without it the Hub answers for `main`. A commit there
  makes a binding read the files it was tested on whatever is pushed later.
- **A file's url** is `<origin>/datasets/<owner>/<repo>/resolve/<sha>/<path>`, the path percent-encoded part
  by part: the commit that the listing states, so the listing and the files are of one state of the
  repository. A document that states no `sha` gives the url's revision, or `main`. The Hub redirects such a url
  to its CDN (`us.aws.cdn.hf.co` for the example), which the job must be allowed as well.
- Only dataset repositories (`/api/datasets/`), and only a url with both `<owner>` and `<repo>`.

Why not the Hub's other listing: `/api/datasets/<owner>/<repo>/tree/<revision>?recursive=true` answers **1000
entries a page** (folders count) and names the next page in a `Link` header, which `io` does not hand on. Its
first page looks like a whole repository and is not: for the example it is 967 files where the repository has
2,592.

## Params

- `glob` (needed): an `fnmatch` pattern over the **whole path** of a file in the repository, case-sensitive;
  its `*` crosses `/`, as in a harness glob url. `images/microscopy_lurcher/lurcher/5917/*.jpg` takes the JPEGs
  of that folder and of any folder below it. The matching paths, sorted, are the planes. **How to choose it:**
  bind without it once. The error lists the repository's folders (the first 40), each with the number of files
  directly in it and their name endings:
  `the repository holds 2592 files in 28 folders: ...; images/microscopy_lurcher/lurcher/5917/ 50 files (jpg
  x50); ...`. A glob that matches nothing and a wrong `count` give the same list.
- `canvas` (needed): `[height, width]` of every plane, at least the largest height and width among the array's
  files. A file sits unchanged at the top left of its plane and the rest is 0; nothing is cropped or resampled.
  **How to choose it:** bind without it once. Open then fetches every file the glob matches, reads its header
  and fails with what they are, ending in the canvas to write:
  `the 193 files of the array are 845 to 845 pixels high and 1533 to 1536 wide, in 2 different sizes (height x
  width: 845x1536 x163, 845x1533 x30); the tallest is ...; the smallest canvas that holds them all is canvas:
  [845, 1536]`. Files of one size need no padding, so a glob per folder of like pictures is better than one
  over everything. A raw and its label take the same canvas.
- `count` (optional): the number of files the glob must match. Open fails on another number, naming the number
  it found, so a repository that changed is noticed instead of shifting z. Take it from smoke's `shapes`.
- `classes` (optional): makes the array the **label**. A mapping of folder names to class ids from 1 to 255,
  e.g. `{lurcher: 1, wild: 2}`. The class of a file is the one folder on its path whose name the mapping holds
  (`lurcher` for `images/microscopy_lurcher/lurcher/5917/x.jpg`; the file's own name is not looked at). The same
  mapping serves every label of a dataset. A file with no such folder, or with two different ones, raises at
  open with the file, its folders and the names the mapping holds. Give the label its raw's url, `glob`,
  `canvas` and `count`.

No param needs `harness describe`: each is chosen from the snippet's own errors.

## What it returns

- **Raw** (no `classes`): `zcyx` uint8, `(files, 3, canvas height, canvas width)`. c is R, G, B as the JPEG
  decoder gives them (a JFIF file's Y, Cb, Cr converted, as every viewer shows it). Values are the decoded
  samples, unchanged.
- **Label** (`classes`): `zyx` uint8 on the same planes and canvas. Plane k holds the class id of file k over
  rows 0 to h-1 and columns 0 to w-1, h x w being the size its header states, and 0 beyond. It is a class of the
  whole picture, not an outline: background pixels carry the id too. Reading a label plane fetches the file
  (the same cache entry its raw uses) and reads its header; nothing is decoded.
- **Files.** Each must be an 8-bit JPEG of 3 components that fits the canvas. The first is checked at open, each
  other one when its plane is read; a grey or 4-component JPEG, a file that is not a JPEG and one larger than the
  canvas raise there, naming the file, its url and what it is.
- **Access** is `plane`: a JPEG is decoded whole, so any region of a plane costs its file. `open_array` reads
  the listing and the first file's header. `read` fetches the file of each plane it is asked for with `io.fetch`
  and keeps the last decoded plane, so the three channels and the patches of one picture cost one decoding.
- **Voxel size.** `None`. A JPEG states no pixel size (its JFIF density is a print density, or an aspect
  ratio).

## Limits

- The listing is taken at its word: the snippet cannot tell a `siblings` list that the Hub cut short. For the
  example it was compared with the tree listing of each of the repository's 34 folders by itself (none reaches
  a page of 1000): the same 2,592 files.
- EXIF orientation is not applied: pixels are returned as stored. (The example's files have a JFIF header and
  no EXIF.)
- Files are fetched whole. That suits pictures of under 1 MiB, one block of a range read; it is not a reader
  for large JPEGs.
- The Hub limits the requests of an address: a 429 that names a wait. Each file costs the Hub two requests, a
  HEAD and a GET, each redirected to the CDN, and `io` waits as it is told, so a job that reads thousands of
  files, as binding without `canvas` does, may pause for up to two minutes at a time. Reading the header of
  each of the example's 2,570 files (208 to 769 kB each, 1.3 GB) in one job took 3 minutes 15 seconds; the Hub
  answered 8 requests with a 429, first after about 2,700 requests in under two minutes, and all 8 were served
  after their wait.
- Private and gated repositories are not read: `io` sends no token.

## Tested on

`hf-usf-lurcher-10x-cerebellum-histology` (`examples/`): 2,570 JPEGs of Cresyl violet stained cerebellum
sections in 21 case folders, `images/microscopy_lurcher/<lurcher|wild>/<case>/`, 844 or 845 pixels high and
1523, 1533 or 1536 wide. One raw and one label per case folder; 19 folders hold one size each and are read
without padding, two mix sizes and are padded by one row or three columns of 0 on some planes.
