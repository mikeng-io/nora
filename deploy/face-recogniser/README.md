# nora-face-recogniser

Finds every face in one still image and measures each, on the CPU, for recognition
(`docs/design/media/recognition.md`). Stateless: an image in, the faces out. It learns nothing,
keeps nothing and compares nothing; Nora's `media` area does that with what it returns, through
the `FaceFinder` port (`nora/domain/faces.py`, client `nora/media/adapters/face_finder.py`).

## What it answers

`POST /faces` with the image bytes as the body (JPEG, PNG or WebP).

| HTTP | `status` | means |
|---|---|---|
| 200 | `ok` | faces found, each measured |
| 200 | `nothing_found` | the picture was read and holds no face |
| 413, 422 | `undecodable` | not a picture it reads: `format`, `corrupt`, `empty`, `too_large` |
| 503 | `failed` | it could not look: `busy`, `timeout`, `error` |

Each face: `box` (`[x, y, w, h]` in the picture as EXIF orientation shows it), the detector's
`score`, `size` (the box's short side in pixels), `sharpness` (variance of the Laplacian over
the aligned 112×112 crop), `turn` (the nose tip along the eye line from the eyes' midpoint, as a
fraction of the eye distance: 0 facing the camera, about ±0.5 in profile) and `vector`, SFace's
128 numbers, unit length. An answer also carries `width`, `height`, `truncated` and `version`:
both models' sha256, the preprocessing version, the OpenCV version and a `fingerprint` over all
four. **Vectors with different fingerprints are never compared.**

`GET /health` answers 200 with the version once both models are verified and loaded.

## How it finds and measures

The settings of the trial that chose these models, reproduced exactly
(`test_results_match_the_trial_settings` in this service's own tests runs the trial's own code beside
it): detect on a copy whose longest side is at most 1280 px (`INTER_AREA`), YuNet score threshold
0.8, NMS 0.3, faces under 32 px dropped, SFace's own five-landmark alignment cut from the
full-resolution picture, the vector normalised. One addition: at most 64 faces are measured, the
highest-scoring, with `truncated` set, so one picture cannot ask for unbounded work.

OpenCV headless 5.1.0.95 runs both models. It is pinned exactly: a different OpenCV is a
different matcher, and its fingerprint changes. Change any setting above, the decode or the
models and bump `PREPROCESSING` in `facerec/engine.py`.

## Limits

| limit | value | where |
|---|---|---|
| body | 25 MiB, refused unread | `facerec/server.py` |
| decoded pixels | 50 MP, refused from the header before decoding | `facerec/__init__.py` |
| formats | JPEG, PNG, WebP by their first bytes; no other codec sees the input | `facerec/engine.py` |
| images at once | `FACE_CONCURRENCY` (2), each on its own engine and thread | compose |
| threads per image | `FACE_THREADS` (1) | compose |
| time per request | `FACE_TIMEOUT_SECONDS` (10), waiting for a slot included | compose |

A slot is held until its work really ends, even after its request timed out, so a slow picture
never lets more run than the cap. A picture that makes the decoder or a model fail fails its own
request with `failed`. OpenCV reads its pixel limit once, when it loads; the service refuses to
start unless a crafted header just over it is refused.

Logs carry one line per request, the answer, its reason and its time: never the bytes, a vector,
a box or a count. There is no access log, no metric and no trace. The container has a read-only
root, no volumes and no capabilities, on an internal network with no route out.

## Models

Fetched and sha256-checked at image build; see [`models/MODELS.md`](models/MODELS.md) for source,
pins and licences (YuNet MIT, SFace Apache 2.0). For tests on a workstation:

```
uv run python facerec/models.py models
```

## Tests and timing

`uv run pytest`: the three answers, every refusal, orientation, the trial match, the
fingerprint, the timeout and slot rule, and that logs carry no content. The faces in tests are
drawn by `synthetic.py`, nobody's likeness; no picture is committed.

`timing.py` prints milliseconds per image and peak memory for a few sizes and face counts. Run it
in the image with the compose limits:

```
docker run --rm --read-only --cpus 2 --memory 1g --network none -e PYTHONPATH=/app \
  -v "$PWD/timing.py:/tools/timing.py:ro" -v "$PWD/synthetic.py:/tools/synthetic.py:ro" \
  -w /tools --entrypoint /app/.venv/bin/python face-recogniser:latest timing.py
```

A run is true only of the machine it ran on.
