# tiff-volume-per-timepoint-hf-repo-i1391

Reads a time-lapse of volumes that is kept as **one TIFF per time point in one folder of a Hugging Face Hub
dataset repository**, and presents it whole as one `tzyx` array in the files' own type: frame `t` is the t-th
file of the folder, plane `z` the z-th page of that file.

It was written for `gently-project/gently-perception-benchmark` (diSPIM time-lapses of *C. elegans* embryos):
105 folders `data/volumes/embryo_<N>/`, each with 10 to 766 files `embryo_<N>_<YYYYMMDD>_<HHMMSS>.tif`, 12,921
files and 311.5 GB in all. Every file is a tifffile "shaped" TIFF of 23 to 49 MB whose description states
`{"shape": [1, 50, 512, 1024]}` and names no axis (tifffile axes `QQYX`): 50 grey int32 pages of 512 x 1024,
deflate-compressed in strips of 64 rows. The readers that existed read one file of it as one time point
(`tiff-shaped-axes-i1043`), joined the planes of consecutive files along z (`tiff-timelapse-stacks-http-glob-i938`)
or took single-page files only (`tiff-grey-hf-repo-csv-points-i1130`).

## The url

One url, the Hub's repo-info document:

```
https://huggingface.co/api/datasets/<owner>/<repo>?expand[]=siblings&expand[]=sha
https://huggingface.co/api/datasets/<owner>/<repo>/revision/<revision>?expand[]=siblings&expand[]=sha
```

It is a JSON object whose `siblings` name every file of the repository (`{"rfilename": <path>}`) in one answer
and whose `sha` is the commit they are of. A Hub repository has no directory index (a GET of
`resolve/<revision>/<folder>/` is 404), so `io.list` and a glob url cannot stand for its files. A file's url is
`<origin>/datasets/<owner>/<repo>/resolve/<sha>/<path>`: the commit the listing states, so the files are those
the listing names. Name a revision in the url (a commit id) so that the listing cannot change under a binding.

## Params

| param | how it is chosen |
|---|---|
| `glob` | fnmatch pattern over the whole path of a file in the repository (case-sensitive, `*` crosses `/`) that takes the TIFFs of **one folder**: `data/volumes/embryo_1/*.tif`. One array per folder. Open without it (or with one that matches nothing) raises an error that lists every folder of the repository that holds TIFFs, with the number in each: choose from that. A glob that matches files of several folders raises with those folders. |
| `count` | the number of frames the array must have: the number of files the glob matches, which smoke's `shapes` gives (and the error of a wrong count). Open fails on another number, so a repository that gained or lost a file is noticed instead of shifting the frames. Give it with a reason. |

Neither needs `harness describe`: the errors of this snippet state what the repository and its files hold.
There is no `axes` param. What the axes are follows from what this snippet reads (below), and a file that is
something else raises.

## The order of the frames

The frames are in the order of the **time stamp that ends each file's name**, `<name>_<YYYYMMDD>_<HHMMSS>.tif`:
the date and time the frame was taken, read as a date and compared as one. It is never the names sorted as text
and never the order of the listing. For the dataset this was written for, the record and the dataset card say that
the time point index is the order of the time-stamped files of the embryo's folder.

A series is established only where the names say it, so each of these raises, naming the files:

- a matched file whose name does not end in such a stamp, or ends in digits that are no date and time;
- files of more than one folder, or with different names before the stamp (two series in one folder);
- two files with the same stamp.

## The files

Each file is one volume of one time point, as tifffile writes an array without axis names: a description
`{"shape": [...]}` on the first page (the older `shape=(...)` form is read too) and one grey page per plane (one
sample per pixel, an integer or float type, min-is-black). The stated shape ends in the page's height and width;
the axes before them count the pages, **at most one of them is longer than 1, and that one is z**. A leading 1 is
the file's own single time point, not an axis of the array: `[1, 50, 512, 1024]`, `[50, 512, 1024]` and
`[512, 1024]` (one plane) are read; `[2, 50, 512, 1024]` (several time points or channels in one file), colour
pages, an ImageJ stack and an OME-TIFF raise with what the file states. The description is what says how many
pages a file has without the file being read to its end, which is why this snippet asks for it.

