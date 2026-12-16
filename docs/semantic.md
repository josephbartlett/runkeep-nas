# Local semantic search

The optional text index uses the [all-MiniLM-L6-v2 model](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2) on the CPU. The graph and tokenizer are pinned to [revision 1110a243](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/tree/1110a243fdf4706b3f48f1d95db1a4f5529b4d41). They are separate downloads under the model's own license. No files are fetched when Runkeep starts, archives evidence or searches.

1. In a compatible virtual environment, install `python -m pip install ".[semantic]"`.
2. In a private model directory outside the archive, place [tokenizer.json](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/1110a243fdf4706b3f48f1d95db1a4f5529b4d41/tokenizer.json) and [model_qint8_arm64.onnx](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/resolve/1110a243fdf4706b3f48f1d95db1a4f5529b4d41/onnx/model_qint8_arm64.onnx). Keep their original filenames. Runkeep checks both SHA-256 digests before loading them.
3. Build the index locally on the storage host, then query it.

```sh
runkeep-nas --vault ../demo-vault --model ../model index
runkeep-nas --vault ../demo-vault --model ../model find --semantic "where did the browser run out of disk space?"
```

Re-run `index` after ingestion. Existing vectors are skipped. Search reports how many matching records remain unindexed. Ranking uses cosine similarity over the first 256 tokens of the note, tags, filename, project, run and any opted-in text. Give important screenshots a useful caption. Similarity values are rankings, not probabilities. The simple scan is intended for a small archive.

A default gateway needs no model dependencies. To enable remote semantic queries after testing on the device, include the extra in the isolated environment, place verified files in a root-owned directory, index the vault as its unprivileged owner, and pass the fixed `--model` path before `gateway` in a reviewed profile. Do not let clients supply a model path.
