# tiff-http-size-glob-krokicki-450

Reads a set of TIFF files, one image each, whose images are not all of one size: the files of HTTP directories
chosen by glob, or plain URLs. `size` keeps the files of one size, so one array holds the files of one size, one
per z plane, with nothing padded or cropped, and a folder binds as one array per size. A file with samples (RGB)
is returned with a `c` axis, `zcyx`; a grey file has none, `zyx`.

It is the HTTP and TIFF counterpart of `jpeg-png-tar-size-glob-krokicki-299` (same `size` and `planes`, same
size list in the error), and reads what `image-tiles-glob-krokicki-344` reads of TIFF, with one difference that
is the reason for it: -344 takes shape and dtype from the first file and raises at `read` on the first file that
differs, where this snippet measures every file at open and sorts them by size.

- **URLs.** Each URL is a plain file or a glob over an HTTP directory index, `<dir url>/::<pattern>` (`fnmatch`
  syntax: `*`, `?`, `[...]`). A glob is expanded with `io.expand` and sorted by name; several URLs are
  concatenated in binding order, and a file named twice raises. The glob is to match TIFF images only: a matched
  file that is not a TIFF of one image raises at open, naming the file. Give every array of one set of folders
  the same URLs: the arrays then differ in `size` alone and share the measuring.
- **Every file's size is known at open.** `open_array` reads each file's TIFF header: the first page's tags,
  which state height, width, samples, dtype, compression, orientation and where the rows lie. No pixel is
  decoded. `io` reads in blocks of 1 MiB, so a header costs 1 MiB a file (2 MiB where the tags lie at the file's
  end) and one HEAD; the files are measured one after another, or `at_once` at a time. No file is first met at
  `read`: a file of another size cannot hide behind a first file that fits. A file that cannot be measured fails
  the open, and the files not yet begun are left alone.
- **Measured once a job.** What a file measured is kept for the job, by URL. Arrays that bind the same files
  size by size measure them once; the second array's open costs no request.
- **Choosing `size` and `planes`: the size list.** Bind the URLs with no params. If the files are of one size
  the array opens. If not, `open_array` fails and lists every size, the most frequent first, each written as the
  params that bind it, with what its files are and the first of them:

  ```
  the 1074 files of the urls are not of one size, and one array holds files of one size, unpadded; give
  params.size (and params.planes), one array per size: size: [3, 1024, 1280], planes: 743 (uint8 3 x 1024 x 1280
  (c, y, x), e.g. https://.../S122--D0--SEM20--G100010214--L0001--i2.tif); size: [3, 2048, 2560], planes: 329
  (uint8 3 x 2048 x 2560 (c, y, x), e.g. https://...); size: [1, 2048, 2560], planes: 2 (uint8 2048 x 2560
  (y, x), e.g. https://...)
  ```

  Write one array per listed size, each with the same URLs. `harness smoke` shows the error; nothing else is
  needed, and `harness describe` is not.
- **`size`** (optional): `[samples, height, width]`, samples 1 for a grey file and 3 for RGB, height and width in
  pixels. Of the files the URLs name, the array holds those whose header states this size, in URL order; the
  others belong to other arrays, or to none. A size that no file has raises with the size list. Files of one
  size that differ in dtype cannot be told apart and raise.
- **`planes`** (optional): how many z planes the array is to have, i.e. the number of files of `size` (of all
  files when `size` is left out), as the size list states it. Another number raises with the size list, so a
  folder that changed does not shift z unnoticed.
- **`at_once`** (optional): how many files are measured at once at open, 1 to 4 (`io` lets a job have four
  requests in flight). Default 1. It changes no array, only the time of the open and what the host sees. Set 4
  for a host that takes it, which is four times as fast; leave it out for a host that drops connections (see
  "Known limits": ftp.ebi.ac.uk).
- **Files.** A TIFF or BigTIFF, of either byte order, that is one image: exactly one page, `YX` (grey) or with
  samples (`YXS`, or `SYX` when the samples are stored in separate planes), which tifffile reads as one series
  of that shape. Any dtype tifffile has for the samples (`uint8`, `uint16`, `float32`, ...). A file of several
  pages, or of one page that stands for many planes (an ImageJ stack over 4 GB, a tifffile stack written with
  `truncate`, a MetaMorph STK), raises with its page count, its page and its series; stacks belong to
  `tiff-zip-member-krokicki-577`. A palette TIFF raises: its values are indices into a colour map.
