#!/usr/bin/env bash
#
# One-command server setup for vitool on a fresh Debian 12 or Ubuntu 22.04+ VPS.
#
#   sudo ./deploy/install.sh --domain vi.example.org --project mycampaign
#
# It installs packages, creates a `vitool` system user, builds a virtualenv, installs
# the systemd unit and the Caddy site, opens the firewall, and starts the
# service. Every step announces itself, so the README can explain what happened
# and you can re-read it here afterwards.
#
# Safe to run again. Every step checks whether it has already been done, so if
# the first run stops half way — a typo, a network blip — fix the cause and run
# it again rather than unpicking anything.
#
# It deliberately does NOT do two things, both of which need a human:
#   * create accounts   — the password prompt is interactive (`vitool adduser`)
#   * write S3 credentials — secrets should not come from a script in a repo
# It prints the exact commands for both at the end.

set -euo pipefail

DOMAIN=""
PROJECT=""
PORT=8000
INSTALL_DIR="/srv/vitool"
SERVICE_USER="vitool"
# Bump as new releases appear: https://github.com/benbjohnson/litestream/releases
LITESTREAM_VERSION="0.3.13"

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

say()  { printf '\n\033[1;34m==>\033[0m %s\n' "$*"; }
note() { printf '    %s\n' "$*"; }
warn() { printf '\n\033[1;33mwarning:\033[0m %s\n' "$*" >&2; }
die()  { printf '\n\033[1;31merror:\033[0m %s\n' "$*" >&2; exit 1; }

usage() {
	cat <<'EOF'
usage: sudo ./deploy/install.sh --domain <domain> --project <name> [--port N]

  --domain   the domain name pointing at this server, e.g. vi.example.org
  --project  the project directory under projects/, e.g. mycampaign
  --port     the loopback port vitool listens on (default 8000)
EOF
}

while [[ $# -gt 0 ]]; do
	case "$1" in
		--domain)  DOMAIN="${2:-}"; shift 2 ;;
		--project) PROJECT="${2:-}"; shift 2 ;;
		--port)    PORT="${2:-}"; shift 2 ;;
		-h|--help) usage; exit 0 ;;
		*)         usage; die "unknown argument: $1" ;;
	esac
done

[[ -n "$DOMAIN" ]]  || { usage; die "--domain is required"; }
[[ -n "$PROJECT" ]] || { usage; die "--project is required"; }
[[ $EUID -eq 0 ]]   || die "run this with sudo — it installs packages and system services"
command -v apt-get >/dev/null || die "this script targets Debian and Ubuntu (no apt-get found)"

PROJECT_DIR="$INSTALL_DIR/projects/$PROJECT"
VAR_DIR="$PROJECT_DIR/var"

[[ -d "$REPO_DIR/projects/$PROJECT" ]] \
	|| die "no project directory at $REPO_DIR/projects/$PROJECT — check the --project name"

say "Installing vitool"
note "domain    $DOMAIN"
note "project   $PROJECT"
note "from      $REPO_DIR"
note "into      $INSTALL_DIR"

# ---------------------------------------------------------------------------
say "1/9  System packages"
# ---------------------------------------------------------------------------
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
# build-essential and libcfitsio-dev are only needed if pip has to build fitsio
# from source, which happens on architectures without a prebuilt wheel. Cheap
# insurance against an install that fails twenty minutes in.
apt-get install -y -qq \
	python3 python3-venv python3-dev \
	build-essential libcfitsio-dev \
	curl ca-certificates gnupg ufw rsync awscli \
	debian-keyring debian-archive-keyring apt-transport-https
note "done"

# ---------------------------------------------------------------------------
say "2/9  Caddy (the web server that handles HTTPS)"
# ---------------------------------------------------------------------------
if ! command -v caddy >/dev/null; then
	curl -fsSL https://dl.cloudsmith.io/public/caddy/stable/gpg.key \
		| gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
	curl -fsSL https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt \
		> /etc/apt/sources.list.d/caddy-stable.list
	apt-get update -qq
	apt-get install -y -qq caddy
	note "installed $(caddy version | head -1)"
