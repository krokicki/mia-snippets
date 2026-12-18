# png-hf-folder-class-i1005

The RGB PNG pictures of one folder of a Hugging Face dataset repository, one file per z plane (`zcyx`, R, G, B
as c), and the class that the folder's name stands for as a label on the same planes (`zyx`).

Written for `hf-cupofmocha-cytoal-thyroid-cytology-patches` (issue #1005): 27,496 patches of 224x224 in six
class folders (`dataset_final_6/1/1020130_row_2240_col_12768.png`), per-file objects with no archive, and the
folder's number as the only label. The Hub serves no directory index for a folder (a GET of
`.../resolve/main/dataset_final_6/1/` is 404), so `harness list` and a glob url cannot stand for the files:
`image-tiles-glob-i403` reads such a file and cannot find it, `png-image` takes one url per array, and
`jpeg-png-s3-list-class-canvas-i791` reads an S3 listing, which this host does not have.

## Where the file names come from

The Hub API lists a repository in two ways, and the snippet reads the one that `io` can read whole:

- `https://huggingface.co/api/datasets/<namespace>/<name>/revision/<revision>?expand%5B%5D=siblings` (the
  query is `expand[]=siblings`, percent-encoded) answers with one JSON document,
  `{"_id": ..., "id": ..., "siblings": [{"rfilename": "<path from the root>"}, ...]}`, that names every file of
  the repository at that revision. It has a Content-Length and no paging, so one `io.fetch` takes it (1.7 MB
  for the 27,498 files of the repository above), and every array of a binding shares it. **This is the url.**
- `https://huggingface.co/api/datasets/<namespace>/<name>/tree/<revision>/<folder>` lists one folder in pages
  of at most 1000 entries (a larger `limit` is refused), and names the next page in a `Link: <...>; rel="next"`
  response header only: the body is a bare array of entries with no cursor in it. `io` hands a snippet a file's
  bytes and no response header, so a snippet cannot follow this listing past its first page; it is not read.

Both give the same names in the same order: for each of the six folders above, the files the snippet chose were
compared with the tree API's five pages (followed outside the harness), name for name.

## What it reads

- **url**: one, the listing above. `<revision>` is a branch (`main`), a tag or a commit, as it is written in the
  url; a revision with a `/` in it is written percent-encoded. The same url goes on every array of the
  repository. No `::`. The document with the same path and no query holds `siblings` too and is read as well,
  but it also holds the repository's download count, so it changes, and is fetched again, where this one does
  not.
- **the files**: the files directly in `folder` (none in a folder below it) whose names `glob` matches, sorted
  by name as strings (by code point, which is the order the tree API lists them in); file k is plane k. A
  file's url is `https://<host>/datasets/<namespace>/<name>/resolve/<revision>/<folder>/<file name>`, each part
  percent-encoded (a name with a space or non-ASCII characters is read). The Hub redirects it to its storage
  (`us.aws.cdn.hf.co` for this repository), which the job must be allowed too.
- **the raw** (no `classes`): `zcyx`, `(files, 3, height, width)`, `uint8`: the R, G, B samples of each file as
  stored. Height and width are those of the folder's first file, from its IHDR chunk. Every file must be a PNG
  of 8-bit RGB samples (colour type 2) of that size; one that is not (another size, grey, a palette, alpha, 16
  bits, no PNG at all) raises when its plane is read and says what it is.
- **the label** (`classes` given): `zyx`, `(files, height, width)`, `uint8`, every pixel of every plane the id
  that `classes` gives the folder's name. It reads the listing and the first file's header (for the size), and
  no other file.
- `access` is `plane`; `voxel_size_nm` is None (a PNG states no pixel size; pHYs is a print density).

`open_array` fetches the listing and the first file of the folder, nothing else. `read` returns the region it
is asked for: a raw plane costs its file, fetched whole (two requests to the Hub and two to its storage, tens
of kB) and decoded once, and the last plane is kept, so the three channels and the patches of one picture cost
one decoding.

## Params, and how each is chosen

None needs `harness describe`: bind without a param and the error of `harness smoke` says what the repository
offers.

- `folder` (needed): the folder's path from the repository's root, e.g. `dataset_final_6/1` (`/` for the root).
  Bound without it, or with a folder that holds only folders, the error lists every folder that holds files:
  `the repository holds 27498 files in 7 folder(s): '/ (the root)' (2 files: gitattributes x1, md x1),
  'dataset_final_6/1' (4569 files: png x4569), 'dataset_final_6/2' (4727 files: png x4727), ...`. Each class
  folder is an array of its own.
