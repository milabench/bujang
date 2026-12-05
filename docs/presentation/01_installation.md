# 1 · Installation

One command, no admin rights. Target: 2:05. Record in a fresh VM or user account so nothing is cached.

### 1.1 · Chapter card
- **View:** Title card "1 · Install"
- **Duration:** 0:03
- **On screen:** chapter title only.

### 1.2 · The one-liner
- **View:** Terminal, full screen, large font
- **Duration:** 0:25
- **On screen:** type and run
  `curl -LsSf https://raw.githubusercontent.com/milabench/bujang/main/install.sh | bash -s -- --extras mila`

> Installing is one command. The script installs uv if you don't have it, then bujang. No sudo. The extras flag adds the Mila plugin: ready-made configs for the Mila and Alliance clusters.

### 1.3 · The service
- **View:** Terminal; install output sped up 4x, then `systemctl --user status bujang`
- **Duration:** 0:15
- **On screen:** service `active (running)`.

> It runs as a systemd user service and updates itself. Run the same command again to upgrade. Your config and your jobs are kept.

### 1.4 · Manual alternative
- **View:** Slide with two code lines
- **Duration:** 0:10
- **On screen:** `uv tool install "bujang[mila]"` · `bujang init && bujang serve`

> If you'd rather manage it yourself: uv tool install, then bujang init and bujang serve.

### 1.5 · The job folder
- **View:** Terminal, `bujang init`
- **Duration:** 0:18
- **On screen:** the prompt for the job folder, accept the default.

> bujang init asks one thing: the job folder. That's the folder on your laptop where every job of every cluster ends up. Scripts, logs, outputs.

### 1.6 · The UI
- **View:** Browser opens `http://127.0.0.1:8765`, then the Setup Guide (`/setup`)
- **Duration:** 0:20
- **On screen:** the step list of the Setup Guide on the left.

> The UI is on localhost, port 8765. The setup guide goes through the first steps, one page each, and checks what it can by itself. The rest of this video follows it.

### 1.7 · A secret
- **View:** Terminal, `bujang secret add HF_TOKEN`
- **Duration:** 0:22
- **On screen:** the hidden prompt, asked twice. Nothing is echoed.

> Before we leave the terminal: secrets. bujang secret add asks for the value, hidden. A script uses it as secrets dot name, in double curly braces. It's filled in when the job is submitted.

### 1.8 · Never shown
- **View:** Browser, a submitted job's script tab, zoom on the line
- **Duration:** 0:12
- **On screen:** `export HF_TOKEN="{{ secrets.HF_TOKEN }}"`

> In the submitted job, you see the placeholder, never the token. Not in the UI, not in the logs.