else
	note "already installed: $(caddy version | head -1)"
fi

# ---------------------------------------------------------------------------
say "3/9  Litestream (continuous database backup)"
# ---------------------------------------------------------------------------
if ! command -v litestream >/dev/null; then
	case "$(dpkg --print-architecture)" in
		amd64) LS_ARCH=amd64 ;;
		arm64) LS_ARCH=arm64 ;;
		*)     LS_ARCH="" ;;
	esac
	if [[ -z "$LS_ARCH" ]]; then
		warn "no Litestream build for $(dpkg --print-architecture); skipping."
	else
		LS_DEB="/tmp/litestream.deb"
		LS_URL="https://github.com/benbjohnson/litestream/releases/download/v${LITESTREAM_VERSION}/litestream-v${LITESTREAM_VERSION}-linux-${LS_ARCH}.deb"
		# Not fatal: the tool works without backups, and a broken download here
		# should not stop the service being installed. The README says how to
		# finish this by hand.
		if curl -fsSL "$LS_URL" -o "$LS_DEB"; then
			dpkg -i "$LS_DEB" >/dev/null && note "installed litestream v$LITESTREAM_VERSION"
			rm -f "$LS_DEB"
		else
			warn "could not download Litestream from $LS_URL — install it by hand later."
		fi
	fi
else
	note "already installed: $(litestream version)"
fi

# ---------------------------------------------------------------------------
say "4/9  The 'vitool' service account"
# ---------------------------------------------------------------------------
# A system account with no login shell and no home directory: if the application
# is ever compromised, what the attacker gets is an account that can read the
# spectra and write one directory.
if id -u "$SERVICE_USER" >/dev/null 2>&1; then
	note "user '$SERVICE_USER' already exists"
else
	useradd --system --no-create-home --shell /usr/sbin/nologin "$SERVICE_USER"
	note "created system user '$SERVICE_USER'"
fi

# ---------------------------------------------------------------------------
say "5/9  Application files in $INSTALL_DIR"
# ---------------------------------------------------------------------------
if [[ "$(readlink -f "$REPO_DIR")" == "$(readlink -f "$INSTALL_DIR")" ]]; then
	die "the checkout is already at $INSTALL_DIR — clone somewhere else (e.g. ~/vitool)
       and run it from there, so the copy below has a separate source"
fi

mkdir -p "$INSTALL_DIR"
# --exclude var/ so that re-running this never touches the event log or the
# databases. Those belong to the server, not to the copy being installed.
# rsync's --delete does not remove excluded paths, so they are safe here.
rsync -a --delete \
	--exclude '.git' --exclude '__pycache__' --exclude '.venv' \
	--exclude 'var/' --exclude 'projects/*/var/' \
	"$REPO_DIR/" "$INSTALL_DIR/"
note "copied the application"

if [[ ! -x "$INSTALL_DIR/.venv/bin/python" ]]; then
	python3 -m venv "$INSTALL_DIR/.venv"
	note "created a virtualenv"
fi
"$INSTALL_DIR/.venv/bin/pip" install --quiet --upgrade pip
"$INSTALL_DIR/.venv/bin/pip" install --quiet "$INSTALL_DIR"
note "installed vitool and its dependencies"

mkdir -p "$VAR_DIR"
chown -R "$SERVICE_USER:$SERVICE_USER" "$INSTALL_DIR"
note "ownership set to $SERVICE_USER"

# ---------------------------------------------------------------------------
say "6/9  systemd service"
# ---------------------------------------------------------------------------
sed -e "s|@PROJECT@|$PROJECT|g" -e "s|8000|$PORT|g" \
	"$REPO_DIR/deploy/vitool.service" > /etc/systemd/system/vitool.service
