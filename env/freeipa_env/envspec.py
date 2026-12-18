"""env.yaml schema (B1).

An env spec describes the full set of hosts in a test environment and how
to build them:

  name: base-xmlrpc              # env id: container/network prefix
  provider: podman               # podman (default) | external
  domain: ipa.test
  domain_level: 1
  dist: 44                       # fedora dist (podman provider)
  image: freeipa-current         # abstract build channel (podman provider);
                                 # resolved to the concrete image by the
                                 # provider at up time; per-host override
  build:                         # build the IPA RPMs ourselves (podman provider)
    srpm: ~/freeipa/dist/srpms       # .src.rpm or dir of them (make srpms);
                                     # a leading ~ is expanded against the
                                     # local user's home at parse time
    force: false                   # rebuild the channel image even if present
  dns_forwarder: 8.8.8.8         # resolv.conf for non-controller hosts and
                                 # the installer's --forwarder default
  hosts:
    - {role: master, name: master1}
    - {role: client, name: client1}
    - {role: external-master, name: ad1, address: 10.0.0.5}   # external
  resources:                     # per-role overrides (defaults below)
    master: {memory: 1800m, memory-swap: 2500m}
  run:
    mode: base                   # base | integration
    setup_dns: true
    setup_kra: true
    forwarder: 8.8.8.8           # explicit; else --auto-forwarders
    tests: [test_xmlrpc]
    ignore: [test_xmlrpc/test_dns_plugin.py]
    deselect: [test_x::y]
    args: []                     # extra ipa-run-tests args
"""

import os

from dataclasses import dataclass, field
from typing import Optional


class EnvSpecError(Exception):
    pass


# roles of the second IPA deployment, named as the framework names them
TRUSTED_ROLES = ('trusted_master', 'trusted_replica', 'trusted_client')


@dataclass
class HostSpec:
    role: str
    name: str
    address: Optional[str] = None     # external host (SSH-reachable)
    user: Optional[str] = None        # external: SSH user (default root)
    port: Optional[int] = None        # external: SSH port
    image: Optional[str] = None       # per-host image override
    os: Optional[str] = None          # ad host: samba (we provision it)
    ip: Optional[str] = None          # address peers use (default: address)

    @classmethod
    def from_dict(cls, d, idx):
        for req in ('role', 'name'):
            if req not in d:
                raise EnvSpecError(f'hosts[{idx}]: missing {req!r}')
        return cls(**d)

    @property
    def is_external(self):
        return bool(self.address)

    @property
    def is_ad(self):
        """An Active Directory domain controller, not an IPA host"""
        return self.role == 'ad'

    @property
    def is_trusted(self):
        """A host of the second IPA deployment (the test framework's
        TRUSTED_IPA domain), for tests that need two IPA realms"""
        return self.role in TRUSTED_ROLES


@dataclass
class RunSpec:
    mode: str = 'integration'         # base | integration
    setup_dns: bool = True
    setup_kra: bool = True
    forwarder: Optional[str] = None   # None -> --auto-forwarders (or
                                      # --no-forwarders for internal nets)
    network_internal: bool = False    # no egress: --no-forwarders
    tests: list = field(default_factory=list)
    ignore: list = field(default_factory=list)
    deselect: list = field(default_factory=list)
    args: list = field(default_factory=list)

    @classmethod
    def from_dict(cls, d):
        if d is None:
            return cls()
        known = {f for f in cls.__dataclass_fields__}
        unknown = set(d) - known
        if unknown:
            raise EnvSpecError(f'run: unknown keys {sorted(unknown)}')
        return cls(**d)


