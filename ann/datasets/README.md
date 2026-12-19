# ANN datasets

Downloaded datasets are kept out of Git. Fetch the official TEXMEX SIFT-small
archive with:

```bash
cd ann/datasets
./download_siftsmall.sh
```

The script downloads
`ftp://ftp.irisa.fr/local/texmex/corpus/siftsmall.tar.gz`, verifies the official
MD5 `0b8324a7a82d7f2663d7dcbd57642df7`, and extracts it under
`ann/datasets/siftsmall/`.