mkdir -p /etc/vitool
for unit in vitool-backup.service vitool-backup.timer; do
	sed -e "s|@PROJECT@|$PROJECT|g" "$REPO_DIR/deploy/$unit" > "/etc/systemd/system/$unit"
done
sed -e "s|@PROJECT@|$PROJECT|g" "$REPO_DIR/deploy/litestream.yml" > /etc/litestream.yml
systemctl daemon-reload
note "installed vitool.service, vitool-backup.service, vitool-backup.timer and /etc/litestream.yml"

# ---------------------------------------------------------------------------
say "7/9  Caddy site for $DOMAIN"
# ---------------------------------------------------------------------------
sed -e "s|@DOMAIN@|$DOMAIN|g" -e "s|127.0.0.1:8000|127.0.0.1:$PORT|g" \
	"$REPO_DIR/deploy/Caddyfile" > /etc/caddy/Caddyfile
mkdir -p /var/log/caddy && chown caddy:caddy /var/log/caddy
caddy validate --config /etc/caddy/Caddyfile >/dev/null \
	|| die "the generated Caddyfile is not valid — see /etc/caddy/Caddyfile"
note "wrote and validated /etc/caddy/Caddyfile"

# ---------------------------------------------------------------------------
say "8/9  Firewall"
# ---------------------------------------------------------------------------
# SSH is allowed BEFORE the firewall is switched on. The other order closes the
# connection you are typing into and locks you out of the server.
ufw allow OpenSSH >/dev/null
ufw allow 80/tcp  >/dev/null
ufw allow 443/tcp >/dev/null
ufw --force enable >/dev/null
note "allowed SSH, 80 and 443; port $PORT stays private to this machine"

# ---------------------------------------------------------------------------
say "9/9  Starting up"
# ---------------------------------------------------------------------------
if [[ ! -f "$VAR_DIR/index.sqlite" ]]; then
	warn "no index yet, so the service is installed but not started."
	cat <<EOF

  vitool refuses to start without an index, which is the right behaviour: an
  empty campaign is a mistake, not a state to serve. Put your spectra on this
  machine, point $PROJECT_DIR/project.toml at them, then:

      sudo -u $SERVICE_USER $INSTALL_DIR/.venv/bin/vitool index --project $PROJECT_DIR
      sudo systemctl enable --now vitool

EOF
else
	systemctl enable --now vitool
	systemctl reload caddy || systemctl restart caddy
	sleep 2
	if curl -fsS "http://127.0.0.1:$PORT/healthz" >/dev/null; then
		note "the service is up and answering on 127.0.0.1:$PORT"
	else
		warn "the service did not answer. Look at:  journalctl -u vitool -n 50"
	fi
fi

cat <<EOF

$(printf '\033[1;32m==>\033[0m') Installed.

Two things are left, both needing you rather than a script:

  1. Create accounts (you will be prompted for each password):

       sudo -u $SERVICE_USER $INSTALL_DIR/.venv/bin/vitool adduser you \\
           --project $PROJECT_DIR --role manager

  2. Turn on backups. Write /etc/vitool/backup.env, mode 600:

       BUCKET=your-bucket
       S3_ENDPOINT=https://s3.us-west-002.backblazeb2.com
       AWS_ACCESS_KEY_ID=...
       AWS_SECRET_ACCESS_KEY=...

     Copy the same two keys into /etc/vitool/litestream.env as
     LITESTREAM_ACCESS_KEY_ID and LITESTREAM_SECRET_ACCESS_KEY, fill in the
     bucket and endpoint in /etc/litestream.yml, then:

       sudo chmod 600 /etc/vitool/*.env
       sudo systemctl enable --now litestream vitool-backup.timer

Then open https://$DOMAIN in a browser and sign in.

Useful afterwards:
  systemctl status vitool          is it running
  journalctl -u vitool -f          what it is doing
  systemctl restart vitool         restart (returns every in-flight batch to the pool)
EOF
