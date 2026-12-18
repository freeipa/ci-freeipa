import json
import os
import types

import pytest

from freeipa_env.envspec import EnvSpec
from freeipa_env import nested_provider
from freeipa_env.nested_provider import NestedError, NestedProvider

PRESET = os.path.join(os.path.dirname(__file__), '..', 'presets',
                      'nested-qemu-bootc.yaml')
NESTED_PODMAN_PRESET = os.path.join(os.path.dirname(__file__), '..',
                                    'presets', 'nested-qemu.yaml')


def test_a_second_up_is_refused_instead_of_orphaning_the_first_vms(tmp_path):
    (tmp_path / 'nested-state.json').write_text(json.dumps(
        {'vms': [{'id': 'freeipa-ci-abc123'}], 'remote_workdir': '/x'}))
    prov = NestedProvider(EnvSpec.from_file(PRESET), str(tmp_path))
    with pytest.raises(NestedError, match='freeipa-ci-abc123.*down'):
        prov.up()
    # nothing was provisioned or overwritten
    assert json.loads((tmp_path / 'nested-state.json').read_text())[
        'vms'] == [{'id': 'freeipa-ci-abc123'}]


def test_the_ci_tree_destination_is_made_before_it_is_rsynced(monkeypatch):
    """rsync creates only the last component of its destination, and
    _remote_ci() is two deep, so _bootstrap has to mkdir -p first."""
    calls = []
    monkeypatch.setattr(nested_provider, 'ssh_run',
                        lambda vm, cmd, **k: calls.append(('ssh', cmd)) or (0, ''))
    monkeypatch.setattr(nested_provider, 'rsync_to',
                        lambda vm, src, dst: calls.append(('rsync', dst)))
    prov = NestedProvider.__new__(NestedProvider)
    prov.spec = EnvSpec.from_file(NESTED_PODMAN_PRESET)
    prov.inner_type = 'podman'
    prov.workdir = '/tmp/nowhere'
    prov.logdir = '/tmp/nowhere/logs'
    prov._cfg = lambda key, default=None: (
        None if key == 'image_ref' else
        NestedProvider._cfg(prov, key, default))
    prov._bootstrap(types.SimpleNamespace(target='root@vm'))
    remote_ci = prov._remote_ci()
    first_rsync = next(i for i, (k, _) in enumerate(calls) if k == 'rsync')
    mkdirs = [c for k, c in calls[:first_rsync]
              if k == 'ssh' and c.startswith('mkdir -p')]
    assert any(remote_ci.lstrip('~/') in m for m in mkdirs), calls[:first_rsync]
