# ipacta on an HSM — FreeIPA's own HSM suite

These presets run `ipatests/test_integration/test_hsm.py` against
ipacta as the CA backend.  Every class derives from `BaseHSMTest`,
which creates a SoftHSM token on the master and installs with
`--token-name/--token-library-path/--token-password`, so the suite is
the real contract for ipacta's HSM support.

Two things the generated `prci/*` presets do not give us:

- **softhsm must be in the image.**  It is not an IPA dependency, so
  add it to the channel image with `--add-ipa-package softhsm`.
  `BaseHSMTest.install()` also runs `usermod pkiuser -a -G ods`, so the
  `ods` group has to exist — the softhsm package creates it.
- **The topology must match the class, not the PRCI job.**  The PRCI
  definitions run several of these classes on `master_1repl` even
  though the class declares `num_replicas = 0`; the spare replica is
  3300m of RAM that nothing uses.  The presets here size each env to
  what the class actually declares.

Build the image once, then run a preset:

```sh
P=env/presets/ipacta/hsm/lwca.yaml
python3 env/freeipa-env ensure "$P" --ipa-from-distro \
    --ipacta-rpms /tmp/ipacta-rpms --add-ipa-package softhsm --build
python3 env/freeipa-env up   "$P" --ipa-from-distro \
    --ipacta-rpms /tmp/ipacta-rpms --add-ipa-package softhsm
python3 env/freeipa-env run  "$P"
python3 env/freeipa-env down "$P"
```

## Which of these mean anything on which branch

`certfix.yaml` fails for two reasons, in this order, and neither of
them is the HSM.

**It cannot move the clock.**  `TestHSMcertFix` expires the system
certificates with `date -s '+3Years+1day'`, and a container has no
clock of its own: it shares the host's `CLOCK_REALTIME`, and a time
namespace is no help because `time_namespaces(7)` virtualizes only
`CLOCK_MONOTONIC` and `CLOCK_BOOTTIME`.  The podman provider therefore
drops `CAP_SYS_TIME`, and the test dies in setup with

```
['date', '-s', '+3Years+1day'] returned non-zero exit status 1
```

`certfix-nested.yaml` is the way around it: the same env, but the
containers run inside a throwaway qemu VM whose clock is expendable
(`allow_time_change: true`, which the provider refuses outside a VM).

**`pki-server cert-fix` is a stub.**  Underneath the clock problem,
ipacta's `cmd_cert_fix` prints "use certmonger" and exits 0, and its
parser does not accept the `--cert` / `--ldapi-socket` that
`ipa-cert-fix` passes.  Running `certfix-nested.yaml` on 2026-12-17
confirmed it: the clock moved to 2029, the certs expired,
`ipa-cert-fix` identified them, and then

```
pki-server cert-fix: error: unrecognized arguments:
  --ldapi-socket /run/slapd-IPA-TEST.socket --cert sslserver
  --cert subsystem --cert ca_ocsp_signing --cert ca_audit_signing
```

The implementation to port is Dogtag's `CertFixCLI`
(`pki/base/server/python/pki/server/cli/cert.py`).  Until it exists,
read a `certfix` failure as "not implemented", not "HSM broken".

The other three exercise code the HSM branch does change:

| preset | what it reaches |
| --- | --- |
| `lwca` | host CA key on the token signing a sub-CA certificate |
| `certrenewal` | KRA install against a non-extractable CA key, then renewal |
| `install-passwordfile` | PIN from a file, and a replica picking the token up from `ipaCaHSMConfiguration` |

Order to run them in: `lwca` first — it is the cheapest preset that
does a full HSM install, so it fails fast if the install path is
broken, and on top of that it is the only one that exercises
lightweight sub-CA keys on the token.
