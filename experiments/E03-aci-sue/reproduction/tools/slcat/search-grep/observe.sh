#!/bin/sh
# Startup installs the private interpreter. Until then, use the native shell.
# Invoke this script with sh so BASH_ENV runs only in the actual command shell.
bundle=${ACI_GREP_BUNDLE:-/root/aci-tools/search-grep}
if [ -x "$bundle/.venv/bin/python" ] && [ -f "$bundle/observe.py" ]; then
  exec "$bundle/.venv/bin/python" -I "$bundle/observe.py" "$@"
fi
exec "$@"
