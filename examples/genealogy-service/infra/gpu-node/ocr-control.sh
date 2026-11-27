#!/usr/bin/env bash
set -euo pipefail
CMD="${1:-status}"
case "$CMD" in
 start|stop|restart|status)
   exec sudo systemctl "$CMD" istoki-gpu-manuscript istoki-gpu-crnn istoki-gpu-kansallis istoki-gpu-gateway ;;
 logs)
   shift
   if [[ $# -eq 1 ]]; then
     case "$1" in manuscript|crnn|kansallis|gateway) exec sudo journalctl -fu "istoki-gpu-$1" ;; esac
   fi
   exec sudo journalctl -fu istoki-gpu-manuscript -u istoki-gpu-crnn -u istoki-gpu-kansallis -u istoki-gpu-gateway ;;
 *) echo "Usage: $0 {start|stop|restart|status|logs [engine]}" >&2; exit 2 ;;
esac
