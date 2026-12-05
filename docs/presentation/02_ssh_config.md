# 2 · SSH config

The only real prerequisite: `ssh <cluster>` works without a prompt. Target: 2:10.
Use a demo account: no real usernames, private hostnames or key files on screen.
Leave one MFA cluster (fir) disconnected before recording, for shot 2.6.

### 2.1 · Chapter card
- **View:** Title card "2 · SSH"
- **Duration:** 0:03
- **On screen:** chapter title only.

### 2.2 · How it works
- **View:** Animated diagram
- **Duration:** 0:16
- **On screen:** laptop → ssh (ControlMaster) → login node → `sbatch` → compute nodes; an rsync arrow back to the laptop. A crossed-out "agent installed on cluster" box.

> bujang drives clusters the way you do: over ssh, with your account. The one requirement is that ssh to the cluster works without a prompt. Jobs are submitted on the login node, and the results come back with rsync.

### 2.3 · Preview the config
- **View:** Terminal, `bujang ssh show --plugin mila`
- **Duration:** 0:12
- **On screen:** the printed `Host` block.

> The Mila plugin ships the ssh config of its clusters. bujang ssh show prints it. Nothing is written yet.

### 2.4 · Install it
- **View:** Terminal, `bujang ssh install --plugin mila --set MILA_USER=demo --set ALLIANCE_USER=demo`
- **Duration:** 0:25
- **On screen:** the backup file name, then the coloured diff.

> install adds it at the end of your ssh config. It backs the file up first and prints the diff. If you already have entries for these hosts, yours win: bujang never edits or removes them.

### 2.5 · The anchors
- **View:** Editor, `~/.ssh/config`, zoom on the markers
- **Duration:** 0:10
- **On screen:** `# >>> bujang:mila ...` and `# <<< bujang:mila <<<`

> Running install again replaces this block. That's how updates work. And remove takes it out.

### 2.6 · Test every cluster
- **View:** Terminal, `bujang ssh test`
- **Duration:** 0:22
- **On screen:** all green except fir: "MFA / authentication".

> bujang ssh test connects to every cluster, read only. It checks the connection, Slurm and the remote folder. Failures are told apart: here, fir wants a two-factor login. Nothing is wrong with the config.

### 2.7 · Connect once
- **View:** Browser, Jobs page, **Connect** on fir; the MFA prompt answered in the page
- **Duration:** 0:18
- **On screen:** the prompt, then the cluster badge turns green.

> Clusters with MFA use a shared ControlMaster connection. Click Connect, answer the prompt once, and the connection stays open, for bujang and for your terminals.

### 2.8 · All green
- **View:** Terminal, `bujang ssh test` again
- **Duration:** 0:06
- **On screen:** every line passes.

> Test again: every cluster passes.

### 2.9 · Same thing, with buttons
- **View:** Browser, Settings → SSH (`/settings#ssh`); hover the link icon of a card
- **Duration:** 0:18
- **On screen:** the SSH card, "link copied" toast.

> The same steps are on the settings page, with buttons. Each card has its own link. Send it to a student who's stuck on their setup.
