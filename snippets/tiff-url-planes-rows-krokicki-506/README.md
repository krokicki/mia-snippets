# tiff-url-planes-rows-krokicki-506

Reads single-page grey TIFF files at **plain urls** as one `zyx` array, **one file per z plane, in the binding's
order**, with an optional **run of each page's rows**. It is for a deposit of many loose image files whose urls
hold an id and not a name, as figshare's do (`https://ndownloader.figshare.com/files/21508974`): there is no
directory to list or glob, and sorting the urls says nothing about the order of the images. Every file of the
array is a url of the binding, and the snippet reads the files it is given. It asks no listing and no API, so a
job needs the files' hosts alone.

- **URLs.** One per file, each a plain file url, in the order of the planes: plane z is the binding's z-th url.
  The urls are **not sorted** by the snippet. No glob and no zip member (`::` raises: what a glob matches is
  ordered by name, not by the binding). A url that is there twice raises, naming both places: it would be the
  same image twice.
- **Where the urls come from.** From the deposit's own listing, written by the binding's author in the order of
  the files' names. For figshare that is the `files` list of the article's JSON,
  `https://api.figshare.com/v2/articles/<id>` (each entry has `name`, `id`, `download_url`, `size`,
  `computed_md5`); the article's `size` equals the sum of the listed sizes when the list is complete. Order names
  with the numbers in them compared as numbers (`2-...` before `10-...`), and say in the binding's reasons which
  names were chosen and which file z 0 and the last z are.
- **`count`**. The number of urls the binding must hold: the number of files of the array in a complete
  listing. Open fails on another number, so a url lost from or added to a long list is noticed instead of
  shifting z.
- **`y_first`, `y_last`**. 0-based rows of the page that become the array's first and last row (both included);
  the rows outside them are left out, in every file alike. They are for micrographs whose page also holds an
  instrument's caption strip or data bar (here the last 134 rows of each 1024-row page, so `y_last: 889`). Without
  them the array is the whole page. Out of range, the error gives the page's height.
- **One shape.** The first file (plane 0) decides the array: height, width, dtype. Every file must be a
  single-page grey TIFF (tifffile axes `YX`: one sample per pixel, any dtype and compression that tifffile and
  imagecodecs decode, strips or tiles) with the first file's height, width, dtype and photometric, or the read of
  that file raises, naming its url, its place in the binding and both layouts. Nothing is padded, converted or
  inverted; a palette file is read as its indices.
- **Axes.** Always `zyx`, also for one file. **Voxel size:** `None`: the files' resolution tags are not read as a
  calibration (these files have none).
- **Access.** `plane`: a plane is one file and a region of it costs the whole file, staged with `io.fetch` into
  the dataset cache. `open_array` stages the first file and reads its header only. `read` stages the files of
  the planes it is asked for, one after the other, and of a file in several strips decodes only the strips that
  hold the rows asked for (a tiled file is decoded whole; these files are one uncompressed strip each). The rows
  last decoded are kept, so the same plane read again costs nothing.

## What the layout means

- z is not depth: the planes are separate images in the order the binding gives them, and neighbours along z
  have nothing to do with each other (here they differ in magnification as well). The harness draws a crop on
  one plane, i.e. from one file.
- One array per group of files that belongs together: here one per figshare article, since ordered against
  disordered is told only by which article a file is in.

## Choosing params

No param needs `harness describe`'s format parsers: each is chosen from the deposit's listing and from this
snippet's errors.

- urls: every file of the array, from the listing (above). The record's `technical.sample.urls` and
  `path_pattern` say which names are the array's.
- `count`: the number of files the record's layout or the listing gives for the array. A wrong `count` raises
  with the number of urls the binding holds and its first and last url.
- `y_first`, `y_last`: from what the record or the deposit says about a caption strip, checked on the pixels:
  bind without them and look at a crop, or read some planes and find the rows that are text on a flat ground.
  A value out of range raises with the page's height.

## Known limits

