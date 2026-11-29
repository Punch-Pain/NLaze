# NLaze v6 fish shell integration (spec §1, §2, §4, §5, §10)
# Source this file in config.fish, or `nlaze init` installs it.
#
# Kill switches (either stops the hook immediately):
#   set -g NLAZE_DISABLE 1
#   touch ~/.config/nlaze/disabled        # also works outside fish
#   NLAZE_DISABLE_FILE=/path             # override the file location

function __nlaze_postexec --on-event fish_postexec
    set -l last_status $status

    # Recursion guard: never react to our own eval'd correction or to any
    # command spawned while a decision is being rendered (audit §6).
    if set -q __nlaze_running; and test "$__nlaze_running" = "1"
        return
    end

    if set -q NLAZE_DISABLE; and test "$NLAZE_DISABLE" = "1"
        return
    end
    set -l disable_file "$HOME/.config/nlaze/disabled"
    if set -q XDG_CONFIG_HOME; and test -n "$XDG_CONFIG_HOME"
        set disable_file "$XDG_CONFIG_HOME/nlaze/disabled"
    end
    if set -q NLAZE_DISABLE_FILE; and test -n "$NLAZE_DISABLE_FILE"
        set disable_file "$NLAZE_DISABLE_FILE"
    end
    if test -f "$disable_file"
        return
    end

    # fish_postexec passes the whole line as ONE $argv element (verified on
    # fish 4.9.3), so "$argv" is required; unquoted would explode into words.
    set -l cmd_line "$argv"
    if test -z "$cmd_line"
        return
    end

    set -l nlaze_bin (set -q NLAZE_BIN; and echo "$NLAZE_BIN"; or echo "nlaze")
    set -l payload ($nlaze_bin --json hook-postexec --status $last_status \
        --cwd "$PWD" -- "$cmd_line" 2>/dev/null)
    if test -z "$payload"
        return
    end

    # ONE json parse (was four python3 forks per command, audit §6).
    set -l fields (printf '%s' "$payload" | python3 -c '
import sys, json
d = json.load(sys.stdin)
print(d.get("action", "passthrough"))
print(d.get("correction", ""))
print(int(round(float(d.get("confidence", 0)) * 100)))
print(d.get("head", ""))
print(d.get("flag", ""))
' 2>/dev/null)
    set -l action $fields[1]
    if test "$action" = "passthrough" -o -z "$action"
        return
    end
    set -l corr $fields[2]
    set -l conf $fields[3]
    set -l head $fields[4]
    set -l flag $fields[5]

    switch "$action"
        case auto
            echo "[nlaze auto] $corr"
            set -g __nlaze_running 1
            eval "$corr"
            set -e __nlaze_running

        case certify_head
            echo "NLaze wants to auto-correct to: $corr"
            echo "Model confidence: $conf%. This is a one-time request."
            read -l -P "Allow auto-correcting to '$head'? [yes/no] " ans
            if test "$ans" = "yes" -o "$ans" = "y"
                $nlaze_bin feedback --input="$cmd_line" --correction="$corr" --accept --certify=head --head="$head" >/dev/null 2>&1
                set -g __nlaze_running 1
                eval "$corr"
                set -e __nlaze_running
            else
                $nlaze_bin feedback --input="$cmd_line" --correction="$corr" --reject --certify=head --head="$head" >/dev/null 2>&1
            end

        case certify_flag
            echo "NLaze wants to auto-correct to: $corr"
            echo "The command '$head' is allowed, but flag '$flag' may be dangerous."
            read -l -P "Allow this flag? [yes/no] " ans
            if test "$ans" = "yes" -o "$ans" = "y"
                $nlaze_bin feedback --input="$cmd_line" --correction="$corr" --accept --certify=flag --head="$head" --flag="$flag" >/dev/null 2>&1
                set -g __nlaze_running 1
                eval "$corr"
                set -e __nlaze_running
            else
                $nlaze_bin feedback --input="$cmd_line" --correction="$corr" --reject --certify=flag --head="$head" --flag="$flag" >/dev/null 2>&1
            end

        case confirm confirm_mild
            read -l -P "[nlaze] Did you mean: $corr ? [y/N] " ans
            if test "$ans" = "y" -o "$ans" = "Y" -o "$ans" = "yes"
                $nlaze_bin feedback --input="$cmd_line" --correction="$corr" --accept >/dev/null 2>&1
                set -g __nlaze_running 1
                eval "$corr"
                set -e __nlaze_running
            else
                $nlaze_bin feedback --input="$cmd_line" --correction="$corr" --reject >/dev/null 2>&1
            end

        case confirm_high
            echo "[nlaze HIGH DANGER] Proposed correction is destructive/privileged:"
            echo "  $corr"
            read -l -P "Type 'yes' to execute (any other input cancels): " ans
            if test "$ans" = "yes"
                set -g __nlaze_running 1
                eval "$corr"
                set -e __nlaze_running
            end
    end
end