- **Axes.** `zcyx` for files with samples, `c` in the file's sample order (R, G, B); `zyx` for grey files. Globs
  and several URLs always give a z axis, also when one file is of the size (`(1, 2048, 2560)`); only a binding
  of exactly one plain URL gives `cyx` or `yx`. z is the order of the files, a stack of independent images, not
  a depth.
- **Orientation.** The TIFF Orientation tag (274) is followed, as `tiff-zip-member-krokicki-577` follows it: the
  array's first row is the picture's top row and its first column the picture's left column. Tags 2 to 4 mirror
  rows or columns; tags 5 to 8 exchange them, so such a file's `size` is the picture's (a stored 30 x 20 page
  tagged 6 is a 20 x 30 image). A file without the tag, or with a value that is no orientation, is read as
  stored. There is no param to overrule the tag.
- **Values** are the stored samples, unchanged: no colour conversion, and a `MINISWHITE` file is not inverted.
- **Access.** `plane`: one file is one z plane. Where the page is stored uncompressed, its rows one after
  another (strips or full-width tiles in order, samples together, not turned), `read` takes the rows of the
  region by range and nothing else of the file: a 256-row box of a 2048 x 2560 RGB file costs the 2 or 3 blocks
  its rows lie in, not the file's 15.7 MB. A page that is compressed, tiled, stored in separate sample planes or
  turned (Orientation 5 to 8) is decoded whole by tifffile. The rows read last are kept, so the three `c` planes
  of one image are read once.
- **dtype.** The files', in native byte order. **Voxel size:** `None`: TIFF resolution tags describe print size,
  and one array is many files.

## Known limits

- Bytes: every job measures every file the URLs name, 1 MiB each, whichever array or plane it then reads: 1.13
  GB for this dataset's 1,074 files. The blocks are in `io`'s block cache afterwards, so a plane's first rows
  cost nothing again. A set of files whose headers add up to more than the job's cap raises `BudgetExceeded`
  and is bound in part, by narrower globs.
- Requests and time: one HEAD and one range request a file, in one job, and a request that `io` gives up on
  (four attempts over 21 s) fails the open. That is 2,148 requests for this dataset's 1,074 files. On
  ftp.ebi.ac.uk, from the sandbox the snippet was written in, 16 % of the attempts were dropped and repeated by
  `io` (22 of 138 for 58 files, one at a time), a file took 4.6 s (58 files in 269 s), and measuring four at
  once was refused three times out of three, after 177, under 71 and about 115 files (`RemoteProtocolError:
  Server disconnected without sending a response`, then `ProxyError: 502 Bad Gateway` from the sandbox's proxy
  on every attempt of a request). `at_once` is 1 by default for that reason. At that rate an open over all
  1,074 files takes about 80 minutes and, if drops are independent, is more likely than not to meet one request
  that fails four times in a row; no open over all 21 folders was completed. A snippet cannot change that: the
  repeats are `io`'s. Bind as many folders as the host serves in one job.
- A server without Range or Content-Length (`NeedsFetch`) has every file staged whole with `io.fetch` to
  measure it, which costs the files' bytes at open.
- `containers` names `http` only. A zip member URL (`<zip url>::<member or glob>`) goes through the same `io`
  calls and was not tested: a stored member would be measured by range, a deflated one staged whole.
- Nothing is padded and nothing is converted: files of another size, sample count or dtype are another array's.
  There is no canvas param, no `samples: grey` and no `dtype` param (`image-tiles-glob-krokicki-344` has the
  last two, for files of one size).
- Planes are in URL order (globs by name); there is no `key`. Two arrays pair plane for plane only if their
  files sort alike and are kept by `size` alike, which the snippet cannot check across arrays.
- The measuring is shared by the arrays of one job and of the 4 jobs (`io` objects) a process met last.
- The size list shows 40 sizes at most and says how many there are.
- Samples are exposed as stored: an RGBA file has 4 `c` planes, the alpha among them. There is no param to pick
  or drop a sample.
- A crop holds one `c` plane (the harness samples a plane per crop), so a colour image yields single-sample
  crops.
- The rules "one image" and "rows one after another" rest on what tifffile reports (`series`, `is_final`); the
  snippet was written against tifffile 2026.9.20.
