# ipacta as the CA backend

These presets run FreeIPA's own integration tests against ipacta
instead of Dogtag.  ipacta provides `pki-ca`, `pki-kra`, `pki-acme`
and `python3-pki`, which is what the FreeIPA server packages require,
so the channel image is
built by installing the ipacta RPMs in the same dnf transaction as
FreeIPA; Dogtag is never pulled in.  `--ipacta-rpms` (or
`build.ipacta_rpms`) is what asks for that, and it combines with any
IPA source mode, because it replaces only the CA backend.

`hsm/README.md` covers the SoftHSM suite separately.

## Build the ipacta RPMs first

Everything here needs a directory of ipacta RPMs, and ipacta's own
Makefile builds them.

**Refresh the release string whenever HEAD has moved.**
`configure.ac` computes it with `m4_esyscmd_s([utils/get-vr
--release])`, and `m4_esyscmd_s` runs at *autoconf* time: the value is
frozen into `configure`, and from there into `ipacta.spec`.  No build
target re-runs autoconf, so `make srpm` will happily produce an RPM
whose filename names a commit it does not contain -- which is exactly
the kind of stale build that reads as a regression.  `autoreconf -i`
is not enough either, because `autom4te.cache` caches the expansion;
`-f` is what busts it:

```sh
cd /path/to/ipacta
autoreconf -if && ./configure
grep ^Release ipacta.spec        # must agree with: utils/get-vr --release
```

**Then build in a mock chroot**, which resolves the BuildRequires
itself:

```sh
make mock:fedora-46-x86_64       # -> mockbuild/*.noarch.rpm (~90s)
```

Two things to know about that target.  It starts with
`rm -rf mockbuild`, so copy out anything there you still want.  And on
a host whose mock-core-configs still has Fedora 46 as rawhide,
`/etc/mock/fedora-46-x86_64.cfg` is a symlink to
`fedora-rawhide-x86_64.cfg` and the two roots are the same; pick the
one that matches the preset's `dist:` once they diverge.

**Without mock**, build the source RPM on the host -- `rpmbuild -ts`
installs no BuildRequires, so this needs nothing but `rpm-build` --
and rebuild it in a throwaway container of the target release:

```sh
make srpm                        # -> rpmbuild/SRPMS/ipacta-*.src.rpm
mkdir -p /tmp/ipacta-rpms
podman run --rm -v "$PWD"/rpmbuild/SRPMS:/srpms:z \
    -v /tmp/ipacta-rpms:/out:z registry.fedoraproject.org/fedora:46 bash -c '
set -e
dnf -y install rpm-build >/dev/null
dnf -y builddep /srpms/ipacta-*.src.rpm >/dev/null
rpmbuild --define "_topdir /tmp/rpmb" --rebuild /srpms/ipacta-*.src.rpm
cp /tmp/rpmb/RPMS/noarch/*.rpm /out/'
```

The SRPM has to keep its `.src.rpm` suffix inside the container: dnf5's
`builddep` dispatches on the extension and reads any other name as a
package name.

Either way you get the same three packages -- `ipacta`,
`python3-ipacta`, `python3-ipacta-pki` -- and either directory can be
passed to `--ipacta-rpms`.  Check what came out before trusting a
result:

```sh
rpm -qlp mockbuild/ipacta-*.rpm | grep profiles/ca
```

## The script

`scripts/ipacta-tests.sh` drives all of the below: it bakes the channel
image once, then brings each preset up, runs it, reads its xunit report
and tears it down again, and prints a table at the end.

```sh
scripts/ipacta-tests.sh --list
scripts/ipacta-tests.sh --rpms /path/to/ipacta/mockbuild hsm/lwca vault
scripts/ipacta-tests.sh --build-rpms /path/to/ipacta --all
```

`--build-rpms` does the autoreconf dance and the mock build described
above, and checks the release string before it builds anything.
`--list` also says which presets are known to fail and why.  The rest of
this file is what the script does, for when it has to be done by hand.

## The four commands

Run them from the ci-freeipa tree.  `ensure` bakes the channel image
(slow, once per RPM set), `up` creates the containers, `run` runs
pytest, `down` collects the logs and tears the environment down.

```sh
P=env/presets/ipacta/vault.yaml
R=/path/to/ipacta/mockbuild          # or wherever the RPMs landed
freeipa-env ensure "$P" --ipa-from-distro --ipacta-rpms "$R" --build
freeipa-env up     "$P" --ipa-from-distro --ipacta-rpms "$R"
freeipa-env run    "$P"
freeipa-env down   "$P"
```