@dataclass
class EnvSpec:
    name: str
    domain: str
    provider: str = 'podman'
    dist: Optional[str] = None
    image: Optional[str] = None
    domain_level: int = 1
    fips: bool = False
    ipv6: bool = True
    dns_forwarder: Optional[str] = None
    # podman network subnets; the defaults collide with other projects'
    # podman networks on a shared host, so a preset may override them
    subnet_v4: Optional[str] = None
    subnet_v6: Optional[str] = None
    admin_name: str = 'admin'
    admin_password: str = 'Secret123'
    # the Active Directory domain of the hosts with the `ad` role
    ad_domain: str = 'ad.test'
    # the domain of the hosts with a `trusted_*` role: another IPA deployment
    trusted_domain: str = 'trusted.test'
    dirman_password: str = 'Secret123'
    hosts: list = field(default_factory=list)
    resources: dict = field(default_factory=dict)
    run: Optional[RunSpec] = None
    # build the IPA RPMs ourselves (design doc §3.10): the podman provider
    # compiles the SRPM (make srpms) in the freeipa-ci/build image and bakes
    # the channel full image from the result.
    # {srpm: path, force: bool, ipacta_rpms: dir, ipa_add: [dnf spec]}
    # ipacta_rpms and ipa_add are the env-file spellings of --ipacta-rpms
    # and --add-ipa-package; a nested env needs them here, because only the
    # spec travels to the VM that runs the inner provider.
    build: Optional[dict] = None
    # nested provider (design doc §3.9): get a VM through a backend, then
    # run the inner provider (default podman) inside it
    inner: Optional[str] = None
    vm: Optional[dict] = None
    # ssh key the framework uses to reach every host ({type, bits}); the
    # external provider generates it on the master. type is an ssh-keygen -t name.
    framework_key: Optional[dict] = None
    # let the containers set the clock (CAP_SYS_TIME), which they are
    # normally denied: a container shares the host's CLOCK_REALTIME, so a
    # test that runs `date -s` would move the clock of the machine running
    # ci-freeipa. Only for an env whose podman runs on a throwaway VM --
    # the podman provider refuses it elsewhere. See podman_provider.py.
    allow_time_change: bool = False
    raw: dict = field(default_factory=dict, repr=False)

    # Defaults mirror ipatests/azure/templates/variables-fedora.yml.
    DEFAULT_RESOURCES = {
        'master': {'memory': '1800m', 'memory-swap': '2500m'},
        'replica': {'memory': '1800m', 'memory-swap': '2500m'},
        'client': {'memory': '512m', 'memory-swap': '1024m'},
        'external': {'memory': '1800m', 'memory-swap': '2500m'},
        'ad': {'memory': '1536m', 'memory-swap': '2048m'},
    }

    @classmethod
    def from_dict(cls, d):
        for req in ('name', 'domain'):
            if req not in d:
                raise EnvSpecError(f"missing top-level {req!r}")
        known = {f for f in cls.__dataclass_fields__ if f != 'raw'}
        unknown = set(d) - known
        if unknown:
            raise EnvSpecError(f'unknown top-level keys {sorted(unknown)}')
        spec = cls(**{k: v for k, v in d.items() if k in known}, raw=d)
        spec.hosts = [HostSpec.from_dict(h, i)
                      for i, h in enumerate(spec.hosts)]
        if not spec.hosts:
            raise EnvSpecError('env needs at least one host')
        if not any(h.role == 'master' for h in spec.hosts):
            raise EnvSpecError('env needs a master host')
        if (any(h.is_trusted for h in spec.hosts)
                and not any(h.role == 'trusted_master' for h in spec.hosts)):
            raise EnvSpecError('trusted_* hosts need a trusted_master')
        if (any(h.is_trusted for h in spec.hosts)
                and spec.trusted_domain.lower() == spec.domain.lower()):
            raise EnvSpecError('trusted_domain must differ from domain')
        spec.run = RunSpec.from_dict(d.get('run'))
        if spec.build is not None:
            if not isinstance(spec.build, dict):
                raise EnvSpecError('build: must be a mapping')
            known = {'srpm', 'force', 'ipacta_rpms', 'ipa_add'}
            unknown = set(spec.build) - known
            if unknown:
                raise EnvSpecError(f'build: unknown keys {sorted(unknown)}')
            add = spec.build.get('ipa_add')
            if add is not None and not (isinstance(add, list)
                                        and all(isinstance(x, str)
                                                for x in add)):
                raise EnvSpecError('build: ipa_add must be a list of dnf '
                                   'specs')
            if spec.build.get('ipacta_rpms'):
                spec.build['ipacta_rpms'] = os.path.expanduser(
                    spec.build['ipacta_rpms'])
            if spec.build.get('srpm'):
                # the SRPM path is consumed on the control node as an argv
                # element (no shell), so expand a leading ~ here
                spec.build['srpm'] = os.path.expanduser(spec.build['srpm'])
            elif not spec.build.get('ipacta_rpms'):
                # ipacta_rpms on its own is a CA-backend swap on top of a
                # dnf IPA source, which needs no SRPM
                raise EnvSpecError('build: srpm (path to .src.rpm or dir) '
                                   'is required')
        if spec.framework_key is not None:
            fk = spec.framework_key
            if not isinstance(fk, dict):
                raise EnvSpecError('framework_key: must be a mapping')
            unknown = set(fk) - {'type', 'bits'}
            if unknown:
                raise EnvSpecError(f'framework_key: unknown keys {sorted(unknown)}')
            if not isinstance(fk.get('type', 'ed25519'), str):
                raise EnvSpecError('framework_key: type must be a ssh-keygen -t name')
        if not isinstance(spec.allow_time_change, bool):
            raise EnvSpecError('allow_time_change: must be true or false')
        if spec.provider not in ('podman', 'external', 'nested'):
            raise EnvSpecError(f'provider must be podman|external|nested, '
                               f'got {spec.provider!r}')
        if spec.provider == 'nested':
            if not isinstance(spec.vm, dict) or not spec.vm.get('backend'):
                raise EnvSpecError(
                    f'env needs a `vm:` block with a `backend` '
                    f'(ssh | command | openstack | ...) for the nested '
                    f'provider')
            if spec.inner is not None and not isinstance(spec.inner, str):
                raise EnvSpecError(f'`inner` must be a provider name')
        return spec

    @classmethod
    def from_file(cls, path):
        import yaml
        with open(path) as f:
            d = yaml.safe_load(f)
        if not isinstance(d, dict):
            raise EnvSpecError(f'{path}: not a mapping')
        return cls.from_dict(d)

    @property
    def realm(self):
        return self.domain.upper()

    def hosts_by_role(self, role):
        return [h for h in self.hosts if h.role == role]

    @property
    def controllers(self):
        """IPA servers (master + replicas) that run the framework."""
        return [h for h in self.hosts if h.role in ('master', 'replica')]

    @property
    def master(self):
        return self.hosts_by_role('master')[0]

    def resource(self, role):
        # a trusted_* host needs what the same role of the first deployment does
        role = role[len('trusted_'):] if role in TRUSTED_ROLES else role
        d = dict(self.DEFAULT_RESOURCES.get(role, self.DEFAULT_RESOURCES['client']))
        d.update(self.resources.get(role, {}))
        return d

    def host_fqdn(self, h):
        """FQDN for a host: <name>.<domain> unless it is external (its own
        FQDN is authoritative; name is a label only). An AD host is named in
        the AD domain, a trusted_* host in the trusted domain."""
        return f'{h.name}.{self.host_domain(h)}'

    def host_domain(self, h):
        if h.is_ad:
            return self.ad_domain
        if h.is_trusted:
            return self.trusted_domain
        return self.domain

    def podman_image(self, h):
        img = h.image or self.image
        if not img:
            raise EnvSpecError(f'no image for host {h.name} '
                               f'(set image: or hosts[].image)')
        return img

    def network_name(self):
        return f'env-{self.name}'

    def container_name(self, h):
        # <name>_<role>_<index-within-role>
        idx = [x for x in self.hosts if x.role == h.role].index(h) + 1
        return f'{self.name}_{h.role}_{idx}'
