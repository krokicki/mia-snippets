# tiff-osf-folder-class-table-i1531

Single-page grey TIFF files of one size in the folders of an OSF project (osf.io), one file per z plane (`zyx`),
and, as a label on the same planes in the same order, the class of the folder each file lies in, which the
project states in a text table per top folder.

Written for `osf-udtqp-pshg-tiss-collagen-shg` (issue #1531): PSHG-TISS, 241 regions of interest (ROI) of
breast, skin and thyroid tissue in five tissue folders, each ROI a folder with one TPEF image and 2 x 10 SHG
images (`BSHG/`, `FSHG/`, polarization angles p0 to p180), all 512x512 uint8, and a class per ROI in
`<tissue folder>/<tissue folder>.txt`.

`tiff-osf-folder-canvas-mixed-dtypes-i1069` reads the same images but has no label, and its glob crosses `/`, so
it lists every folder below the pattern's literal beginning: here the `Results/` folder of each `BSHG/` and
`FSHG/` (98 computed float32 maps each, not bound), which made one pattern over the project pass its limit of
200 listing pages and forced 90 arrays. This snippet lists only the folders the pattern names.

## What it reads

- **url**: one, the page of a project's storage, `https://osf.io/<node>/files/<provider>`
  (`https://osf.io/udtqp/files/osfstorage`). The page lists nothing (it is the OSF web app's shell); the snippet
  reads `<node>` and `<provider>` from it and asks the API for the listing of the storage's root,
  `https://api.osf.io/v2/nodes/<node>/files/<provider>/`. The page is fetched too, so that the harness has the
  bound url's validators. The API's listing of the storage or of one folder
  (`https://api.osf.io/v2/nodes/<node>/files/<provider>/<folder id>/`) is taken as the url as well, for a record
  whose hosts include `api.osf.io`. No `::`: the pattern goes in `glob`.
- **the listing**: one request to the API per folder (and per 100 entries of one; `links.next` is followed).
  The folders of one level are listed four at a time. A folder is listed only when its name matches the
  pattern's part for its level and the pattern has a part for a deeper level, so nothing at or below the level
  of the files is listed, nor a folder beside the pattern's.
- **the files**: single-page TIFFs with one sample per pixel (YX), any compression tifffile reads, all of the
  first file's height, width and sample type. A file is read from the `links.upload` url of its listing entry
  (its storage url on `files.de-1.osf.io`, which redirects to the object storage); an entry without it from
  `links.download`.
- **the order**: by path, with runs of digits compared as numbers: `breast_HE_2` before `breast_HE_10`, `BSHG`
  before `FSHG`, `p0, p20, ..., p180`. It is the order of the raw and of its label, which are made of the same
  listing with the same glob. The record has no time and no depth: z is a file index, each plane an image of
  its own.
- **without `classes`**: `zyx`, `(files, height, width)` in the first file's sample type, `access` `plane`
  (a file is fetched whole when its plane is read; the last plane read is kept), `voxel_size_nm` None (the files
  are ImageJ TIFFs with 1 pixel per cm, which is what ImageJ writes when there is no calibration). Open reads
  the listing and the first file's header. A file of another size or type raises when its plane is read, with
  its name and what it is; nothing is padded, cropped or converted.
- **with `classes`**: a `zyx` uint8 label of the same shape. Plane k is one id over the whole plane: that of the
  class of the folder `<B>` for file k at `<A>/<B>/...` (the folder two levels below the bound folder: the
  TPEF file lies in it, the SHG files one folder further down). The class is looked up in `<A>/<A>.txt`, the
  text file named as the top folder and lying in it, which the listing of `<A>/` names. Its lines are
  `<B> - <class>`: the line is split at its first hyphen that stands between spaces (class strings such as
  `in-situ carcinoma` keep theirs), spaces, tabs and the CR of CRLF line ends are stripped, blank lines (they
  part the groups) are skipped. A line that is not of this form raises with its number; so does a folder given
  two classes. Open reads the listing, the tables of the top folders that have matched files and the first
  file's header (for the height and width). A label read asks for no file, so `access` is `chunk`: a box costs
  nothing.

## Params, and how each is chosen

None needs `harness describe`: bind without a param, or with a wrong one, and the error says what there is.

- `glob` (needed): the pattern of the array's files over their paths below the bound folder. One fnmatch part
  per level, separated by `/`; `*`, `?` and `[...]` match inside one name and never cross `/` (unlike the glob
  of `tiff-osf-folder-canvas-mixed-dtypes-i1069`), so the number of parts is the depth of the files:
  `*/*/*_TPEF.tif`, `*/*/[BF]SHG/*_[BF]SHG_p*.tif`, `skin tissue unstained/*/*_TPEF.tif`. Bound without it, the
  error lists the folders and files of the bound folder; bound with `*/*`, `*/*/*`, ... and matching nothing (or
  with a wrong `count`), it states for every level the folders and files that the listed folders hold, with the
  first names, and how many the part for that level matches. The record's `path_pattern` of an array is such a
  pattern when it is given from the storage's root. A raw and its label take the same glob.
- `classes` (makes the label): class string -> id, 1 to 255; 0 is "no class" to the harness and is not used.
  Bound with `classes: {}`, the error lists every class string that the tables give the matched files, with the
  number of folders and files of each; choose an id for each. A mapping that leaves one out raises with the same
  list, as does a matched file whose folder has no line in its table (the folders are named, and what the table
  names). Several strings may share an id; strings the matched files do not have are ignored, so one mapping
  serves the arrays of several tissue folders.
- `count` (optional): the number of planes the array must have; open fails on another number. smoke's `shapes`
  gives it.

## Known limits

- **The listing is slow, because the API limits requests.** `io.fetch` asks for a page's length before the page,
  so a folder costs api.osf.io two requests. While this snippet was written the API answered 429 (naming no
  wait) after some 450 requests in four minutes, and from then on let through about 17 folders a minute; the
  harness waits and asks again. See "Tested on" for what the whole project took. The pages are kept in the
  dataset cache; a later job with the hosts still asks for each page's length (the listing has no ETag and
  carries download counts), a job without the hosts reads them from the cache with no request. A request that
  the API refuses for 15 minutes in all fails the open; a rerun goes on from the pages already kept.
- **One size and sample type.** There is no canvas: a file that differs from the first raises when its plane is
  read. Only the first file is looked into at open, so the label does not find such a file; the raw read does.
- **Whole files.** Every file is fetched whole (`io.fetch`), two requests to files.de-1.osf.io and one to the
  object storage; it suits files of a few MB at most. `tiff-osf-folder-canvas-mixed-dtypes-i1069` found that
  host to refuse requests (429) for about five minutes after 100 to 190 of them.
- **The class table's place and form are fixed**: `<A>/<A>.txt`, lines `<folder> - <class>`, the folder being
  the one directly below `<A>`. A table elsewhere, or keyed by file name, is another snippet's.
- **A plane's label is its class everywhere**, also where the image is dark: it says which tissue class the
  ROI is, not where anything is.
- At most 3000 listing pages an open; no colour, no multi-page files.
- A host whose stated length is not the file's: `dataset info.txt` in this project is announced as 6057 bytes
  and sent as 6056, which `io.fetch` refuses. It is not a TIFF and no table; no file the binding reads does it.

## Tested on

`examples/osf-udtqp-pshg-tiss-collagen-shg.yaml`: raws and labels `zyx (4820, 512, 512)` (SHG) and
`zyx (241, 512, 512)` (TPEF), uint8; see its reasons for the counts per tissue folder and class.

- `harness smoke` on the whole binding, with an empty cache: ok, 39 minutes, 13 MB, nearly all of it the 729
  folder listings (root, 5 tissue folders, 241 ROI folders, 482 BSHG/FSHG folders) that the four arrays share,
  at the pace the API allowed (see the limits). Its two warnings are `label N: record has no dtype for role
  'label'`: the record describes no label array. Run again on that cache with all hosts: ok, 19 minutes and
  0 bytes, the time being the API's pace for the 729 requests for the pages' lengths. With the listing in the
  dataset cache and the API's hosts withheld, the four arrays open in 8 seconds with no request to the API.
- The label ids of all 4820 + 241 planes equal the ids from the five tables downloaded from their
  `osf.io/download/` links and parsed separately. Every ROI folder has a line in its table.
- One file of each of the 14 file lengths the listing states (10 SHG, 4 TPEF) was read whole through the snippet:
  512x512 uint8. Plane 0 of the SHG array is the record's sample (`breast_HE_1_BSHG_p0.tif`): 0..255, mean 7.69,
  55% zeros, as the record measured. `thyroid_HE_1_TPEF.tif`, read whole and as a 256x256 box, equals the file
  downloaded separately and decoded by tifffile.
- The errors of a missing glob, a glob that matches nothing (also one that names a `Results/` folder), a wrong
  `count`, `classes: {}`, a mapping that leaves a class out or gives id 0, and a label glob over files that lie
  above the ROI level were raised on the project and read.
- A synthetic project through the loader with an `io` of local files (not part of the repository: a pull request
  adds one snippet directory and nothing else): listings of several pages, every plane equal to its file, the
  order `r_1, r_2, r_3, r_10, r_11`, a table with a BOM, CRLF, blank lines, spaces around the hyphen and a class
  with a hyphen in it, and the errors of a file of another size and of another sample type, of ROI folders
  without a line, of a missing table, of a line of another form and of a folder given two classes.