**The preset path is resolved against the current directory.**
`up`, `run`, `down` and `check` take a cwd-relative path and nothing
else: from the tree root that is `env/presets/ipacta/vault.yaml`.
`presets/ipacta/vault.yaml` and `ipacta/vault.yaml` do not fail
loudly, they report `0 ok, 0 failed, 1 missing`.  `blend` is the
exception — it accepts an env-relative path too.

## The presets here

| preset | what it covers |
| --- | --- |
| `vault.yaml` | the KRA's own transport, storage and audit keys in the internal NSS DB, plus vault archive/retrieve |
| `external-ca.yaml` | an ipacta CA signed by an external CA (`TestExternalCA`) |
| `external-ca-install.yaml` | switching an already installed ipacta CA to an external one |
| `external-ca-invalid-cert.yaml` | rejecting a bad externally signed CA certificate |
| `self-external-self.yaml` | self-signed, then external, then self-signed again |
| `pqc-mldsa-ca.yaml` | an ML-DSA CA signing key |
| `pqc-mldsa-services.yaml` | ML-DSA service keys under an RSA CA |
| `pqc-enrollment-ca-certs.yaml` | certmonger enrollment against an ML-DSA CA |
| `hsm/*` | the SoftHSM suite — see `hsm/README.md` |

The post-quantum presets need `--ca-key-type`, which arrived in
FreeIPA 4.14, so they cannot use the Fedora packages; each says so in
its header.

## Running one test

**Override the selection on any preset.**  Takes `file`,
`file::Class` or `file::Class::test`, repeatable:

```sh
freeipa-env run "$P" --tests \
    test_integration/test_vault.py::TestInstallKRA::test_create_and_retrieve_vault_master
```

**Take any upstream PRCI preset and swap the CA backend.**  This is
the general answer: `env/presets/prci/` holds the generated upstream
jobs, and `blend` merges a provider setup over one of them.  Write the
setup once:

```yaml
# ~/ipacta-podman.yaml
provider: podman
dist: 46
image: freeipa-current
build:
  ipacta_rpms: /path/to/ipacta/mockbuild
```

```sh
freeipa-env blend presets/prci/nightly-latest/test_vault.yaml \
    ~/ipacta-podman.yaml --name ipacta-test_vault
freeipa-env up  ~/.cache/freeipa-ci/generated/ipacta-test_vault.yaml
freeipa-env run ~/.cache/freeipa-ci/generated/ipacta-test_vault.yaml
```

The provider setup's keys replace the base's, except `name`, `run`,
`hosts` and `resources`, which stay with the test.  `build` is carried
into the generated preset, so no flag has to be repeated on `up` —
and it is the only way to reach a nested env, whose VM receives the
spec and never sees the command line.

## Running everything

`blend` takes a queue as well, and blends each job in it:

```sh
freeipa-env blend queues/gating.yaml ~/ipacta-podman.yaml --name ipacta-gating
freeipa-env queue run ~/.cache/freeipa-ci/generated/ipacta-gating.yaml \
    --runner local --dry-run
```

`queues/gating.yaml` is 31 jobs; `queues/nightly-latest.yaml` is the
full set.  `--runner local` runs them on this machine one at a time;
repeat `--runner user@host` to fan out.  `--limit N`, `--jobs
SUBSTRING` and `--keep-on-failure` are the useful ones while
bisecting.

## Reading the results

```sh
freeipa-env summary "$P"    # per-test, with the cause of each failure
freeipa-env logs    "$P"    # categorized; `ca` reads ipacta's journal namespace
freeipa-env report  "$P"    # self-contained results.html
```

The authoritative artifact is the xunit report at
`~/.local/state/freeipa-env/<env-name>/nosetests.xml`.  The secondary
`logs/collected/<host>/nosetests.xml` that `run` also prints has been
observed to lag a run behind; when the two disagree, believe the
first.

## Two things that will bite

**Tear every environment down when it is done, not just before the
next one.**  Each holds roughly 25 inotify instances against a default
`fs.inotify.max_user_instances` of 128.  Five live environments
exhaust it, `dbus-broker-launch` then fails with `Too many open
files`, and the next container never reaches `multi-user.target` —
which reads as a test failure and is not one.  `freeipa-env list`
shows what is still around, `prune` removes the dead ones and
`vms --stop` the qemu guests.

**A test that moves the clock needs a VM.**  Containers share the
host's `CLOCK_REALTIME`, so the podman provider drops `CAP_SYS_TIME`
and `date -s` fails.  `hsm/certfix-nested.yaml` is the worked example:
`provider: nested` with `inner: podman` on a throwaway qemu VM, plus
`allow_time_change: true`, which the provider refuses unless
`systemd-detect-virt` reports a hypervisor.
