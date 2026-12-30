# Condition E' (docs/editing-verification.md). mini runs every command as a new `bash -c`, which
# first reads BASH_ENV. Run the image's own BASH_ENV, then, in the command's shell only (shells it
# starts inherit the marker), report the edits the command made when it ends. The exit status is
# kept: bash returns the command's status after an EXIT trap.
# Accepted transaction changes drive reporting; older modes retain diff checksums.
# mini's patch commands (`git add -N . && git diff ...`, the submit line) print nothing extra; a
# command that edits and submits at once is skipped, because its output is the patch.
. "$ACI_NEXT_BASH_ENV"
if [ -z "${ACI_EDIT_REPORT_PID:-}" ]; then
  export ACI_EDIT_REPORT_PID=$$
  ACI_EDIT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
  ACI_EDIT_TOP=$PWD
  export ACI_WORKSPACE_GIT_DIR=$(git rev-parse --absolute-git-dir)
  ACI_GUARD_STATE="$ACI_WORKSPACE_GIT_DIR/aci-syntax"
  # The isolated verifier cannot mutate this worktree. Execute supported reads
  # directly by default; arbitrary shell commands retain the complete edit
  # transaction. ACI_READ_ONLY_COMMANDS=0 retains it for controlled comparisons.
  # A killed edit must be recovered before any read can bypass that transaction.
  if [ "${ACI_READ_ONLY_COMMANDS:-1}" = 1 ] && [ "${ACI_TESTS_ISOLATED:-}" = 1 ] &&
     [ "${ACI_EDIT_FILTER:-0}" = 0 ] && [ "${ACI_EDIT_SCOPE:-0}" = 0 ] &&
     [ ! -f "$ACI_GUARD_STATE/transaction.json" ]; then
    if ACI_READ_COMMAND=$("$ACI_EDIT_DIR/.venv/bin/python" -I "$ACI_EDIT_DIR/syntax_guard.py" read-command "$BASH_EXECUTION_STRING" "$(compgen -A function -A alias)"); then
      eval "$ACI_READ_COMMAND"
      exit $?
    fi
  fi
  # Classify command boundaries once for rejection, reporting and delivery.
  ACI_PATCH_ONLY=0
  ACI_SUBMIT=0
  case $BASH_EXECUTION_STRING in *"git add -N . && git diff --binary HEAD"*) ACI_PATCH_ONLY=1 ;; esac
  case $BASH_EXECUTION_STRING in *COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT*) ACI_SUBMIT=1 ;; esac
  ACI_TERMINAL=$((ACI_PATCH_ONLY || ACI_SUBMIT))
  ACI_INDEXED_TESTS=0
  case ${ACI_TESTS_CONTEXT:-} in impact|testmon) ACI_INDEXED_TESTS=1 ;; esac

  aci_edit_tool() (
    cd "$ACI_EDIT_TOP" || exit
    local tool=$1
    shift
    "$ACI_EDIT_DIR/.venv/bin/python" -I "$ACI_EDIT_DIR/$tool.py" "$@"
  )

  if [ "${ACI_SYNTAX_GUARD:-}" = 1 ]; then
    if [ "${ACI_EDIT_FILTER:-0}" = 0 ] && [ "${ACI_EDIT_BOUND:-0}" = 0 ]; then
      export ACI_EDIT_CHANGED_PATHS="$ACI_GUARD_STATE/changed-paths"
    fi
    ACI_GUARD_RECOVERED=$(python "$ACI_EDIT_DIR/syntax_guard.py" begin "$ACI_GUARD_STATE") || {
      printf '%s\n' "$ACI_GUARD_RECOVERED"; exit 70;
    }
    # Buffer the already-captured tool output so rejection is visible before
    # long command output and before the native submission marker.
    exec {ACI_GUARD_STDOUT}>&1
    exec {ACI_GUARD_STDERR}>&2
    exec >"$ACI_GUARD_STATE/output" 2>&1
    aci_syntax_finish() {
      local guard_status=0
      (cd "$ACI_EDIT_TOP" && ACI_GUARD_TERMINAL="$ACI_TERMINAL" python "$ACI_EDIT_DIR/syntax_guard.py" finish "$ACI_GUARD_STATE") >"$ACI_GUARD_STATE/feedback" || guard_status=$?
      exec 1>&$ACI_GUARD_STDOUT 2>&$ACI_GUARD_STDERR
      if [ "$ACI_PATCH_ONLY" = 0 ] && [ -n "$ACI_GUARD_RECOVERED" ]; then
        printf '%s\n' "$ACI_GUARD_RECOVERED"
      fi
      if [ "${ACI_EDIT_READBACK:-}" = block ] && [ "$ACI_TERMINAL" = 0 ] && [ "$guard_status" = 0 ]; then
        command /bin/cat "$ACI_GUARD_STATE/feedback"
        ACI_GUARD_DEFER_OUTPUT=1
        rm -f -- "$ACI_GUARD_STATE/feedback"
      else
        command /bin/cat "$ACI_GUARD_STATE/feedback" "$ACI_GUARD_STATE/output"
        rm -f -- "$ACI_GUARD_STATE/feedback" "$ACI_GUARD_STATE/output"
      fi
      return "$guard_status"
    }
  fi
  if [ "${ACI_EDIT_FILTER:-}" = 1 ]; then
    aci_edit_tool edit_filter
    # Native patch readers inside a compound edit/submit command must see the
    # accepted tree. Checkpoint before the ordinary `git diff` entry point.
    git() {
      if [ "${1:-}" = diff ]; then
        aci_edit_tool edit_filter --checkpoint
      fi
      command git "$@"
    }
  fi
  aci_edit_sum() {
    if [ "$ACI_INDEXED_TESTS" = 1 ]; then
      aci_edit_tool related_tests revision
    else
      git -C "$ACI_EDIT_TOP" diff --no-ext-diff --diff-filter=MD HEAD 2>/dev/null | cksum
    fi
  }
  if [ -z "${ACI_EDIT_CHANGED_PATHS:-}" ]; then
    ACI_EDIT_START=$(aci_edit_sum)
  fi
  aci_edit_changed() {
    if [ -n "${ACI_EDIT_CHANGED_PATHS:-}" ]; then
      [ -s "$ACI_EDIT_CHANGED_PATHS" ]
    else
      [ "$(aci_edit_sum)" != "$ACI_EDIT_START" ]
    fi
  }
  if [ "${ACI_EDIT_SCOPE:-}" = 1 ]; then
    aci_edit_tool edit_scope "$BASH_EXECUTION_STRING"
    ACI_SCOPE_START_STATUS=$?
    if [ "${ACI_EDIT_BOUND:-}" = 1 ]; then
      [ "$ACI_SCOPE_START_STATUS" = 0 ] || exit "$ACI_SCOPE_START_STATUS"
      # Recovery may restore a previously interrupted proposal before this call.
      ACI_EDIT_START=$(aci_edit_sum)
    fi
  fi
  aci_deliver_tests() {
    if [ "${ACI_EDIT_TESTS:-}" = 1 ] && [ "${ACI_TESTS_ISOLATED:-}" != 1 ] &&
       [ "$ACI_TERMINAL" = 0 ] && [ -f "$ACI_WORKSPACE_GIT_DIR/aci-tests/result.json" ]; then
      aci_edit_tool related_tests deliver
    fi
  }

  aci_finish() {
    ACI_COMMAND_STATUS=$?
    local feedback=""
    if [ "${ACI_SYNTAX_GUARD:-}" = 1 ]; then
      aci_syntax_finish || exit $?
    fi
    if [ "${ACI_EDIT_FILTER:-}" = 1 ]; then
      aci_edit_tool edit_filter --finish
    fi
    if [ "${ACI_EDIT_BOUND:-}" = 1 ]; then
      aci_edit_tool edit_scope --finish
    fi
    if [ "${ACI_TESTS_REUSE:-}" = 1 ] && [ "$ACI_COMMAND_STATUS" = 0 ]; then
      case $BASH_EXECUTION_STRING in
        *patch.txt*) ACI_COMMAND_TEXT="$BASH_EXECUTION_STRING" aci_edit_tool related_tests record-patch-export ;;
      esac
    fi
    if [ "$ACI_SUBMIT" = 0 ] && { [ "$ACI_PATCH_ONLY" = 0 ] || [ "$ACI_INDEXED_TESTS" = 0 ]; }; then
      if [ "${ACI_EDIT_SCOPE:-}" = 1 ] && { [ "${ACI_EDIT_SCOPE_APPLY:-}" = 1 ] || [ "${ACI_EDIT_SCOPE_RECEIPT:-}" = 1 ]; }; then
        aci_edit_tool edit_scope --finish
      fi
      if aci_edit_changed; then
        feedback=$(aci_edit_tool edit_report)
      fi
    fi
    aci_deliver_tests
    [ -z "$feedback" ] || printf '%s\n' "$feedback"
    if [ "${ACI_GUARD_DEFER_OUTPUT:-}" = 1 ]; then
      command /bin/cat "$ACI_GUARD_STATE/output"
      rm -f -- "$ACI_GUARD_STATE/output"
    fi
    exit "$ACI_COMMAND_STATUS"
  }

  # Deliver any completed result before the command, and again on completion.
  aci_deliver_tests
  trap 'aci_finish' EXIT
fi
