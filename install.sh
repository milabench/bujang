#!/usr/bin/env bash
# bujang installer: installs bujang and runs it as a user service, kept up to date
# (systemd on Linux, a launchd agent in ~/Library/LaunchAgents on macOS).
#
#   curl -LsSf https://raw.githubusercontent.com/milabench/bujang/main/install.sh | bash
#   curl -LsSf https://raw.githubusercontent.com/milabench/bujang/main/install.sh | bash -s -- --extras mila --port 8765
#
# What it does (as you, no sudo):
#   1. installs uv when missing (https://astral.sh/uv)
#   2. `uv tool install bujang` (Python 3.12, its own environment, `bujang` in ~/.local/bin)
#   3. `bujang init` with a job folder, the first time only
#   4. `bujang service serve`: ~/.config/systemd/user/bujang.service, enabled and started
#   5. `bujang service auto-update`: a daily timer running `bujang service update`
#   6. `loginctl enable-linger`, so the service keeps running after you log out (Linux only)
#
# Safe to re-run: upgrades bujang, rewrites the units, keeps the config, the job folder and the secrets.
# Remove everything: install.sh --uninstall (the job folder and ~/.config/bujang stay).
set -euo pipefail

PYTHON_VERSION="3.12"
HOST="127.0.0.1"
PORT="8765"
EXTRAS=""
VERSION=""
JOB_FOLDER=""
FAKE_SLURM=false
AUTO_UPDATE=true
ON_CALENDAR="daily"
LINGER=true
UNINSTALL=false

info() { printf '\033[1;34m=> %s\033[0m\n' "$*"; }
ok()   { printf '\033[1;32m✓  %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m!  %s\033[0m\n' "$*"; }
fail() { printf '\033[1;31m✗  %s\033[0m\n' "$*"; exit 1; }

