# tiff-rgb-hf-repo-sizes-i1029

Reads the single-page 8-bit RGB TIFFs of a **Hugging Face Hub dataset repository**, found through the
repository's own file listing, as one `zcyx` uint8 array with one file per z plane and red, green and blue as c.
It is for a collection that the other TIFF snippets cannot bind:

- the files are separate objects of a Hub repository, which has **no directory index**: `harness list` of
  `https://huggingface.co/datasets/<owner>/<repo>/resolve/<revision>/<folder>/` is a 404, so no glob url
  (`tiff-rgb-zip-sizes-glob-i412`, `tiff-http-tree-glob-i514`) can stand for them;
- the repository holds **no table** that names them (`tiff-csv-manifest-sizes-i515`,
  `tiff-csv-index-shape-i247`);
- the pictures **differ in height and width**, so they are not one stack as they are; and
- each has **three samples** that are channels, which the grey readers drop.

z has no spatial meaning: plane k is the k-th file of the sorted paths, a picture of its own.

## URL

One url per array, the Hub's **repo-info document** of the repository:

```
https://huggingface.co/api/datasets/<owner>/<repo>?expand[]=siblings&expand[]=sha
https://huggingface.co/api/datasets/<owner>/<repo>/revision/<revision>?expand[]=siblings&expand[]=sha
```

