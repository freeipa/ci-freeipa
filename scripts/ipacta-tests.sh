#!/bin/bash
# ipacta-tests.sh — run FreeIPA's integration tests against the ipacta CA
# backend, one preset at a time, and print a table of what passed.
#
# Each preset is a separate FreeIPA deployment: the script brings it up,
# runs its tests, reads the xunit report and tears it down again. The
# teardown is not optional housekeeping -- a live environment holds about
# 25 inotify instances against a default fs.inotify.max_user_instances of
# 128, so a handful of leftovers makes the *next* environment fail to
# boot in a way that looks like a test failure. Hence: always tear down,
# even on failure or Ctrl-C, unless --keep says otherwise.
#
# Usage:
#   scripts/ipacta-tests.sh --list
#   scripts/ipacta-tests.sh --build-rpms ~/GIT/ipacta hsm/lwca vault
#   scripts/ipacta-tests.sh --rpms ~/GIT/ipacta/mockbuild --all
#   scripts/ipacta-tests.sh --rpms DIR vault \
#       --tests test_integration/test_vault.py::TestInstallKRA::test_create_and_retrieve_vault_master
#
# Run it from the ci-freeipa tree (preset paths are resolved against the
# current directory).
set -uo pipefail

CI_ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
PRESET_DIR=env/presets/ipacta
FREEIPA_ENV=(python3 env/freeipa-env)
STATE_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/freeipa-env"

RPMS=
BUILD_SRC=
ALL=0
KEEP=0
DRY=0
UNIT=0
REBUILD=1
VERBOSE=0
SELECTED=()
EXTRA_TESTS=()

die() { echo "ipacta-tests: $*" >&2; exit 2; }

usage() {
    sed -n '2,/^set -uo/p' "${BASH_SOURCE[0]}" | sed 's/^# \?//; $d'
    cat <<'EOF'
Options:
  --list              show the known presets and exit
  --all               run every preset that works from the distro packages
  --rpms DIR          directory of ipacta RPMs (required unless --build-rpms)
  --build-rpms SRC    build them first from the ipacta checkout SRC, with
                      mock, refreshing the release string; implies --rpms
                      SRC/mockbuild
  --tests T           run T instead of the preset's own tests (repeatable;
                      only meaningful with a single preset)
  --keep              leave the environment up after the run (see the
                      inotify note above; tear it down yourself)
  --unit              also run ipacta's and ci-freeipa's unit suites
  --no-rebuild        trust the channel image already on this host instead
                      of baking it from the RPMs once at the start
  -v, --verbose       stream the raw output of every phase instead of the
                      per-test progress lines
  --dry-run           print what would run
  -h, --help          this text
EOF
}

# ---------------------------------------------------------------- presets
# A preset is named by its path under env/presets/ipacta without the .yaml:
# "vault", "hsm/lwca". NEEDS_SRPM ones cannot use the distribution's
# FreeIPA and are therefore left out of --all.
NEEDS_SRPM=" pqc-mldsa-ca pqc-mldsa-services pqc-enrollment-ca-certs "

known_presets() {
    (cd "$CI_ROOT" && find "$PRESET_DIR" -name '*.yaml' \
        | sed "s|^$PRESET_DIR/||; s|\.yaml$||" | sort)
}

preset_path() { echo "$PRESET_DIR/$1.yaml"; }

# The pqc presets cannot use the distribution's FreeIPA (4.13 has no
# ML-DSA in caIPAserviceCert's signingAlgsAllowed). They need a 4.14+
# SRPM named in the spec's build.srpm, and `ensure` has no --srpm flag
# to supply one from here, so the spec is the only place it can come
# from.
has_build_srpm() { python3 -c "
import sys, yaml
d = yaml.safe_load(open(sys.argv[1])) or {}
raise SystemExit(0 if (d.get('build') or {}).get('srpm') else 1)" \
    "$(preset_path "$1")"; }

provider_of() { python3 -c "
import sys, yaml
print(yaml.safe_load(open(sys.argv[1])).get('provider', 'podman'))" \
    "$(preset_path "$1")"; }


note_for() {
    case " $1 " in
        *" hsm/certfix "*)        echo "cannot pass under podman: needs a clock it may move; use hsm/certfix-nested" ;;
        *" hsm/certfix-nested "*) echo "expected to fail: pki-server cert-fix is still a stub" ;;
        *" vault "*)              echo "flaky by ~74%: upstream Fernet key bug (freeipa-vault-urlsafe-b64.patch)" ;;
        *) case "$NEEDS_SRPM" in *" $1 "*) echo "needs a FreeIPA >= 4.14 SRPM (scripts/make-srpms.sh)" ;; esac ;;
    esac
}

