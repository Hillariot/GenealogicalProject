#!/usr/bin/env bash
set -euo pipefail
CMD="${1:-status}"
UNITS=(istoki-gpu-manuscript istoki-gpu-crnn istoki-gpu-kansallis istoki-gpu-gateway)
if systemctl list-unit-files istoki-gpu-reverse-ssh.service --no-legend 2>/dev/null | grep -q "^istoki-gpu-reverse-ssh"; then
  UNITS+=(istoki-gpu-reverse-ssh)
fi
case "$CMD" in
 start|stop|restart|status)
   exec sudo systemctl "$CMD" "${UNITS[@]}" ;;
 logs)
   shift
   if [[ $# -eq 1 ]]; then
     case "$1" in manuscript|crnn|kansallis|gateway|reverse-ssh) exec sudo journalctl -fu "istoki-gpu-$1" ;; esac
   fi
   args=()
   for unit in "${UNITS[@]}"; do args+=(-u "$unit"); done
   exec sudo journalctl -f "${args[@]}" ;;
 *) echo "Usage: $0 {start|stop|restart|status|logs [engine]}" >&2; exit 2 ;;
esac
