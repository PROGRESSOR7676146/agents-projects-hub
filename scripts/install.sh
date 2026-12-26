#!/bin/bash
set -euo pipefail

# A read-only check must work even before configuration and on an existing
# deployment. Use the system interpreter, isolated from the PATH under review.
script_dir="${BASH_SOURCE[0]%/*}"
if [[ "$script_dir" == "${BASH_SOURCE[0]}" ]]; then script_dir=.; fi
repo_root="$(CDPATH= cd -- "$script_dir/.." && pwd)"
check_codex() {
  /usr/bin/python3 -I -B -S "$repo_root/src/hermes_codex_router/codex_discovery.py"
}

if (( $# )); then
  if [[ $# == 1 && $1 == --check-codex ]]; then
    check_codex
    exit 0
  fi
  echo "Usage: install.sh [--check-codex]" >&2
  exit 2
fi

data_root="${XDG_DATA_HOME:-$HOME/.local/share}/agents-projects-hub"
config_root="${XDG_CONFIG_HOME:-$HOME/.config}/agents-projects-hub"
systemd_root="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
hermes_root="${HERMES_HOME:-$HOME/.hermes}"

# Bootstrap only. Re-running this against a deployment can resurrect obsolete
# service paths or import a checkout that cannot read the live state schema.
if [[ -e "$systemd_root/agents-projects-hub.service" ]]; then
  echo "Existing Hub deployment: use the immutable release and rollback procedure; bootstrap refused." >&2
  exit 2
fi

check_codex || echo "Codex observation unavailable. Continuing setup." >&2
python3 -m venv "$data_root/venv"
"$data_root/venv/bin/python" -m pip install --upgrade pip
"$data_root/venv/bin/python" -m pip install "${repo_root}[provisioning]"

install -d -m 700 \
  "$config_root" \
  "$systemd_root/agents-projects-hub-worker@claude.service.d" \
  "$systemd_root/hermes-gateway.service.d"
if [[ ! -e "$config_root/hub.json" ]]; then
  install -m 600 "$repo_root/config/hub.example.json" "$config_root/hub.json"
fi
if [[ ! -e "$config_root/projects.json" ]]; then
  install -m 600 "$repo_root/config/projects.example.json" "$config_root/projects.json"
fi
if [[ ! -e "$config_root/environment" ]]; then
  install -m 600 "$repo_root/config/environment.example" "$config_root/environment"
fi

install -m 644 "$repo_root/systemd/agents-projects-hub.service" \
  "$systemd_root/agents-projects-hub.service"
install -m 644 "$repo_root/systemd/agents-projects-hub@.service" \
  "$systemd_root/agents-projects-hub@.service"
install -m 644 "$repo_root/systemd/agents-projects-hub-worker@.service" \
  "$systemd_root/agents-projects-hub-worker@.service"
# Stage the independent unit only; migration and tlive opt-in are operator-owned.
install -m 644 "$repo_root/systemd/agents-projects-hub-codex-app-server.service" \
  "$systemd_root/agents-projects-hub-codex-app-server.service"
install -m 644 "$repo_root/systemd/agents-projects-hub-worker@claude.service.d/zz-claude-host-uid.conf" \
  "$systemd_root/agents-projects-hub-worker@claude.service.d/zz-claude-host-uid.conf"
install -m 644 "$repo_root/systemd/agents-projects-hub-codex-socket-dir.service" \
  "$systemd_root/agents-projects-hub-codex-socket-dir.service"
install -m 644 "$repo_root/systemd/agents-projects-hub-codex-worker@.service" \
  "$systemd_root/agents-projects-hub-codex-worker@.service"
install -m 644 "$repo_root/systemd/agents-projects-hub-claude-worker@.service" \
  "$systemd_root/agents-projects-hub-claude-worker@.service"
install -m 644 "$repo_root/systemd/agents-projects-hub-antigravity-worker@.service" \
  "$systemd_root/agents-projects-hub-antigravity-worker@.service"
install -m 644 "$repo_root/systemd/agents-projects-hub-sender.service" \
  "$systemd_root/agents-projects-hub-sender.service"
install -m 644 "$repo_root/systemd/agents-projects-hub-project-provisioner.service" \
  "$systemd_root/agents-projects-hub-project-provisioner.service"
install -m 644 "$repo_root/systemd/agents-projects-hub-monitor.service" \
  "$systemd_root/agents-projects-hub-monitor.service"
install -m 644 "$repo_root/systemd/agents-projects-hub-monitor.timer" \
  "$systemd_root/agents-projects-hub-monitor.timer"
if [[ ! -e "$systemd_root/tlive.service" ]]; then
  install -m 644 "$repo_root/systemd/tlive.service" "$systemd_root/tlive.service"
fi
install -m 644 "$repo_root/systemd/hermes-gateway.service.d/20-agents-projects-hub.conf" \
  "$systemd_root/hermes-gateway.service.d/20-agents-projects-hub.conf"

install -d -m 700 \
  "$hermes_root/plugins/hermes-project-hub" \
  "$hermes_root/hooks/hermes-project-hub-turn-export"
install -m 600 "$repo_root/integrations/hermes-project-hub/__init__.py" \
  "$hermes_root/plugins/hermes-project-hub/__init__.py"
install -m 600 "$repo_root/integrations/hermes-project-hub/plugin.yaml" \
  "$hermes_root/plugins/hermes-project-hub/plugin.yaml"
install -m 600 "$repo_root/integrations/hermes-project-hub-hook/handler.py" \
  "$hermes_root/hooks/hermes-project-hub-turn-export/handler.py"
install -m 600 "$repo_root/integrations/hermes-project-hub-hook/HOOK.yaml" \
  "$hermes_root/hooks/hermes-project-hub-turn-export/HOOK.yaml"

systemctl --user daemon-reload

# Publish a clean, self-contained recovery guide outside the repository so an
# independent Hermes channel can diagnose this project when its checkout or
# runtime is unavailable. A dirty source intentionally fails closed.
"$data_root/venv/bin/python" "$repo_root/scripts/publish-recovery-capsule.py"

printf '%s\n' \
  "Installed Agents Projects Hub." \
  "Edit $config_root/projects.json, hub.json, and environment." \
  "Create the configured state: $data_root/venv/bin/agents-projects-hub migrate STATE_PATH" \
  "  (STATE_PATH is state_path in hub.json; diagnostics never create state)." \
  "Then run: $data_root/venv/bin/agents-projects-hub doctor $config_root/hub.json" \
  "Enable only after doctor succeeds: systemctl --user enable --now agents-projects-hub.service"
