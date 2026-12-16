# png-table-paths-krokicki-563

Reads a deposit of PNG files that are named by the rows of a **TSV (or CSV) table of paths** as one array, **one
file per z plane, in the table's row order**: `zyx` for grey files, `zcyx` for colour ones. It is for a deposit
with too many folders to list (348 here; the host's directory listings answer 502 or come back empty) that ships
a table of its files, where the paths hold spaces or other characters that a url cannot hold as they are.

- **URL.** One plain url: the table, a text file with a header line (UTF-8). No glob, no zip member. No directory
  is listed; a file's url is `base` plus the row's path, percent-encoded.
- **`column`** (needed). The header of the column that holds each file's path, e.g. `Files` for rows like
  `Princeton_Data/Dataset_C/10/20232103 ZF 15 mins 28.5 C.nd2-0-26.png`. Left out or wrong, the error lists the
  table's columns and its first row.
- **`base`**. The url of the folder the paths are relative to, ending in `/`. The default is the table's own
  folder. A table often lies inside the folder its paths begin with: this one is
  `.../Files/Princeton_Data/file_list.tsv` and its paths begin with `Princeton_Data/`, so `base` is
  `.../Files/`. When the first file answers 404, the error lists the table's folder and those above it and names
  the likely one (the folder above the one the paths begin with). `base` is a url, written as urls are; it comes
  from the binding, never from the table.
- **File urls.** A path is written in the table as the file is named, not percent-encoded. It is split at `/`
  and every part is percent-encoded as UTF-8, all bytes but letters, digits and `-._~`: a space becomes `%20`,
  `+` becomes `%2B`, and a `%`, `?` or `#` in a name is encoded too (`%25`, `%3F`, `%23`), so it cannot stand for
  another character or start a query. A path with an empty, `.` or `..` part (so a leading `/`, or a url), a
  backslash or a control character raises at open, before any file is asked for: every file is below `base`.
- **Rows.** `pattern` keeps the rows whose path matches an `fnmatch` pattern, or one of a list of them;
  `exclude` leaves out the rows whose path matches one. The pattern is matched against the whole path as the
  table spells it; `*` also matches `/`, and case matters. `where` (`{column: value}` or `{column: [values]}`)
  keeps the rows whose cell in every named column is the value, or one of the values, compared as text
  (`{Incubation Temperature: "28.5"}`; quote numbers). Every row chosen must name a `.png` file (any case): a row
  that does not (here two `.nd2` files of 44 and 52 GB) raises at open, and is left out with `pattern` or
  `exclude`. That error, and the error of a selection that chooses nothing, list the folders the table's paths
  lie in with the number of rows and the file endings in each: what `pattern` chooses from.
- **Planes.** The rows chosen, in the order the table lists them, are z: plane k is the file of the k-th chosen
  row. A path that several rows name is one plane, where its first row stands. z counts files; it is not a depth.
- **`count`**. The number of files (z planes) after `where`, `pattern` and `exclude`. Open fails on another
  number, so a table that changed is noticed instead of shifting z.
- **`delimiter`**. `tab` (the default: cells are what stands between tabs, no quoting) or `comma` (a CSV, quoted
  cells allowed). Every row must have the header's number of cells; empty lines are skipped.
- **Files.** PNG of 8 or 16 bits: grey (`zyx`), or grey with alpha, RGB or RGBA, whose samples are a `c` axis in
  stored order (`zcyx`). A palette PNG or one of 1, 2 or 4 bits raises: the decoder would replace the stored
  indices by colours or rescale the values. A file is known by its first bytes, whatever its name.
- **One shape.** The first file's header decides the array: height, width, bit depth and colour type. Every other
  file must have the same, or the read of that file raises, naming it, its line of the table and both layouts.
  Nothing is padded, cropped or converted.
- **Values** are the decoder's (`imagecodecs.png_decode`), unchanged. **dtype:** `uint8` or `uint16`, by the bit
  depth. **Voxel size:** `None`: the table states none, and the five files looked at hold `IHDR`, `IDAT` and
  `IEND` chunks only (no `pHYs`).
- **Access.** `plane`: one z plane is one file, staged whole with `io.fetch` into the dataset cache and decoded
  whole (PNG is one deflate stream with row filters, so no part of it can be read alone; a 966 x 1155 file
  decodes in about 10 ms). `open_array` stages the table and the first file and reads that file's 29 header
  bytes. `read` stages the files of the planes it is asked for, one after the other. The last decoded file is
  kept, so several boxes or the `c` planes of one file decode it once.
- **Retries.** A file that fails in transit (the table or an image) is asked for again: `io.fetch` is called
  up to 8 times, 1, 2, 4, 8, 16, 30 and 30 s apart, and not again once 300 s have passed since its first call.
  In transit means one of the HTTP client's transport errors (a connection refused, dropped or cut inside a
  body, a proxy's `502 Bad Gateway` for a host that did not answer it, a timeout) or an HTTP 5xx answer, told by
  class name. `io` asks one request four times in 21 s and then gives up; this deposit's host, `ftp.ebi.ac.uk`,
  refused 21 of 45 connections in two minutes, up to seven in a row, and 2 of the 30 requests of three crop
  runs outlasted the four tries: a crop job, which needs a dozen answered, often ended early. A 404, a 429
  (`io` has waited as the host asked), `BudgetExceeded`, `HostNotAllowed` and every error of the snippet itself
  are raised at once; when the tries are used up, the host's last error is raised as it is. A try that fails
  costs no bytes of the job's cap.

## Choosing params

No param needs `harness describe`: each is chosen from the table (it is text) and from this snippet's errors.

- `column`, `delimiter`: bind without `column`: the error lists the columns and the first row. A table whose
  whole first line comes back as one column has the other delimiter, and the error says so.
- `pattern`, `exclude`, `where`: bind with `column` alone. If the table names files that are no PNG, the error
  lists them and the table's folders with their row counts; one array per folder that is a set of its own (here
  the two plates, `Princeton_Data/Dataset_C/*` and `Princeton_Data/Dataset_D/*`).