usage() {
    cat <<USAGE
usage: install.sh [options]

  --extras LIST        bujang extras, comma separated (mila, instrumentation, ...)
  --version X.Y.Z      install this version (default: the latest)
  --python X.Y         Python of the bujang environment ($PYTHON_VERSION)
  --host HOST          interface the server listens on ($HOST)
  --port PORT          port of the server ($PORT)
  --job-folder PATH    job folder for \`bujang init\` (first install: ~/bujang/jobs)
  --fake-slurm         also serve the fake slurm API (clusters with \`ssh: local\`)
  --on-calendar WHEN   when to check for updates, systemd OnCalendar= ($ON_CALENDAR)
                       (macOS: hourly, daily, weekly, HH:MM or 'Sun 04:00')
  --no-auto-update     no update timer (remove an existing one)
  --no-linger          do not enable lingering (the service stops at logout; Linux only)
  --uninstall          stop and remove the units and the bujang tool
USAGE
}

while [ $# -gt 0 ]; do
    case "$1" in
        --extras) EXTRAS="$2"; shift 2 ;;
        --version) VERSION="$2"; shift 2 ;;
        --python) PYTHON_VERSION="$2"; shift 2 ;;
        --host) HOST="$2"; shift 2 ;;
        --port) PORT="$2"; shift 2 ;;
        --job-folder) JOB_FOLDER="$2"; shift 2 ;;
        --fake-slurm) FAKE_SLURM=true; shift ;;
        --on-calendar) ON_CALENDAR="$2"; shift 2 ;;
        --no-auto-update) AUTO_UPDATE=false; shift ;;
        --no-linger) LINGER=false; shift ;;
        --uninstall) UNINSTALL=true; shift ;;
        -h|--help) usage; exit 0 ;;
        *) usage >&2; fail "unknown option: $1" ;;
    esac
done

# ── Pre-flight ────────────────────────────────────────────

[ "$(id -u)" -ne 0 ] || fail "run it as the user who submits the jobs, not root: bujang uses your ssh config and keys"
if [ "$(uname -s)" = Darwin ]; then
    MACOS=true
    LINGER=false
    command -v launchctl >/dev/null || fail "launchctl not found"
    launchctl print "gui/$(id -u)" >/dev/null 2>&1 \
        || fail "no GUI session for $(id -un): log in on the Mac (screen sharing works), launchd user agents need it"
    case "$ON_CALENDAR" in
        hourly|daily|weekly|*:*) ;;
        *) fail "--on-calendar $ON_CALENDAR: on macOS use hourly, daily, weekly, HH:MM or 'Sun 04:00'" ;;
    esac
else
    MACOS=false
    command -v systemctl >/dev/null || fail "systemctl not found: bujang runs as a systemd user service (run \`bujang serve\` by hand instead)"
    systemctl --user show-environment >/dev/null 2>&1 \
        || fail "no systemd user manager for $(id -un) (an ssh session without one? try: loginctl enable-linger $(id -un))"
fi

USER_PATH="$PATH"
export PATH="$HOME/.local/bin:$PATH"

# ── uv ────────────────────────────────────────────────────

if ! command -v uv >/dev/null; then
    info "Installing uv..."
    curl -LsSf https://astral.sh/uv/install.sh | sh
    export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
    command -v uv >/dev/null || fail "uv was installed but is not on PATH"
fi
ok "$(uv --version)"

BIN_DIR="$(uv tool dir --bin)"
export PATH="$BIN_DIR:$PATH"
BUJANG="$BIN_DIR/bujang"

# ── Uninstall ─────────────────────────────────────────────

if $UNINSTALL; then
    if [ -x "$BUJANG" ]; then
        "$BUJANG" service auto-update --uninstall || true
        "$BUJANG" service slurm --uninstall || true
        "$BUJANG" service serve --uninstall || true
    fi
    uv tool uninstall bujang || true
    ok "bujang removed (the job folder and ~/.config/bujang are kept)"
    exit 0
fi

# ── Install / upgrade bujang ──────────────────────────────

SPEC="bujang"
[ -z "$EXTRAS" ] || SPEC="bujang[$EXTRAS]"
[ -z "$VERSION" ] || SPEC="$SPEC==$VERSION"

info "Installing $SPEC (Python $PYTHON_VERSION)..."
# --upgrade: a re-run takes the latest; a different spec or Python reinstalls the environment
uv tool install --python "$PYTHON_VERSION" --upgrade "$SPEC"
[ -x "$BUJANG" ] || fail "bujang not found in $BIN_DIR after the install"
ok "bujang $(uv tool list | awk '$1 == "bujang" {print $2; exit}')"

# ── Job folder (first install only) ───────────────────────

CONFIG_FILE="${XDG_CONFIG_HOME:-$HOME/.config}/bujang/config.yaml"
if [ -n "$JOB_FOLDER" ] || ! grep -qs '^local_cache:' "$CONFIG_FILE"; then
    "$BUJANG" init --yes --job-folder "${JOB_FOLDER:-$HOME/bujang/jobs}"
else
    ok "Job folder already set in $CONFIG_FILE (kept)"
fi

# ── Services ──────────────────────────────────────────────

info "Installing the bujang service..."
SERVE_ARGS=(service serve --host "$HOST" --port "$PORT")
! $FAKE_SLURM || SERVE_ARGS+=(--fake-slurm)
"$BUJANG" "${SERVE_ARGS[@]}"

if $AUTO_UPDATE; then
    info "Installing the auto-update timer ($ON_CALENDAR)..."
    "$BUJANG" service auto-update --on-calendar "$ON_CALENDAR"
else
    "$BUJANG" service auto-update --uninstall >/dev/null 2>&1 || true
    warn "No auto-update: update with \`bujang service update\`"
fi

if $LINGER; then
    if loginctl enable-linger "$(id -un)" 2>/dev/null; then
        ok "Lingering on: bujang keeps running after you log out"
    else
        warn "Could not enable lingering: bujang stops when you log out (ask an admin: loginctl enable-linger $(id -un))"
    fi
fi

# ── Done ──────────────────────────────────────────────────

URL_HOST="$HOST"
case "$HOST" in 0.0.0.0|::) URL_HOST=127.0.0.1 ;; esac
echo ""
"$BUJANG" service status || true
echo ""
ok "bujang is running at http://$URL_HOST:$PORT"
echo ""
echo "  Useful commands:"
echo "    bujang service status                  # versions, units, next update"
echo "    bujang service update                  # update now"
if $MACOS; then
echo "    launchctl kickstart -k gui/$(id -u)/bujang   # restart        "
echo "    tail -f ~/Library/Logs/bujang/bujang.log                    # server logs"
echo "    cat ~/Library/Logs/bujang/bujang-update.log                 # update logs"
echo "    (a LaunchAgent runs while you are logged in on the Mac)"
else
echo "    systemctl --user restart bujang        # restart"
echo "    journalctl --user -u bujang -f         # server logs"
echo "    journalctl --user -u bujang-update     # update logs"
fi
echo "    bujang ssh install && bujang ssh test  # set up the clusters"
echo "    claude mcp add --transport http bujang http://$URL_HOST:$PORT/mcp"
case ":$USER_PATH:" in
    *":$BIN_DIR:"*) ;;
    *) echo "    ($BIN_DIR is not on your PATH: uv tool update-shell)" ;;
esac
echo ""
