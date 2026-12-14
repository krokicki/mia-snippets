# mia-harness

The code every MIA dataset runs through: it stages a dataset's planned crops as a sparse OME-Zarr pyramid, checks
what it wrote, and turns a crop of a staged pyramid into the tensors a model takes.

Training code does not use it directly. Install [`mia-buffers`](https://pypi.org/project/mia-buffers/), whose
`BufferDataset` draws crops from a training buffer and reads them with this package:

```
pip install mia-buffers
```

A release from PyPI holds what reading needs: the pyramid reader and the tensorizers (`muvit-2d`, `muvit-nd`).
Staging data needs more, and runs from a checkout of
[mia-snippets](https://github.com/JaneliaSciComp/mia-snippets) in the environment of `harness/pixi.toml`;
`pip install "mia-harness[stage]"` adds the same libraries to an environment of your own.