- `base`: bind without it. If the first file answers 404, the error names the likely folder and lists the others.
- `count`: the number the open array's z extent has (smoke's `shapes`), checked against what the record says of
  the deposit; a wrong `count` raises with the number chosen and the folders they lie in.

## Known limits

- The file urls are not binding urls: they are made from the table. `crop.json` and the stage's provenance name
  the table (with its validators), the binding's params and the z index, not the file; the file of plane z is
  the z-th chosen row of that table. `harness fetch` and the prefetch of `harness stage` stage the table alone;
  the files are staged when they are read. An offline job (a re-stage from the dataset cache) finds the table,
  each array's first file and every file an earlier job with that cache read, and raises `HostNotAllowed` at the
  first plane it has not.
- A file the table names and the server does not have, or one of another layout, is found when it is read, not
  at open: open reads one file. Only a read of every plane shows them all.
- The table is trusted for what exists and for the order: a file that is in a folder and not in the table is not
  read, and nothing is listed to find it. A table whose rows were reordered without changing their number keeps
  `count` and changes z; the table's validators in the provenance tell that it changed.
- Row order is the only order: there is no sorting by name or by a column. In this table the folders stand in
  string order (`10`, `10.25`, ... `9.75`), so z is not time.
- Each file costs a HEAD and a GET and is fetched whole (0.1 to 0.9 MB here), also for a small region; a region
  across many planes is read one file after the other into memory.