- An Olympus SIS file whose metadata counts its samples as bands (series `CYXS`; see
  `image-tiles-glob-krokicki-344`) raises at open as not one image.
- No class or label is made from a folder or a table: images whose only annotation is a class per image are
  read as raw images.

## Example

`examples/s-biad598-tara-oceans-marquesas-protists-sem.yaml`: scanning electron micrographs of marine protists
(BioStudies S-BIAD598), 1,074 TIFFs in 21 leaf folders under `images/TaraOceans-STEFI_St<nnn>/`, each one
uncompressed page written by ImageGear (one strip, the rows from byte 373 in the file looked at, Orientation 1):
`uint8`, of three kinds mixed inside the folders and not separable by name. By the `size` field of the deposit's
file list (`File_list_Images registry_SEM-dataset_Tara-Oceans_STEFI-experiment.json`): 743 files of 3,934,581
bytes (RGB 1024 x 1280), 329 of 15,731,061 bytes (RGB 2048 x 2560) and 2 of 5,247,599 bytes (grey 2048 x 2560).
There is no label (one taxon per image, in the registry table) and no voxel size.

The example binds one of the 21 folders, `St125_0-sur_5-20__031` (71 files), as three raw arrays over the same
glob: `zcyx` (40, 3, 1024, 1280), `zcyx` (30, 3, 2048, 2560) and `zyx` (1, 2048, 2560), if the headers agree with
the file list's byte sizes, from which the three `planes` are taken. It binds one folder and not 21 because of
the host (see "Known limits"). The whole deposit is the same three arrays over the 21 folder globs, with `planes`
743, 329 and 2 by the file list.

**`harness smoke` of the example binding did not pass where the snippet was written**, and neither did a crop:
every run ended on a request that the route to ftp.ebi.ac.uk refused four times in a row, not on an error of the
snippet. Over all 21 folders, four files at once: `RemoteProtocolError: Server disconnected without sending a
response` after 185,902,988 bytes (177 files), then `ProxyError: 502 Bad Gateway` after 120,891,276 bytes. Over
two folders and over this one, one file at a time, minutes after those runs: `ProxyError: 502 Bad Gateway`
after 2 files and before the first. The real-data test of this snippet is therefore the worker's.

What was checked on the data:

- One folder measured whole, one file at a time: the 58 files of `St125_1-dcm_5-20__032` bound without params
  fail with the size list `size: [3, 1024, 1280], planes: 37 (...L0816--i1.tif); size: [3, 2048, 2560], planes:
  21 (...L0829--i1.tif)`, for 60,833,644 bytes in 269 s. The file list's byte sizes say 37 and 21 for that
  folder.
- The issue's test, three plain URLs in this order: `...L0713--i1.tif` (RGB 1024 x 1280), `...L0687--i1.tif`
  (RGB 2048 x 2560), `...L0746--i1.tif` (grey). Without params the open fails with the size list (`size: [3,
  1024, 1280], planes: 1 ...; size: [3, 2048, 2560], planes: 1 ...; size: [1, 2048, 2560], planes: 1 ...`) for
  3 MiB. With `size`, the three arrays open as (1, 3, 1024, 1280), (1, 3, 2048, 2560) and (1, 2048, 2560); the
  small plane read first and the large one after it raise nothing, and all three planes equal `tifffile`'s
  decoding of the files fetched whole. A 256 x 256 box of the large file (`c` 1, rows 1500 to 1756, columns 2000
  to 2256) equals the same box of the file and cost 3 MiB, the blocks of its rows, where the file is 15.7 MB.
- Files made for the test, over a local range server through the harness loader: a folder of three sizes (the
  size list and its order, `size`, `planes`, plane order, regions with negative steps, single rows, empty
  selections, index errors); strips of one row, tiles, LZW, BigTIFF, big-endian `uint16`, separate sample
  planes, `float32`, RGBA and `MINISWHITE` files against the arrays written; Orientation 0 to 8, uncompressed
  and compressed, grey and RGB, against the turned arrays; three pages, an ImageJ stack, a tifffile stack
  written with `truncate`, a palette file, a text file, an empty file and a file cut short raise at open; a
  box of a 6 MiB file costs the blocks of its rows; the second and third array of one set of URLs ask the
  server for nothing; a server that ignores Range is read through `io.fetch`; a file that fails stops the
  measuring, one at a time and four at once.

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the
commit that adds it); a binding written by the worker names a commit that contains the snippet.
