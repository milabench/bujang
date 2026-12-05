# Video tutorial

A YouTube walkthrough of bujang, about 15 minutes, split into chapters that also work as
separate shorts.

**The story:** a researcher has a training repository and access to two or three Slurm
clusters. Today they ssh into each one, copy scripts by hand, `squeue` in a loop and
`rsync` logs back. By the end of the video, the same work runs from their laptop: one UI,
results on their machine, the repository knows about its jobs, and a coding agent can do
the routine part.

**Running example:** [bujang_example](https://github.com/milabench/bujang_example) (MNIST),
so that every chapter builds on the previous one and the numbers on screen are real.

## Shot list

One file per chapter. Each shot has an id, a **View** (what the camera shows), a
**Duration**, what happens **On screen**, and the narration as a `>` quote: the line
to say, which is also the subtitle.

| # | Chapter | Length | Shots |
|---|---|---|---|
| 0 | [Cold open](00_cold_open.md) | 0:45 | the result first, then "the usual way", title card |
| 1 | [Installation](01_installation.md) | 2:05 | one-liner, service, `bujang init`, Setup Guide, secrets |
| 2 | [SSH config](02_ssh_config.md) | 2:10 | diagram, `bujang ssh show / install / test`, MFA Connect, Settings |
| 3 | [Job queuing](03_job_queuing.md) | 3:12 | first job, profiles, MNIST sweep, pipelines without internet |
| 4 | [Results inspection](04_results.md) | 2:22 | Overview plots, instrumentation, job folder, experiment page, Janitor |
| 5 | [Your research repository](05_research_repo.md) | 2:33 | register a project, scripts and profiles in the repo, commit tracking |
| 6 | [Coding agent](06_agent.md) | 1:39 | MCP, a sweep run by Claude Code, Agent Activity page |
| 7 | [Outro](07_outro.md) | 0:48 | recap, links, end card |

## Subtitles and timeline

```bash
python make_subtitles.py
```

Reads the chapter files and writes:

* [subtitles.srt](subtitles.srt): the narration as a subtitle track, one cue per sentence,
  timed inside its shot. Upload it to YouTube as captions, or load it in a teleprompter app.
* [timeline.md](timeline.md): the start time, length and speaking rate of every shot, for the
  chapter timestamps of the description.

It reports any shot whose narration is faster than 2.7 words per second: shorten the text
or lengthen the shot. Run it again after every edit of the chapter files. The cue times
assume the shots are cut to their planned duration; after editing the video, nudge the
track in the subtitle editor rather than here.

## Other ideas

* **Series instead of one video:** one 2 to 3 minute video per chapter, plus a 60 s
  teaser cut from the cold open and the agent demo.
* **"Before / after" running gag:** at each chapter, 5 seconds of the manual way (ssh,
  scp, squeue loop) then the bujang way.
* **Failure story:** a job that fails (OOM or time limit), found with the log search,
  fixed in the form, **Rerun**. Real usage is mostly about failures.
* **Multi-cluster comparison:** the same script on 3 clusters / GPU types, compared on one
  experiment overview (samples/s per GPU). Good for a thumbnail chart.
* **Embedding (for developers, separate video):** the FastAPI router / Flask adapter and the
  `@milabench/bujang` npm package, for a lab that wants bujang inside its own dashboard.
* **Admin / support angle:** sending `<server>/settings#ssh` or `/setup#connect` links to a
  new student to onboard them.

## Recording checklist

- [ ] Demo account / clusters with no private names, usernames or project accounts on screen
- [ ] Job folder pre-filled with a few finished runs (for the cold open and chapter 4)
- [ ] One MFA cluster (fir) left disconnected for chapter 2
- [ ] Warm uv cache for the MNIST setup (or cut the waits), short `EPOCHS` so jobs end on camera
- [ ] A clean clone of `bujang_example`, not registered yet, for chapter 5
- [ ] The agent run of chapter 6 recorded beforehand, waits sped up
- [ ] Browser zoom 125 to 150 %, large terminal font, one theme for the whole video
- [ ] No secret values in shell history, `.secrets` never opened on screen
- [ ] Bookmarks bar and notifications hidden
- [ ] Narration recorded from the `>` lines; re-run `make_subtitles.py` after any change