# -------------------------------------------------------------- arguments
while [ $# -gt 0 ]; do
    case "$1" in
        --list)        ALL=0; LIST=1; shift ;;
        --all)         ALL=1; shift ;;
        --rpms)        [ $# -ge 2 ] || die "--rpms needs a directory"; RPMS=$2; shift 2 ;;
        --build-rpms)  [ $# -ge 2 ] || die "--build-rpms needs a source directory"; BUILD_SRC=$2; shift 2 ;;
        --tests)       [ $# -ge 2 ] || die "--tests needs a test id"; EXTRA_TESTS+=("$2"); shift 2 ;;
        --keep)        KEEP=1; shift ;;
        --unit)        UNIT=1; shift ;;
        --no-rebuild)  REBUILD=0; shift ;;
        -v|--verbose)  VERBOSE=1; shift ;;
        --dry-run)     DRY=1; shift ;;
        -h|--help)     usage; exit 0 ;;
        -*)            die "unknown option $1 (try --help)" ;;
        *)             SELECTED+=("$1"); shift ;;
    esac
done

cd "$CI_ROOT" || die "cannot enter $CI_ROOT"

if [ "${LIST:-0}" = 1 ]; then
    printf '%-26s %s\n' PRESET NOTE
    while read -r p; do printf '%-26s %s\n' "$p" "$(note_for "$p")"; done < <(known_presets)
    exit 0
fi

