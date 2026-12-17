#!/usr/bin/env bash
# Turns the recorded demo (the big master file) into the small files the README used until version 1.4, in docs/media/:
#
#   nadi-demo.mp4           the film: 1920x1080, H.264, no sound, under 10 MB
#                           (10 MB is the most GitHub takes when a video is dropped into a README)
#   nadi-demo-poster.jpg    one frame of it
#   nadi-demo-preview.webp  a short silent loop of the highlights, 960 px wide, that plays by itself
#                           wherever an image can go
#
#   dev/demo/finish.sh [master.mp4]      default: dev/trailer/out/nadi-demo-master.mp4
#
# Needs ffmpeg, and img2webp + webpmux (from the "webp" package) for the loop.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
MASTER="${1:-$ROOT/dev/trailer/out/nadi-demo-master.mp4}"
OUT="$ROOT/docs/media"
LIMIT=9500000                      # bytes; a little under GitHub's 10 MB
POSTER_AT=2.2                      # seconds: the whole page, with the opening line
# the loop: start and length of each piece (seconds of the film), and how much faster it plays
PIECES=("0.9 1.9 1" "9.3 3.0 1" "13.5 4.6 1.5" "30.5 1.5 1" "33.3 2.2 1")
LOOP_FPS=20
LOOP_WIDTH=960
LOOP_QUALITY=80

[ -f "$MASTER" ] || { echo "No master file at $MASTER. Record it first (see dev/trailer/README.md)." >&2; exit 1; }
mkdir -p "$OUT"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

size() { stat -f %z "$1" 2>/dev/null || stat -c %s "$1"; }
COMMON=(-an -c:v libx264 -preset veryslow -profile:v high -pix_fmt yuv420p -bf 3
  -colorspace bt709 -color_primaries bt709 -color_trc bt709 -color_range tv -movflags +faststart)

echo "== the film"
# First by quality. If that is too big for GitHub, again in two passes at the bitrate that fits.
ffmpeg -y -loglevel error -i "$MASTER" "${COMMON[@]}" -crf 19 "$WORK/film.mp4"
if [ "$(size "$WORK/film.mp4")" -gt "$LIMIT" ]; then
  SECONDS_LONG="$(ffprobe -v error -show_entries format=duration -of csv=p=0 "$MASTER")"
  KBPS="$(awk -v b="$LIMIT" -v s="$SECONDS_LONG" 'BEGIN { printf "%d", b * 8 / s / 1000 * 0.97 }')"
  echo "   too big by quality alone; two passes at ${KBPS} kb/s"
  ffmpeg -y -loglevel error -i "$MASTER" "${COMMON[@]}" -b:v "${KBPS}k" -pass 1 -passlogfile "$WORK/pass" -f mp4 /dev/null
  ffmpeg -y -loglevel error -i "$MASTER" "${COMMON[@]}" -b:v "${KBPS}k" -pass 2 -passlogfile "$WORK/pass" "$WORK/film.mp4"
fi
[ "$(size "$WORK/film.mp4")" -le "$LIMIT" ] || { echo "The film is still over $LIMIT bytes." >&2; exit 1; }
mv "$WORK/film.mp4" "$OUT/nadi-demo.mp4"

echo "== the poster"
ffmpeg -y -loglevel error -ss "$POSTER_AT" -i "$MASTER" -frames:v 1 -q:v 2 "$OUT/nadi-demo-poster.jpg"

echo "== the loop"
n=0
for piece in "${PIECES[@]}"; do
  set -- $piece
  ffmpeg -y -loglevel error -ss "$1" -t "$2" -i "$MASTER" \
    -vf "setpts=PTS/$3,fps=$LOOP_FPS,scale=$LOOP_WIDTH:-2:flags=lanczos" "$WORK/$(printf 'p%02d' "$n")-%04d.png"
  n=$((n + 1))
done
img2webp -loop 0 -lossy -q "$LOOP_QUALITY" -m 6 -d "$((1000 / LOOP_FPS))" "$WORK"/p*.png -o "$OUT/nadi-demo-preview.webp" >/dev/null

echo
ffprobe -v error -show_entries stream=codec_type,codec_name,width,height,r_frame_rate,nb_frames -show_entries format=duration -of compact "$OUT/nadi-demo.mp4"
for f in nadi-demo.mp4 nadi-demo-poster.jpg nadi-demo-preview.webp; do printf '%10d bytes  %s\n' "$(size "$OUT/$f")" "docs/media/$f"; done
webpmux -info "$OUT/nadi-demo-preview.webp" | grep -E "Canvas size|Number of frames|Loop Count" || true
