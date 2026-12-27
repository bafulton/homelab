#!/usr/bin/env bash
# Validate the controller input contract without a Cloudflare token or provider.
set -euo pipefail
cd "$(dirname "$0")"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cp forwarder.tf "$tmp"
cd "$tmp"
unset TF_VAR_game_subdomains_json TF_VAR_values
echo 'output "names" { value = sort(tolist(local.game_subdomains)) }' > output.tf

check() {
  local expected=$1 count=$2 names=$3 ip=${4:-192.0.2.1} tunnel=${5-00000000-0000-4000-8000-000000000001} login=${6-100.64.0.1}
  local args=(-input=false -no-color "-var=values={public_ip=\"$ip\",game_count=$count,tunnel_id=\"$tunnel\",slurm_login_ip=\"$login\"}")
  if [[ $names != MISSING ]]; then args+=("-var=game_subdomains_json=$names"); fi
  if tofu plan "${args[@]}" -out=plan >log 2>&1; then
    if [[ $expected == fail ]]; then echo "Accepted invalid input: $names"; exit 1; fi
    tofu show -json plan | jq -e --argjson expected "$names" '.planned_values.outputs.names.value == ($expected|sort)' >/dev/null
  elif [[ $expected != fail ]]; then
    cat log
    exit 1
  fi
}
check pass 2 '["minecraft","*.minecraft"]'
check pass 0 '[]'
check fail 0 MISSING
check fail 0 'null'
check fail 0 '{}'
check fail 0 ''
check fail 1 '[]'
check fail 1 '["*.minecraft"]'
check fail 1 '["games"]'
check fail 1 '[1]'
check fail 2 '["a","a"]'
check fail 0 '[]' '::1'
check fail 0 '[]' '<no value>'
check fail 0 '[]' 192.0.2.1 ''
check fail 0 '[]' 192.0.2.1 '<no value>'
check pass 0 '[]' 192.0.2.1 00000000-0000-4000-8000-000000000001 100.127.255.254
check fail 0 '[]' 192.0.2.1 00000000-0000-4000-8000-000000000001 ''
check fail 0 '[]' 192.0.2.1 00000000-0000-4000-8000-000000000001 '<no value>'
check fail 0 '[]' 192.0.2.1 00000000-0000-4000-8000-000000000001 192.0.2.1
check fail 0 '[]' 192.0.2.1 00000000-0000-4000-8000-000000000001 100.128.0.1