The array's shape and type are the first file's. Every other file is checked when a read first opens it (its
first page and description), and every page read against the file's first page: a frame of another shape or type
raises, naming the frame; nothing is cut, padded or converted.

## Voxel size

The TIFFs of the dataset carry no calibration. Where the folder of the frames holds an `annotations.json`, the
voxel size is read from it: `voxel_size_um`, three positive numbers in the order that `voxel_size_source.axes`
states (`ZYX`), in micrometres. For the dataset this was written for that is y and x 162.5 nm in every folder
and z between 670 and 1082 nm, depending on the embryo.

Where the document also gives sizes for ranges of time points (`voxel_size_um_by_timepoint`: the scan range was
changed during the run of `embryo_34` and `embryo_44`), an axis whose size is not the same in all of them has
**no entry**: an array has one size per axis, and those two arrays report y and x only. A folder without the
document, or a document that does not state the size in this form, gives `None`. Nothing else is read from the
document: not `total_timepoints`, not `volume_shape` (which is stale in four folders of the dataset, the files
being 512 x 1024 there as everywhere) and no annotation.

## What a read costs

- **Open**: the listing (one whole-file fetch, 1.4 MB for the dataset above, once for all the arrays of a job),
  the folder's `annotations.json` and the first file's first 1 MiB block (its first IFD and description). No
  pixel is read.
- **Read**: `access` is `frame`. A region names one frame, so a read takes one file. tifffile writes each
  page's IFD in front of the page's compressed strips, so the IFD of page z is found only by following the chain
  through the pages before it: a read costs **the file up to the last page under its box**, and of the pages
  under the box only the strips that hold the box's rows are decoded (4 of a page's 8 strips for a box of 256
  rows). The part of the file up to that page is asked for at once (io fetches it in pieces of 8 MiB, several at
  a time) from an estimate that takes the pages to be of about one size, instead of one request per IFD; what
  the estimate misses is read as it is come to. On the dataset: planes 20 to 27 of a 24 MB file cost 13.6 MB in
  0.6 s, a later read of plane 49 the remaining 10.6 MB, and further crops of the same frame nothing.
- A host that serves no ranges (`NeedsFetch`) has the file staged whole with `io.fetch`.
- A `t` given as a range reads its files one after the other (the harness asks for one frame a read).

A read that fails inside tifffile while it parses a page (the byte cap, a refused host) is raised as itself:
tifffile would log it and go on with half a page.

## Known limits

- Hugging Face Hub **dataset** repositories only (`/api/datasets/...`), through the repo-info document; no plain
  file urls and no glob urls. The listing is one answer; a repository so large that the Hub leaves files out of
  it is not detected (`count` then fails, if the binding has one).
- The order of the frames is taken from the time stamp in the names and from nothing else. Files named with a
  running number, or stamped in another form, are another reader's.
- Files written with a single IFD for all pages (tifffile's `truncate`), or cut short, are found when a read
  asks for a page that is not there, not at open. A file that holds further pages after those its description
  states is read as the stated ones.
- Resolution tags of the TIFFs are not read (the dataset's are 1/1 with no unit).
- The stage annotations of the dataset (`stage_transitions` in `embryo_[1-8]/annotations.json`: the first time
  point of each developmental stage) are a class per time point with no pixels. This snippet does not read
  them; whether a whole-frame class label is wanted is a person's decision (issue 1391).

## Tested on

`examples/gently-perception-benchmark-celegans-embryo.yaml`: the 105 folders as 105 raws, 12,921 frames.

```
harness smoke: ok, 105 raw arrays, each (t, 50, 512, 1024) int32 with t = 10 .. 766 (sum 12,921),
               no warnings, no errors, 110,100,480 bytes fetched
harness crop --n 4: made 4, no rejections, no warnings, 134,727,600 bytes fetched
```

Reads of frame 0 of `embryo_1` (single planes, a box 32 planes deep, negative steps, single rows and pixels, the
whole frame) are equal to tifffile's read of the downloaded file, and a crop of `embryo_37` frame 283 to the same
box of its downloaded file.
