# The two films

Two short films of Nadi are made here, both from the real page in `web/` and both with made-up data only:

| Film | Shape | Where its script is | What it is for |
|---|---|---|---|
| Demo | 16:9, 1920×1080, 38 s, silent | `dev/demo/stage.js` | The video at the top of the README until version 1.4: a calm walk through the page with a pointer |
| Trailer | 9:16, 1080×1920, 30 s, with sound | `dev/trailer/stage.js` | A vertical clip for social media |

## How it works

Nothing is screen-recorded. The page runs inside iframes on a "stage" page in headless Chromium, and
every frame is drawn on its own, so a run always gives the same film.

| File | What it does |
|---|---|
| `record.mjs` | Serves `web/` and the stages from a local port, steps the stage one frame at a time, pipes the pictures into ffmpeg |
| `shim.js` | Added to the page as it is served (the files in `web/` are not changed). Gives the page a clock that only moves when the stage says so, and answers its live stream and history requests with demo data |
| `story.js` | The made-up server's readings second by second: calm, a big job that heats the CPU, a cool-down |
| `build_data.py` → `demo-data.json` | The made-up server itself (names, services, history), built from `dev/mock_server.py` |
| `stage.html`, `stage.js` | The trailer: camera, words, timing |
| `../demo/stage.html`, `../demo/stage.js` | The demo: camera, pointer, clicks, words, timing |
| `../demo/finish.sh` | Makes the small files in `docs/media/` from the recorded demo |
| `audio.py` | The trailer's soundtrack, made from sine waves and noise |

No real server is contacted at any point.

## What you need

- Node 18 or newer, and `playwright-core` with its Chromium, in any folder outside this repository:
  `mkdir ~/pw && cd ~/pw && npm install playwright-core@1.66.0 && npx playwright-core install chromium`
- ffmpeg
- For the demo's looping preview: `img2webp` and `webpmux` (the `webp` package)
- For the trailer's sound: Python 3 with numpy

## The demo (the earlier README video)

```sh
node dev/trailer/record.mjs --film demo --pw ~/pw --crf 12 --out dev/trailer/out/nadi-demo-master.mp4   # about 6 minutes
dev/demo/finish.sh                                                                                      # writes docs/media/
```

`finish.sh` writes `docs/media/nadi-demo.mp4` (kept under 10 MB, the most GitHub takes when a video is
dropped into a README), `nadi-demo-poster.jpg` and `nadi-demo-preview.webp` (a short loop that plays by
itself wherever an image can go).

## The trailer

```sh
node dev/trailer/record.mjs --pw ~/pw                    # about 9 minutes, writes out/nadi-trailer-silent.mp4
python3 dev/trailer/audio.py                             # writes out/nadi-trailer-audio.wav
ffmpeg -i dev/trailer/out/nadi-trailer-silent.mp4 -i dev/trailer/out/nadi-trailer-audio.wav \
  -c:v copy -c:a aac -b:a 256k -shortest -movflags +faststart dev/trailer/out/nadi-trailer.mp4
```

## While you work on a film

```sh
# single frames instead of a video, at 12 frames a second so it is quick (demo only), with the time burnt in
node dev/trailer/record.mjs --film demo --pw ~/pw --fps 12 --hud --shots 5,14.5,31.2 --dir /tmp/shots
```

Other options are listed at the top of `record.mjs`. The recorder ends with "no page errors" or a list
of what the page complained about.

## Changing the made-up server

```sh
python3 dev/trailer/build_data.py
```

It refuses to write the data if it holds an address other than the demo's two, an e-mail address or a
home folder other than `/home/user`. If the machine you record on has names that must never appear in a
film, list them in a file of your own outside this repository and run it with
`NADI_PRIVATE_WORDS=<that file>`: the build then refuses those too.

`out/` is not in git: the recordings are large and can be made again.