# ------------------------------------------------------------ preset list
if [ "$ALL" = 1 ]; then
    [ ${#SELECTED[@]} -eq 0 ] || die "--all takes no preset names"
    while read -r p; do
        case "$NEEDS_SRPM" in *" $p "*) continue ;; esac
        SELECTED+=("$p")
    done < <(known_presets)
fi
[ ${#SELECTED[@]} -gt 0 ] || die "name at least one preset, or --all (--list shows them)"
[ ${#EXTRA_TESTS[@]} -eq 0 ] || [ ${#SELECTED[@]} -eq 1 ] \
    || die "--tests applies to one preset at a time"

for p in "${SELECTED[@]}"; do
    [ -f "$(preset_path "$p")" ] || die "no such preset: $p (--list shows them)"
    case "$NEEDS_SRPM" in
        *" $p "*)
            has_build_srpm "$p" || die \
"$p needs FreeIPA >= 4.14: the distribution's 4.13 has no ML-DSA entry in
    caIPAserviceCert's signingAlgsAllowed, so the install cannot issue its
    own service certificates. Build an SRPM from a FreeIPA master checkout
    and name it in the preset, because \`ensure\` takes no --srpm:

        scripts/make-srpms.sh ~/freeipa
        # then add to $(preset_path "$p"):
        #   build:
        #     srpm: /path/to/freeipa-4.14.*.src.rpm"
            ;;
    esac
done

# -------------------------------------------------------------- the RPMs
announce_tree() {
    local src=$1 branch head n dirty=""
    [ -d "$src" ] || die "--build-rpms: not a directory: $src"
    [ -f "$src/configure.ac" ] || die "--build-rpms: no configure.ac in $src"

    # Say which tree is being built. A repo with several worktrees pins a
    # different branch to each directory, so the obvious one is not
    # necessarily the one carrying the work: building ~/GIT/ipacta while
    # the HSM branch sits in another worktree silently produces RPMs
    # without it, and the run that follows is an hour of nothing.
    # not ${DRY:+...}: DRY is "0" when off, which is a non-empty string
    echo "== ipacta RPMs: $([ "$DRY" = 1 ] && echo 'would be ')built from"
    echo "   tree    $src"
    if ! (cd "$src" && git rev-parse --is-inside-work-tree) >/dev/null 2>&1; then
        echo "   branch  (not a git checkout -- cannot say what this contains)"
        return 0
    fi
    branch=$(cd "$src" && git branch --show-current 2>/dev/null)
    head=$(cd "$src" && git log --oneline -1 2>/dev/null)
    (cd "$src" && git diff --quiet HEAD 2>/dev/null) || dirty=" (+ uncommitted changes)"
    echo "   branch  ${branch:-<detached HEAD>}$dirty"
    echo "   head    $head"
    (cd "$src" && git worktree list 2>/dev/null | grep -q . ) && {
        n=$(cd "$src" && git worktree list 2>/dev/null | wc -l)
        [ "${n:-1}" -gt 1 ] && echo "   note    this repo has $n worktrees;" \
            "\`git worktree list\` shows which branch is where"
    }
    return 0
}

build_rpms() {
    local src=$1 log t0 want have branch head
    [ -d "$src" ] || die "--build-rpms: not a directory: $src"
    branch=$(cd "$src" && git branch --show-current 2>/dev/null)
    head=$(cd "$src" && git log --oneline -1 2>/dev/null)
    log="$STATE_DIR/ipacta-rpm-build.log"
    mkdir -p "$(dirname "$log")"
    t0=$SECONDS
    # The release comes from m4_esyscmd_s at autoconf time and is frozen
    # into configure; -f is needed because autom4te.cache keeps the old
    # expansion. Without it an RPM can name a commit it does not contain.
    {
        echo "### $(date -Is)  $src  ${branch:-<detached>}  $head"
        echo "### autoreconf -if"
    } >"$log"
    if ! ( cd "$src" && autoreconf -if && ./configure \
            && make "mock:${MOCK_ROOT:-fedora-46-x86_64}" ) >>"$log" 2>&1; then
        echo "-- last 20 lines of $log --" >&2
        tail -20 "$log" >&2
        die "RPM build failed; full log: $log"
    fi

    want=$(cd "$src" && utils/get-vr --release)
    have=$(cd "$src" && sed -n 's/^Release: *//p' ipacta.spec | sed 's/%.*//')
    [ "$want" = "$have" ] \
        || die "ipacta.spec says release $have but git says $want (stale configure?)"
    printf '   ok     built %-28s %6ds  %s\n' "$want" "$((SECONDS - t0))" "$log"
}

if [ -n "$BUILD_SRC" ]; then
    [ -z "$RPMS" ] || die "--rpms and --build-rpms are exclusive"
    announce_tree "$BUILD_SRC"
    [ "$DRY" = 1 ] || build_rpms "$BUILD_SRC"
    RPMS="$BUILD_SRC/mockbuild"
fi
[ -n "$RPMS" ] || die "need --rpms DIR or --build-rpms SRC"
if [ "$DRY" != 1 ]; then
    [ -d "$RPMS" ] || die "not a directory: $RPMS"
    compgen -G "$RPMS/*.noarch.rpm" >/dev/null || die "no RPMs in $RPMS"
    echo "== ipacta RPMs: $(cd "$RPMS" && echo *.noarch.rpm)"
fi

# --------------------------------------------------------------- progress
# `freeipa-env run` relays pytest's output, which is thousands of lines of
# live logging. Two line shapes carry the actual progress:
#
#   test_integration/test_hsm.py::TestHSMLWCA::test_mod_lwca [ipatests...
#   PASSED [100%][ipatests.pytest_ipa.integration] Collecting logs from: ...
#
# The verdict must be anchored on the percentage: bare "ERROR  ipatests..."
# lines are ordinary log records, not test results. Everything goes to a
# file and only the digest reaches the terminal, with the line number in
# that file so a failure can be opened straight at the right place.
progress_filter() {
    local logfile=$1
    # The elapsed column uses systime(), a GNU awk extension. Where
    # there is no gawk, drop the digest rather than failing the run:
    # tee has already written everything to the log.
    if ! command -v gawk >/dev/null; then
        cat >/dev/null
        echo "   (no gawk: progress digest disabled, see $logfile)"
        return 0
    fi
    gawk -v logf="$logfile" '
        function emit(verdict, name, pct,   mark) {
            mark = (verdict == "PASSED")  ? "ok  " :
                   (verdict == "SKIPPED") ? "skip" :
                   (verdict == "ERROR")   ? "ERR " : "FAIL"
            printf "   %s %-54s %4s %5ds  %s:%d\n", mark,
                   (name == "" ? "?" : name), pct,
                   (t0 ? systime() - t0 : 0), logf, NR
            fflush(); cur = ""; t0 = 0
        }
        function pct_of(line,   p) {
            if (!match(line, /\[[ ]*[0-9]+%\]/)) return "?"
            p = substr(line, RSTART, RLENGTH); gsub(/[\[\] ]/, "", p); return p
        }
        # a nodeid at the start of a line opens a test -- but pytest puts
        # the setup/teardown outcome on that same line ("... ERROR [100%]"),
        # so look for an inline verdict first or it is swallowed here
        /^test_integration\/.*::/ {
            n = split($1, a, "::"); name = a[n]
            if (match($0, /[ \t](PASSED|FAILED|ERROR|SKIPPED)[ \t]*\[[ ]*[0-9]+%\]/)) {
                v = substr($0, RSTART, RLENGTH); sub(/^[ \t]+/, "", v)
                sub(/[ \t]*\[.*$/, "", v)
                if (cur == "") { cur = name; t0 = systime() }
                emit(v, name, pct_of($0)); next
            }
            cur = name; t0 = systime()
            printf "   ..   %s\n", name; fflush(); next
        }
        # a verdict on its own line. It must carry the percentage: a bare
        # "ERROR   ipatests.pytest_ipa..." is an ordinary log record.
        /^(PASSED|FAILED|ERROR|SKIPPED)[ \t]*\[[ ]*[0-9]+%\]/ {
            emit($1, cur, pct_of($0)); next
        }
        END { if (cur != "") emit("ERROR", cur, "?") }
    '
}

# Run one freeipa-env phase, keeping its output in a file. `run` also gets
# the progress digest; the quieter phases just report how long they took.
phase() {
    local p=$1 name=$2; shift 2
    local wd log t0 rc
    wd="$STATE_DIR/$(env_name "$p")/logs"
    mkdir -p "$wd"
    log="$wd/ipacta-tests-$name.log"
    t0=$SECONDS
    if [ "$VERBOSE" = 1 ]; then
        "${FREEIPA_ENV[@]}" "$@" 2>&1 | tee "$log"
        rc=${PIPESTATUS[0]}
    elif [ "$name" = run ]; then
        echo "   (log: $log)"
        "${FREEIPA_ENV[@]}" "$@" 2>&1 | tee "$log" | progress_filter "$log"
        rc=${PIPESTATUS[0]}
    else
        "${FREEIPA_ENV[@]}" "$@" >"$log" 2>&1
        rc=$?
        printf "   %-5s %-52s %9ds  %s\n" \
               "$([ $rc = 0 ] && echo 'ok' || echo 'FAIL')" \
               "$name" "$((SECONDS - t0))" "$log"
    fi
    return $rc
}

# ----------------------------------------------------------------- runner
CURRENT=
cleanup() {
    [ -n "$CURRENT" ] || return 0
    [ "$KEEP" = 1 ] && { echo "== --keep: leaving $CURRENT up"; return 0; }
    echo "== tearing down $CURRENT"
    phase "$CURRENT" down down "$(preset_path "$CURRENT")" >/dev/null 2>&1
    CURRENT=
}
trap 'cleanup; exit 130' INT TERM
trap cleanup EXIT

RESULTS=()
run_one() {
    local p=$1 path ok fail rc
    path=$(preset_path "$p")
    echo
    echo "=================================================================="
    echo "== $p   $(date -Is)"
    [ -n "$(note_for "$p")" ] && echo "== note: $(note_for "$p")"
    echo "=================================================================="
    # a preset carrying build.srpm is compiled from it; everything else
    # installs the distribution's FreeIPA
    local src=(--ipa-from-distro)
    has_build_srpm "$p" && src=()

    if [ "$DRY" = 1 ]; then
        echo "   ensure $path ${src[*]} --ipacta-rpms $RPMS"
        echo "   up     $path ${src[*]} --ipacta-rpms $RPMS"
        echo "   run    $path ${EXTRA_TESTS[*]:-}"
        echo "   down   $path"
        RESULTS+=("$p|dry-run|")
        return 0
    fi

    [ "$(provider_of "$p")" = nested ] && stage_nested_rpms

    CURRENT=$p
    if ! phase "$p" ensure ensure "$path" "${src[@]}" --ipacta-rpms "$RPMS"; then
        RESULTS+=("$p|ENSURE FAILED|"); cleanup; return 1
    fi
    if ! phase "$p" up up "$path" "${src[@]}" --ipacta-rpms "$RPMS"; then
        RESULTS+=("$p|UP FAILED|"); cleanup; return 1
    fi

    local args=(run "$path")
    for t in "${EXTRA_TESTS[@]:-}"; do [ -n "$t" ] && args+=(--tests "$t"); done
    phase "$p" run "${args[@]}"
    rc=$?

    read -r ok fail < <(xunit_counts "$p")
    RESULTS+=("$p|${ok:-0} ok, ${fail:-0} failed|exit $rc")
    cleanup
    return $rc
}

# The authoritative artifact is the workdir's nosetests.xml; the block
# `run` echoes from logs/collected/ has been seen to lag a run behind.
xunit_counts() {
    local x="$STATE_DIR/$(env_name "$1")/nosetests.xml"
    [ -f "$x" ] || { echo "0 0"; return; }
    python3 - "$x" <<'PY'
import sys, xml.etree.ElementTree as ET
try:
    r = ET.parse(sys.argv[1]).getroot()
except Exception:
    print(0, 0); raise SystemExit
sub = r.find('testsuite')
s = r if r.tag == 'testsuite' else (sub if sub is not None else r)
ok = bad = 0
for tc in s.iter('testcase'):
    if [c for c in tc if c.tag in ('failure', 'error')]:
        bad += 1
    elif [c for c in tc if c.tag == 'skipped']:
        pass
    else:
        ok += 1
print(ok, bad)
PY
}

env_name() { python3 -c "
import sys, yaml
print(yaml.safe_load(open(sys.argv[1]))['name'])" "$(preset_path "$1")"; }

# A nested env ships only the spec to its VM, so the RPM directory has to
# travel inside the rsynced tree: the preset names it relative to
# <remote_ci>/env, which is env/generated/ipacta-rpms here.
stage_nested_rpms() {
    local dst=env/generated/ipacta-rpms
    echo "== nested env: staging the RPMs into $dst (they travel with the tree)"
    mkdir -p "$dst" && rm -f "$dst"/*.rpm
    cp "$RPMS"/*.noarch.rpm "$dst"/ || die "could not stage RPMs into $dst"
}

# ------------------------------------------------------------------- unit
run_unit() {
    echo; echo "== unit: ci-freeipa"
    ( cd "$CI_ROOT" && python3 -m pytest env/tests -q 2>&1 | tail -1 )
    if [ -n "$BUILD_SRC" ] && [ -d "$BUILD_SRC/tests" ]; then
        echo "== unit: ipacta ($BUILD_SRC)"
        ( cd "$BUILD_SRC" && PYTHONPATH=src python3 -m pytest tests/ -q 2>&1 | tail -1 )
    else
        echo "== unit: ipacta skipped (no --build-rpms checkout to run it in)"
    fi
}

# -------------------------------------------------------------------- go
# Bake the channel image once from these RPMs. `ensure --build` forces a
# rebuild, which is what picks up a new RPM set -- but it costs minutes,
# so it happens here rather than once per preset.
if [ "$REBUILD" = 1 ]; then
    first=
    for p in "${SELECTED[@]}"; do
        [ "$(provider_of "$p")" = nested ] && continue
        first=$p; break
    done
    bake_src=(--ipa-from-distro)
    [ -n "$first" ] && has_build_srpm "$first" && bake_src=()
    if [ -z "$first" ]; then
        echo "== only nested presets selected: the image is built on the VM"
    elif [ "$DRY" = 1 ]; then
        echo "== would bake the channel image once:"
        echo "   ensure $(preset_path "$first") ${bake_src[*]} --ipacta-rpms $RPMS --build"
    else
        # podman's image build is several hundred lines of dnf; keep it
        # in a file like every other phase
        bake_log="$STATE_DIR/ipacta-image-build.log"
        mkdir -p "$STATE_DIR"
        echo "== baking the channel image from $RPMS (once, for every preset)"
        bake_t0=$SECONDS
        if [ "$VERBOSE" = 1 ]; then
            "${FREEIPA_ENV[@]}" ensure "$(preset_path "$first")" "${bake_src[@]}" \
                --ipacta-rpms "$RPMS" --build 2>&1 | tee "$bake_log"
            bake_rc=${PIPESTATUS[0]}
        else
            "${FREEIPA_ENV[@]}" ensure "$(preset_path "$first")" "${bake_src[@]}" \
                --ipacta-rpms "$RPMS" --build >"$bake_log" 2>&1
            bake_rc=$?
        fi
        if [ "$bake_rc" != 0 ]; then
            echo "-- last 20 lines of $bake_log --" >&2
            tail -20 "$bake_log" >&2
            die "channel image build failed; full log: $bake_log"
        fi
        printf '   ok     image %-28s %6ds  %s\n' \
            "$(sed -n 's/.*-> *\(freeipa-ci[^ ]*\).*/\1/p' "$bake_log" | tail -1)" \
            "$((SECONDS - bake_t0))" "$bake_log"
    fi
fi

FAILED=0
for p in "${SELECTED[@]}"; do
    run_one "$p" || FAILED=1
done
[ "$UNIT" = 1 ] && run_unit

echo
echo "=================================================================="
printf '%-26s %-18s %s\n' PRESET RESULT ''
for r in "${RESULTS[@]}"; do
    IFS='|' read -r p res extra <<<"$r"
    printf '%-26s %-18s %s\n' "$p" "$res" "$extra"
done
echo "=================================================================="
exit $FAILED
