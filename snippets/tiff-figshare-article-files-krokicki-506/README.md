# tiff-figshare-article-files-krokicki-506

Reads the single-page grey TIFF files of a **figshare article** as one `zyx` array, **one file per z plane**, and
finds them through the **article's JSON** from the figshare API. It is for a deposit of many loose image files:
figshare serves a file at a url that holds its id and not its name
(`https://ndownloader.figshare.com/files/21508974`) and has no directory to list or glob, so a binding could name
only the files whose urls a record happens to give (one of 1000 here). The article JSON lists every file's `name`,
`id` and `download_url`.

- **URLs.** One or more plain urls, each a figshare JSON document that holds file entries:
  - an article, `https://api.figshare.com/v2/articles/<id>` (the latest version) or
    `.../articles/<id>/versions/<v>` (one version): a JSON object whose `files` is the list;
  - a page of an article's files listing, `.../articles/<id>/files?page=1&page_size=1000`: a JSON list of the
    same entries. Give every page, one url each (an empty page is allowed).

  The API ignores Range, so each document is fetched whole with `io.fetch` (226 KB for 754 files). The files of
  all urls are one pool; a file that several documents hold (the same `id`) is one file. No glob, no zip member.
- **A complete list.** An article states the bytes of its files (`size`); when its `files` list holds fewer, the
  list is cut short and open raises, saying to bind the pages of the files listing instead. A paged listing has
  no such total: pin it with `count`.
- **`pattern`** (needed). An `fnmatch` pattern on the file names, or a list of patterns (the whole name, case
  matters): the files whose name matches one are the array's planes, e.g. `"*-ordered.tif"`. Every chosen name
  must end in `.tif` or `.tiff`; another raises, named. Left out, or matching nothing, the error says how many
  files the listing holds by extension and gives its first names.
- **`exclude`**. An `fnmatch` pattern or a list of them: names matching one are left out of what `pattern`
  chooses.
- **`count`**. The number of files `pattern` and `exclude` must choose. Open fails on another number, so a
  listing that changed (a new version of the article) or a page left out is noticed instead of shifting z.
- **Order of the planes.** The chosen files sorted by name, with the runs of digits in a name compared as numbers
  and the text between them as text: `2-S1-...` comes before `10-S1-...`, whatever the listing's order. For
  names that start with the image's number, z k is image k + 1. Two chosen files with one name (two articles
  that both hold `a.tif`) raise: bind each article as an array of its own.
- **`y_first`, `y_last`**. 0-based rows of the page that become the array's first and last row (both included);
  the rows outside them are left out, in every file alike. They are for micrographs whose page also holds an
  instrument's caption strip or data bar (here the last 134 rows of each 1024-row page, so `y_last: 889`). Without
  them the array is the whole page. Out of range, the error gives the page's height.
- **The download urls** are read out of the listing, so each must be what figshare writes: `https://`, a host,
  plain path segments and `files/<the entry's own id>` at its end (`https://ndownloader.figshare.com/files/<id>`,
  or an institution's `https://<portal>/ndownloader/files/<id>`). Anything else (another scheme, a query, `::`,
  `..`, another id) raises, as does a chosen entry that is only a link to another site (`is_link_only`). The
  host must be one the job was granted, like every host: `io` checks it.
- **The file is the one the listing names.** A file is fetched whole and, the first time an array reads it, its
  md5 is compared with the listing's `computed_md5` (its length with `size`, where a listing gives no md5); a
  difference raises, naming the file.
- **One shape.** The first file (plane 0) decides the array: height, width, dtype. Every file must be a
  single-page grey TIFF (tifffile axes `YX`: one sample per pixel, any dtype and compression that tifffile and
  imagecodecs decode, strips or tiles) with the first file's height, width, dtype and photometric, or the read of
  that file raises, naming it and both layouts. Nothing is padded, converted or inverted; a palette file is read
  as its indices.
- **Axes.** Always `zyx`, also for one file. **Voxel size:** `None`: a listing has none, and the files'
  resolution tags are not read as a calibration (these files have none).