- `glob` (optional, default `*.png`): fnmatch pattern over the names directly in the folder, case-sensitive.
  Needed where the folder holds PNGs that are no planes of the array (a copy, a preview) or pictures named
  otherwise. A glob that matches nothing lists the folder: the number of files, the first names, the name
  endings.
- `count` (optional): the number of planes the array must have; open fails on another number with the same
  list. smoke's `shapes` gives it.
- `classes` (on a label): folder name -> class id, 1 to 255. The folder's name is the last part of `folder`
  (`1` for `dataset_final_6/1`), which is where a deposit of class folders keeps a picture's class. Names are
  compared as text, so `{'1': 1}` and `{1: 1}` say the same. Give the same mapping on the label of every
  folder; the snippet takes the id of its own folder, and a folder the mapping does not name raises with the
  folder's name and the names it holds. Leave it out on a raw. The label takes the url, `folder`, `glob` and
  `count` of the raw it pairs with.

## What the example was tested on

`examples/hf-cupofmocha-cytoal-thyroid-cytology-patches.yaml` binds the six folders, each as a raw and its
label:

| folder | class | planes | params beside `folder` |
|---|---|---|---|
| `dataset_final_6/1` | I, id 1 | 4,569 | `count: 4569` |
| `dataset_final_6/2` | II, id 2 | 4,727 | `count: 4727` |
| `dataset_final_6/3` | III, id 3 | 4,565 | `count: 4565` |
| `dataset_final_6/4` | IV, id 4 | 4,478 | `count: 4478` |
| `dataset_final_6/5` | V, id 5 | 4,467 | `glob: '*[0-9].png'`, `count: 4467` |
| `dataset_final_6/6` | VI, id 6 | 4,689 | `count: 4689` |

Folder 5 holds 4,468 files; `1020195_4480_24640_6_6 - 副本.png` ("copy") is byte for byte
`1020195_4480_24640_6_6.png` and is left out by the glob (every other name ends in a digit before `.png`).

`harness smoke` on the example: `ok`, raws `[n, 3, 224, 224]` and labels `[n, 224, 224]` for the six counts
above, 2,219,709 bytes fetched (the listing and the six first files). `harness crop --n 4` and `harness verify`
passed on it as well (4 crops of 4 ok, with a record that names a licence).

Read back through the snippet and compared, sample for sample, with a separate download and decode (pypng) of
the file at the same place in the tree API's listing: planes 0, 999, 1000, 1001, 2500 and the last of each of
the six folders (999 and 1000 are the last file of the tree API's first page and the first of its second), the
record's sample file (plane 0 of folder 1, range [27, 255]), a file of the third name form
(`1020130_x_58624_y_14592.png`), and the planes on both sides of the copy left out of folder 5: 39 planes, with
a box of each channel as well. A read of planes 998 to 1001 of folder 1 in one box gave the same four planes.
Every label plane read held the folder's id at every pixel. With the default glob the copy itself
(`... - 副本.png`, a space and non-ASCII characters in its url) read equal to its download too.

The headers of 353 files were read while the snippet was written (the first and last of each form of file name
in each folder, and 30 at random from each): all are 8-bit RGB PNGs of 224x224, not interlaced. The other
27,143 were not looked at.

## Known limits

- **One size per folder, checked plane by plane.** Only the first file's header is read at open. A file of
  another size, or one that is not an 8-bit RGB PNG, raises when its plane is read, and nothing is padded,
  cropped or converted; leave such a file out with `glob`, or use a reader with a canvas.
- **The label is a class of the whole picture**, the same id at every pixel of every plane of a folder. It
  outlines nothing.
- **The folder's name is the class.** `classes` maps the last part of `folder` and nothing else; a deposit that
  keeps the class elsewhere (a table, a part of the file name) needs another snippet.
- **The whole repository's listing is fetched** for one folder: about 62 bytes a file here, so 1.7 MB for
  27,498 files, once per job and binding. A repository of millions of files has a listing of hundreds of MB,
  and nothing was tested on one.
- **A branch moves.** With `<revision>` a branch, the planes are the files of its head at the time of the open,
  and `count` notices only a changed number. Write a commit in place of the branch to pin the listing and the
  files together.
- **A plane is four requests**: the file's url redirects to the Hub's storage, and `io.fetch` asks for the
  validators and then the file. The Hub limits anonymous file requests (3000 in five minutes when this was
  written), which is 1500 planes in five minutes. `harness fetch` stages the listing, not the pictures: they
  are fetched as planes are read.
- **Datasets only.** The url must be a dataset repository's (`/api/datasets/...`); a model or a space has other
  urls. A gated or private repository needs a token, which `io` does not send.
