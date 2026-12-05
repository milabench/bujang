#!/usr/bin/env python3
"""Build the subtitle track of the video from the shot files.

Reads every ``NN_*.md`` file of this folder, in order. A shot is a ``### <id> · <title>``
heading, its ``- **Duration:** m:ss`` line and its narration (the ``> `` lines). Writes:

* ``subtitles.srt``: one cue per sentence (split further past two lines), timed within its
  shot, proportionally to the length of the text;
* ``timeline.md``: the start time, duration and speaking rate of every shot.

A shot whose narration needs more than ``MAX_WPS`` words per second is reported: shorten
the text or lengthen the shot.

    python make_subtitles.py
"""

import re
import sys
from pathlib import Path

HERE = Path(__file__).parent
MAX_WPS = 2.7  # about 160 words per minute, a comfortable narration pace
MAX_CUE = 84  # characters: two subtitle lines of 42
LEAD = 0.3  # seconds of silence at the start of a shot

SHOT = re.compile(r"^### (\S+) · (.+)$")
DURATION = re.compile(r"^- \*\*Duration:\*\* (\d+):(\d{2})")


def parse(path):
    shots, shot = [], None
    for line in path.read_text().splitlines():
        if m := SHOT.match(line):
            shot = {"id": m[1], "title": m[2], "duration": 0, "text": []}
            shots.append(shot)
        elif shot and (m := DURATION.match(line)):
            shot["duration"] = int(m[1]) * 60 + int(m[2])
        elif shot and line.startswith(">"):
            shot["text"].append(line[1:].strip())
    for s in shots:
        s["text"] = " ".join(t for t in s["text"] if t)
    return shots


def cues(text):
    """Sentences, each split at commas / spaces to fit ``MAX_CUE``."""
    out = []
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        while len(sentence) > MAX_CUE:
            cut = max(sentence.rfind(sep, 0, MAX_CUE) for sep in (", ", ": ", " "))
            out.append(sentence[: cut + 1].strip())
            sentence = sentence[cut + 1 :].strip()
        if sentence:
            out.append(sentence)
    return out


def stamp(t):
    ms = round(t * 1000)
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02}:{m:02}:{s:02},{ms:03}"


def clock(t):
    return f"{int(t // 60)}:{int(t % 60):02}"


def main():
    srt, rows, warnings = [], [], []
    start, n = 0.0, 0
    for path in sorted(HERE.glob("[0-9][0-9]_*.md")):
        section = path.read_text().splitlines()[0].lstrip("# ")
        rows.append(f"| | **{section}** | | | |")
        section_start = start
        for shot in parse(path):
            words = len(shot["text"].split())
            wps = words / shot["duration"] if shot["duration"] else 0
            flag = " ⚠" if wps > MAX_WPS else ""
            if flag:
                warnings.append(
                    f"{shot['id']} {shot['title']}: {words} words in {shot['duration']} s ({wps:.1f} words/s)"
                )
            rows.append(
                f"| {clock(start)} | {shot['id']} · {shot['title']} | "
                f"{shot['duration']} s | {words} | {wps:.1f}{flag} |"
            )
            parts = cues(shot["text"]) if shot["text"] else []
            span = shot["duration"] - LEAD
            # spoken time: the words at MAX_WPS-ish pace, never past the end of the shot
            spoken = min(span, max(words / 2.4, 1.0)) if parts else 0
            total = sum(len(p) for p in parts) or 1
            t = start + LEAD
            for p in parts:
                d = spoken * len(p) / total
                n += 1
                srt.append(f"{n}\n{stamp(t)} --> {stamp(t + d)}\n{p}\n")
                t += d
            start += shot["duration"]
        rows.append(f"| | *{section} total: {clock(start - section_start)}* | | | |")

    (HERE / "subtitles.srt").write_text("\n".join(srt))
    header = [
        "# Timeline",
        "",
        "Made by `make_subtitles.py`, do not edit.",
        "",
        f"Total: **{clock(start)}**",
        "",
        "| Start | Shot | Duration | Words | Words/s |",
        "|---|---|---|---|---|",
    ]
    (HERE / "timeline.md").write_text("\n".join(header + rows) + "\n")
    print(f"{n} cues, total {clock(start)} -> subtitles.srt, timeline.md")
    for w in warnings:
        print("too fast:", w, file=sys.stderr)


if __name__ == "__main__":
    main()