- **Access.** `plane`: a plane is one file and a region of it costs the whole file, staged with `io.fetch` into
  the dataset cache. `open_array` stages the listings and the first file and reads that file's header only.
  `read` stages the files of the planes it is asked for, one after the other, and of a file in several strips
  decodes only the strips that hold the rows asked for (a tiled file is decoded whole; these files are one
  uncompressed strip each). The rows last decoded are kept, so the same plane read again costs nothing.

## What the layout means

- z is not depth: the planes are separate images in the order of their names, and neighbours along z have
  nothing to do with each other (here they differ in magnification as well). The harness draws a crop on one
  plane, i.e. from one file.
- One array per group of files that belongs together: here one per article, since ordered against disordered is
  told only by which article a file is in.

## Choosing params

No param needs `harness describe`'s format parsers: each is chosen from the listing and from this snippet's
errors.

- `pattern`, `exclude`, `count`: bind without `pattern`: the error counts the listing's files by extension and
  gives its first names. A wrong `count` raises with the number chosen. The listing is text
  (`harness describe <url> --text FILE` writes it), for a look at every name.
- `y_first`, `y_last`: from what the record or the deposit says about a caption strip, checked on the pixels:
  bind without them and look at a crop, or read some planes and find the rows that are text on a flat ground.
  A value out of range raises with the page's height.

## Known limits

- The file urls are not binding urls: they come out of the listing. `crop.json` and the stage's provenance name
  the listing (with its validators), the binding's params and the z index, not the file; the file of plane z is
  the z-th chosen name in the order above. `harness fetch` and the prefetch of `harness stage` stage the listings
  alone; the files are staged when they are read. An offline job (a re-stage from the dataset cache) finds the
  listings, each array's first file and every file an earlier job with that cache read, and raises
  `HostNotAllowed` at the first plane it has not.
- A plain article url gives the article's latest version. A new version that keeps the number of chosen files
  and changes which they are is not noticed by `count`; bind `.../versions/<v>` to hold one version.
- The listing is trusted for what exists: nothing else is listed. A file whose layout differs, or one the
  server no longer has, is found when it is read, not at open: open reads one file.
- Each file costs several requests (figshare refuses HEAD and redirects a download to its storage, SPEC §0)
  and is fetched whole (1.3 MB here), also for a small region. It is meant for files of a few MB, not for one large image.
- Single-page grey TIFF only: no RGB, multi-page files, pyramid levels, PNG or JPEG. `y_first`/`y_last` are the
  same rows in every file; a strip whose height differs between files cannot be left out by them.
- Image-level annotations (here `labels_ordered.csv`: five True/False columns per image) are not read: they are
  no pixel mask, instance id or point, so this snippet returns raws only.
- A region across many planes is read one file after the other into memory; the whole array is a `MemoryError`
  when it does not fit, as it should be.

## Example

`examples/figshare-11783661-pd-nanoparticle-ordering-sem.yaml`: SEM images (secondary electrons; the captions say SU8000)
of palladium nanoparticles on carbon, in two figshare articles: Dataset 1 (11783661) with 750
`<n>-S<s>-<area>-<mag>k-ordered.tif` and Dataset 2 (11783667) with 250 `<n>-...-disordered.tif`, each a
1024x1280 uint8 uncompressed single-strip page of 1,310,842 bytes whose rows 890..1023 are the caption strip
(instrument line, scale bar, dataset name, DOI). The binding reads them as two raws, zyx (750, 890, 1280) and
(250, 890, 1280), with `y_last: 889`; z 0 of the first is `1-S1-no_area-50k-ordered.tif`,
`https://ndownloader.figshare.com/files/21508974`.

Tested on the deposit: `harness smoke`, `harness crop` and `harness describe --binding` on the example binding.
Four planes (`1-S1-no_area-50k-ordered`, `97-S1-no_area-100k-ordered`, `750-S1-A199-200k-ordered`,
`250-S3-A89-100k-disordered`) are equal in every pixel to the same files downloaded apart and decoded with
tifffile, whole and by region. On 30 ordered and 21 disordered planes spread through both arrays the caption
strip starts at row 890 in every one, and each file's md5 is the listing's. The two pages of the paged files
listing (`page_size=500`) and `.../versions/1` give the same 750 urls as the article. The selection params, the
order, the errors, files in several strips, tiled, compressed and big-endian files, wrong md5s and listings that
are not figshare's were exercised on synthetic files.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