It is a JSON object whose `siblings` are `{"rfilename": <path in the repository>}`, one per file of the
repository, all in one answer, and whose `sha` is the commit they are of. It is staged whole with `io.fetch`
(64,525 bytes for the example's 1,135 files) and cached by `io`, so the other arrays of a binding cost no more
network for it.

- **Write the query `?expand[]=siblings&expand[]=sha`.** The document then holds `_id`, `id`, `sha` and
  `siblings` and nothing else. Without a query it also holds the download count, the card and the tags, which
  change from day to day and with them the document's validators and its cache entry. The snippet reads either;
  a document without `siblings` (an `expand[]` list that leaves it out) raises.
- **`/revision/<revision>`** (a branch, a tag or a commit, one path part as the Hub writes it) reads that state
  of the repository; without it the Hub answers for `main`. A commit there makes a binding read the files it was
  tested on whatever is pushed later.
- **A file's url** is `<origin>/datasets/<owner>/<repo>/resolve/<sha>/<path>`, the path percent-encoded part by
  part: the commit that the listing states, so the listing and the files are of one state of the repository. A
  document that states no `sha` gives the url's revision, or `main`. The Hub redirects such a url to its CDN
  (`us.aws.cdn.hf.co` for the example), which the job must be allowed as well.
- Only dataset repositories (`/api/datasets/`), and only a url with both `<owner>` and `<repo>`.

## Params

An array has one shape, and a file's height and width are in its TIFF header only, so the binding says how the
array gets its shape: `canvas` or `size`. What each costs matters here, because the Hub counts the requests of an
address (see Limits): **`canvas` alone reads no file at open but the first; `size`, `within` and `larger_than`
measure**, i.e. open reads the header of every file the glob matches.

- `glob` (needed): an `fnmatch` pattern over the **whole path** of a file in the repository, case-sensitive; its
  `*` crosses `/`, as in a harness glob url. `cell_40x/cancer/*.tif` takes the TIFFs of that folder and of any
  folder below it. The matching paths, sorted as strings, are the planes. **How to choose it:** bind without it
  once. The error lists the repository's folders (the first 40), each with the number of files directly in it and
  their name endings: `the repository holds 1135 files in 3 folders: (the top folder) 2 files ((none) x1, md x1);
  cell_40x/cancer/ 542 files (tif x542); cell_40x/normal/ 591 files (tif x591)`. A glob that matches nothing
  gives the same list.
- `canvas`: `[height, width]` of every plane, at least the largest height and width among the array's files. The
  array holds every file the glob matches, each unchanged at the top left of its plane (file pixel (y, x) is
  plane pixel (y, x)) and 0 beyond it; nothing is cropped or resampled. Open reads the listing and the first
  file's header; a file larger than the canvas raises when its plane is read, naming the file and its size.
  **How to choose it:** bind with `glob` alone once. Open then measures and fails with what the files are, for
  the example's cancer folder: `the 542 files are 67 to 716 pixels high (median 201) and 57 to 764 wide (median
  210), in 515 different sizes (height x width, the most frequent first: 117x272 x2, 129x289 x2, ...); the
  tallest is cell_40x/cancer/type4_40x_2_cell_370.tif (716x119), the widest
  cell_40x/cancer/type4_40x_2_cell_358.tif (398x764). The smallest canvas that holds them all is canvas: [716,
  764], of which 91% would be fill; smaller boxes, for params.within with that canvas and params.larger_than for
  the rest: [201, 210] holds 120 of them (38% fill), [269, 283] holds 308 of them (54% fill), [347, 351] holds
  445 of them (66% fill)`. Files of one size need no fill: their canvas is that size.
- `size`: `[height, width]`: the array holds the files of **exactly that size**, each plane its file and nothing
  added. One array per size, for a set with few sizes or for a binding of single files. A size that no file has
  raises with the sizes that are there. Not together with `canvas`.
- `within`, `larger_than`: `[height, width]` each. `within` keeps the files whose size fits in the box (height
  <= its height and width <= its width), `larger_than` those that do not fit in it. Together they divide the
  files of one glob into several arrays, each with a canvas close to its files, so that less of a plane is fill:
  one array `within: [h, w], canvas: [h, w]`, another `larger_than: [h, w], canvas: [H, W]`. The error of a
  binding without `canvas` offers such boxes with the number of files each holds and its share of fill.
- `count` (optional): the number of planes the array must have after `glob`, `within`, `larger_than` and
  `size`. Open fails on another number, naming the number it found, so a repository that changed is noticed
  instead of shifting z. Take it from smoke's `shapes`.

No param needs `harness describe`: each is chosen from the snippet's own errors.

## What it returns

- `zcyx` uint8, `(files, 3, height, width)`. c is the file's three samples in file order: red, green, blue of a
  photometric-RGB TIFF. What the three samples show (in the example three stains) is the dataset's to say.
  Values are the stored samples, unchanged.
- **Files.** Each must be a TIFF of one page, 8 bits a sample, three samples a pixel, photometric RGB, in any
  compression tifffile decodes. The first is checked at open, each other one when it is measured or its plane is
  read; a grey, 16-bit, RGBA, YCbCr (JPEG-compressed) or multi-page TIFF and a file that is not a TIFF raise
  there, naming the file, its url and what it is, to be left out with a narrower `glob`.
- **Reading.** `read` decodes the rows it is asked for: of an uncompressed file those rows, of a compressed one
  the strips that hold them; a tiled file or one with a plane per sample is decoded whole. A file of at most
  8 MiB is staged whole with `io.fetch` (one request, and it stays in the dataset cache); a longer one is read
  by range. **Access** is `plane` where a region costs its file (a staged file), and `chunk` where the first
  file is longer than 8 MiB and is read by rows or strips.
- **Voxel size.** `None`. The resolution tags of such pictures are the writer's default (1/1 with no unit in the
  example) or a print density, not a pixel size.

## Limits

- The listing is taken at its word: the snippet cannot tell a `siblings` list that the Hub cut short. For the
  example it holds the 1,135 files of the record's listing (2 + 542 + 591).
- **The Hub limits the requests of an address**: file urls (`resolve/`) are counted in windows of five minutes
  (`ratelimit-policy: "fixed window";"resolvers";q=3000;w=300` on the day of the test), shared by every job
  behind the same address, and answered 429 with the seconds to wait once a window is used up. `io` waits as it
  is told (up to two minutes at a time), so a job that measures hundreds of files may pause for minutes. A file
  costs the Hub a HEAD and a GET, each redirected, in a job that fetches it, and the HEAD alone in a later job
  that finds it in the dataset cache. Measured on the example: the header of each of the 542 cancer files with
  an empty cache (82.6 MB) took 8 minutes 12 seconds, most of it two waits, and the 591 normal files (103.0 MB)
  40 seconds; with all 1,133 files cached, opening the example's eight arrays cost about 2,700 requests to
  huggingface.co and no file bytes, and took 2 minutes once and 3 minutes 22 seconds, with two waits, another
  time. That is why `canvas` alone does not measure: where one canvas serves, bind that.
- **Fill.** A canvas much larger than its files is mostly 0, and the harness draws a crop's place evenly over the
  plane, so most crops of such an array show little of a picture or are refused as empty. Divide by size
  (`within`, `larger_than`) until the canvases are close to their files; a canvas of at most the crop size makes
  each crop one whole picture.
- With `canvas` alone, a file larger than the canvas is noticed when its plane is read, not at open.
- Private and gated repositories are not read: `io` sends no token.
- No label: a class that a folder name stands for (`cancer`, `normal`) is not turned into an array.

## Tested on

`mendeley-pxntznfrht-single-cell-cancer-classification` (`examples/`): 1,133 single-cell crops of a 40x
fluorescence image set (red actin, green vimentin, blue nucleus) on its Hugging Face mirror, 542 under
`cell_40x/cancer/` and 591 under `cell_40x/normal/`, uncompressed 8-bit RGB TIFFs of one strip, 67 to 756 pixels
high and 57 to 764 wide in 1,044 different sizes. Each folder is bound as four arrays by size: within 256x256,
then up to 384x384, up to 512x512, and the rest on the smallest canvas that holds them. Every file was read
through the snippet and compared with tifffile's decoding of it.
