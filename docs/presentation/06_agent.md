# 6 · Bonus: a coding agent drives the cluster

Short, but the most striking part, and a good thumbnail. Target: 1:40.
Record the agent run ahead of time and speed up the waits.

### 6.1 · Chapter card
- **View:** Title card "6 · Agents"
- **Duration:** 0:03
- **On screen:** chapter title only.

### 6.2 · Connect an agent
- **View:** Terminal,
  `claude mcp add --transport http bujang http://127.0.0.1:8765/mcp --header "X-Agent-Name: my-agent"`
- **Duration:** 0:12
- **On screen:** the command and its confirmation.

> bujang has a built-in MCP server. One command connects a coding agent. Here, Claude Code.

### 6.3 · The request
- **View:** Terminal, Claude Code started inside the `myrepo` checkout
- **Duration:** 0:12
- **On screen:** typed prompt: *Run a learning-rate sweep of train.sh on lynx, three values, and tell me which one is best.*

> From inside the project, I ask: run a learning rate sweep of train.sh on lynx, three values, and tell me which one is best.

### 6.4 · It plans first
- **View:** Split screen: agent terminal left, Agent Activity page right
- **Duration:** 0:30
- **On screen:** the plan note, `list_projects`, `list_clusters` calls.

> On the right, the Agent Activity page. The agent writes its plan first. It finds the project and uses its script and profiles. It knows that lynx has no internet on the compute nodes, so it plans a setup step before the training.

### 6.5 · Ordinary jobs
- **View:** Browser, Jobs page filtered on the project
- **Duration:** 0:14
- **On screen:** three jobs tagged `myrepo`, experiment `lr-sweep-agent`.

> Its jobs are ordinary jobs: tagged with the project, grouped in an experiment, and visible like any other.

### 6.6 · Findings
- **View:** Split screen again; the agent's answer and its findings note
- **Duration:** 0:20
- **On screen:** the best learning rate, with the accuracy of each run.

> When the jobs finish, it reads their data and writes down what it found. And it never sees a secret, only the placeholder.

### 6.7 · You stay in control
- **View:** Browser, Cancel / Rerun buttons on one of the agent's jobs
- **Duration:** 0:08
- **On screen:** hover the buttons.

> Anything it did, I can cancel or rerun from the same page.