- The snippet sees urls, not names: it cannot check that the binding's order is the order of the names, or that
  a url is the file the reasons say it is. The binding's reasons carry that, and `count` and the one-shape check
  catch a list that is short or holds a file of another kind.
- The urls are the listing as it was when the binding was written. A later version of a deposit that adds files
  is not seen; a file the server no longer has is found when it is read, not at open: open reads one file.
- A binding holds one url per file (1000 here). `harness fetch` stages every one; a crop stages the file of
  its plane.
- Each file costs several requests (figshare refuses HEAD and redirects a download to its storage, SPEC §0)
  and is fetched whole (1.3 MB here), also for a small region. It is meant for files of a few MB, not for one
  large image.
- Single-page grey TIFF only: no RGB, multi-page files, pyramid levels, PNG or JPEG. `y_first`/`y_last` are the
  same rows in every file; a strip whose height differs between files cannot be left out by them.
- Image-level annotations (here `labels_ordered.csv`: five True/False columns per image) are not read: they are
  no pixel mask, instance id or point, so this snippet returns raws only.
- A region across many planes is read one file after the other into memory; the whole array is a `MemoryError`
  when it does not fit, as it should be.

## Example

`examples/figshare-11783661-pd-nanoparticle-ordering-sem.yaml`: SEM images (secondary electrons; the captions say
SU8000) of palladium nanoparticles on carbon, in two figshare articles: Dataset 1 (11783661) with 750
`<n>-S<s>-<area>-<mag>k-ordered.tif` and Dataset 2 (11783667) with 250 `<n>-...-disordered.tif`, each a
1024x1280 uint8 uncompressed single-strip page of 1,310,842 bytes whose rows 890..1023 are the caption strip
(instrument line, scale bar, dataset name, DOI). The binding reads them as two raws, zyx (750, 890, 1280) and
(250, 890, 1280), with `y_last: 889`. Each raw's urls are its files in the order of their names, so z k is the
file whose name starts with k+1: `https://ndownloader.figshare.com/files/21508974`
(`1-S1-no_area-50k-ordered.tif`, the url the record names) is z 0 of raw 0, and
`https://ndownloader.figshare.com/files/21511377` (`1-S4-A67-50k-disordered.tif`) is z 0 of raw 1.

Why the urls are written out: the first two heads of this pull request (`tiff-figshare-article-files-krokicki-506`)
bound one file per array and had the snippet fetch the article's JSON from `api.figshare.com` to find the others
by name. The test crops of the second head failed before a byte was read: `403 Forbidden` for
`https://api.figshare.com/v2/articles/11783661`. The API answered the harness's client that way from the
authoring job as well, the day after it had served it (`curl` on the same machine was served), while
`ndownloader.figshare.com` and its storage went on serving the files. A reader that needs a host which refuses
the harness cannot be tested, so this one does not need it.

Tested on the deposit, in a job granted `ndownloader.figshare.com` and its storage host only: `harness smoke`,
`harness crop` (8 crops) and `harness verify` on the example binding (verify's one complaint, `crop.json has no
licence`, is of the issue's record block, which carries none). Four planes (`1-S1-no_area-50k-ordered`,
`750-S1-A199-200k-ordered`, `1-S4-A67-50k-disordered`, `250-S3-A89-100k-disordered`) are equal in every pixel to
the same files downloaded apart and decoded with tifffile, whole and by region, and those files have the md5 the
articles' listings give. On 12 ordered and 8 disordered planes spread through both arrays, read as whole pages,
row 889 is micrograph, rows 890..960 hold 0 and 255 only and rows 910..916 are all 0. Every tenth plane of both
arrays (75 and 25 files) reads as an 890 x 1280 uint8 plane whose last row is micrograph.
The errors of `count`, of a url bound twice, of a glob, of `y_first`/`y_last` out of range, and files in several
strips, tiled, compressed and big-endian files, files of another shape, dtype or photometric, RGB, multi-page
and non-TIFF files were exercised on synthetic files.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