- A host that is down keeps a read waiting before it fails: about 4 minutes for a file whose connections are
  refused at once (8 calls of `io.fetch`, each 21 s of `io`'s own waits, and 91 s between them), and about 9
  minutes for one that does not answer at all (two calls, each four 60 s timeouts of `io`).
- PNG only, one image per file; no JPEG or TIFF, no palette, no 1, 2 or
  4 bit files. A PNG whose `tRNS` chunk makes the decoder add an alpha sample that its header does not count
  raises when read. Samples are exposed as stored (an RGBA file has 4 `c` planes); there is no param to pick one.
- `where` compares text exactly (`"25.0"` is not `"25"`), and a tab-separated table is read without quoting.
- One table per array, and one `base` for all its rows.

## Example

`examples/s-biad840-zebrafish-embryo-staging-brightfield.yaml`: BioImage Archive S-BIAD840, brightfield frames of
zebrafish embryos in two 96-well plates filmed every 15 minutes, one grey 966 x 1155 `uint8` PNG per embryo and
frame at `Princeton_Data/Dataset_{C,D}/<hours post fertilisation>/<movie>.nd2-<embryo>-<frame>.png`, named by
`Princeton_Data/file_list.tsv` (columns `Files`, `HPF`, `Incubation Temperature`; 33,410 rows, 2,636,667 B). The
binding reads the deposit as two raws from that one url: `Dataset_C` (28.5 C; 172 folders of 96 files) as `zyx`
(16512, 966, 1155) and `Dataset_D` (25 C; 176 folders of 96) as (16896, 966, 1155): 33,408 files, every PNG the
table names. The table's other two rows are the `.nd2` movies under `Princeton_Data/Raw/`, which no pattern
chooses. No labels: the annotation is an age per image (the `HPF` column and the folder name).

Tested on the deposit:

- `harness smoke` on the example binding: both arrays open with those shapes; a first run fetches the table and
  the first file of each array (2,636,667 + 822,795 + 852,230 B) and makes no listing.
- `harness crop --n 4` with two seeds (crops from planes 1449 and 4370 of `Dataset_C` and 10679 of `Dataset_D`)
  and `harness describe --binding` (the middle planes, 8256 and 8448).
- The retries, on the host as it was on 2026-12-14 (about every second connection refused, as
  `ProxyError: 502 Bad Gateway`). Without them `harness crop --n 8` ended with that error at the first plane it
  drew, after `io`'s four tries; the crop job of the pull request's first head made 7 crops from two planes and
  ended before a third. With them, two runs of `harness crop --n 8` with seeds of their own made 8 crops each,
  from three planes (5272 of `Dataset_C`, 340 and 3972 of `Dataset_D`; 13505 and 11307 of `Dataset_C`, 14189 of
  `Dataset_D`; 6.9 and 6.2 MB fetched, 68 and 94 s): 8 and 10 of their 20 and 22 requests were not answered, one
  of them not in `io`'s four tries either, and the snippet's second call got the file. `harness verify` passes
  the 16 crops on all but the licence, which the issue's record block does not carry.
- Five planes read through the snippet are equal in every pixel, whole and by box, to the same files downloaded
  apart with their urls written by hand and decoded with `imagecodecs`: `Dataset_C/10/...-0-26.png` (z 0), then
  `Dataset_C/14/...-0-42.png` (z 1536; the folder whose directory listing came back empty) and
  `Dataset_C/33/...-45-118.png` (z 9064; values 130..255, the record's near-empty frame); `Dataset_D/10/...-0-30.png`
  (z 0) and `Dataset_D/9.75/...-95-29.png` (z 16895, the table's last PNG).
- The errors a binding is written from, on the real table: no `column` (lists `Files`, `HPF`,
  `Incubation Temperature` and the first row), `column` alone (names the two `.nd2` rows and lists
  `Princeton_Data/Dataset_C/` 16512 rows, `Dataset_D/` 16896, `Raw/` 2), no `base` (404 on the first file, names
  `.../S-BIAD840/Files/` as the likely base), a pattern that matches nothing and a wrong `count`.
- On synthetic files over a local server: the percent-encoding (spaces, `+`, `%`, `#`, `?`, `&`, non-ASCII), that
  open asks for the table and one file and nothing else (no request more when none fails), runs of 503 and 502
  answers and of bodies cut short that are longer than `io`'s four tries (at open and at read), a host that stays
  down (8 calls, then its 503), the 300 s, that a 404, a 429 and the byte cap are raised at the first call, region
  reads against numpy indexing, `where`, `pattern`,
  `exclude`, `count`, a path named twice, a comma-separated table with quoted cells, paths that would leave
  `base`, RGB, RGBA, grey + alpha and 16-bit files, and the files it refuses (palette, 2-bit, not a PNG, a later
  file of another size, depth or colour type, a `tRNS` chunk).

The example binding's `snippets_commit` is the commit before this snippet's own (a binding can't name the commit
that adds it); a binding written by the worker names a commit that contains the snippet.
