# Demo video

[`claim-verifier-demo.mp4`](claim-verifier-demo.mp4) — 1 min 40 s, 1280×720. Recorded from the real app on
1 Dec 2026, with the reasoning on our own Ollama server (qwen3.8:27b on Spark); nothing in it is mocked. The waiting
while claims are checked (about 3 minutes) is sped up, and the caption says so.

What it shows: adding five documents once (PDF, Word, Markdown) → setting dates and "replaces" → asking a question
without attaching anything → the question it asks when documents disagree about which is current → the answer,
labelled claims, evidence and contradictions → past checks.

The documents in `documents/` are the made-up Riverbend Learning Trust example (`verifier/testsets/leave-policy`)
saved as PDF and Word, so the video is safe to share.

## Re-recording it

Needs Google Chrome, Node 22+ and ffmpeg. Run a separate page with an empty library on port 8766, so your own
library and past checks are not touched:

```bash
VERIFIER_LIBRARY_DIR=/tmp/demo/library VERIFIER_RUNS_DIR=/tmp/demo/runs \
  uv run python -m verifier.web --no-browser --port 8766

# in another terminal (absolute paths)
node docs/demo/record.mjs /tmp/demo/out "$PWD/docs/demo/documents"
ffmpeg -f concat -safe 0 -i /tmp/demo/out/frames.txt -vf "fps=25,format=yuv420p" \
  -c:v libx264 -crf 21 -movflags +faststart docs/demo/claim-verifier-demo.mp4
```

The captions are plain strings in `record.mjs` (`caption("…", "1")`); edit them there. The page must be reachable
at the reasoning model you picked (the private option or Claude), or the check step will stop with an error.
