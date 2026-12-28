"""allow_time_change: CAP_SYS_TIME, and the guard on where it may be used.

A container shares the control node's CLOCK_REALTIME, so a test that
runs `date -s` (TestHSMcertFix) moves the clock of the machine running
ci-freeipa. The cap is only granted when the spec asks for it, and then
only where that clock belongs to a throwaway VM.
"""
import os

import pytest

from freeipa_env import podman_provider
from freeipa_env.envspec import EnvSpec, EnvSpecError
from freeipa_env.podman_provider import PodmanError, PodmanProvider

PRESET = os.path.join(os.path.dirname(__file__), '..', 'presets', 'ipacta',
                      'hsm', 'certfix-nested.yaml')

BASE = {
    'name': 'timetest',
    'domain': 'ipa.test',
    'dist': '46',
    'image': 'freeipa-current',
    'hosts': [{'role': 'master', 'name': 'master1'}],
}


def spec(**extra):
    return EnvSpec.from_dict(dict(BASE, **extra))


def caps(s, tmp_path):
    args = PodmanProvider(s, str(tmp_path))._container_args(s.hosts[0], 0)
    return [args[i - 1] + ' ' + a
            for i, a in enumerate(args) if a.startswith('CAP_')]


@pytest.fixture(autouse=True)
def no_env_override(monkeypatch):
    monkeypatch.delenv(podman_provider.ALLOW_TIME_CHANGE_ENV, raising=False)


def test_the_clock_cap_is_dropped_by_default(tmp_path):
    assert caps(spec(), tmp_path) == ['--cap-drop CAP_SYS_TIME']


def test_allow_time_change_keeps_the_clock_cap(tmp_path):
    assert caps(spec(allow_time_change=True), tmp_path) == []


def test_a_non_boolean_allow_time_change_is_refused():
    with pytest.raises(EnvSpecError, match='true or false'):
        spec(allow_time_change='yes')


def test_the_guard_is_silent_when_the_flag_is_off(tmp_path, monkeypatch):
    monkeypatch.setattr(podman_provider, 'control_node_virt', lambda: 'none')
    PodmanProvider(spec(), str(tmp_path))._check_time_change()


def test_bare_metal_is_refused_rather_than_having_its_clock_moved(
        tmp_path, monkeypatch):
    monkeypatch.setattr(podman_provider, 'control_node_virt', lambda: 'none')
    prov = PodmanProvider(spec(allow_time_change=True), str(tmp_path))
    with pytest.raises(PodmanError, match='CAP_SYS_TIME'):
        prov._check_time_change()


def test_an_unknown_environment_is_refused_too(tmp_path, monkeypatch):
    # systemd-detect-virt missing: read it as bare metal, the cautious way
    monkeypatch.setattr(podman_provider, 'control_node_virt', lambda: '')
    prov = PodmanProvider(spec(allow_time_change=True), str(tmp_path))
    with pytest.raises(PodmanError, match='unknown environment'):
        prov._check_time_change()


def test_a_container_control_node_is_refused(tmp_path, monkeypatch):
    # in a container systemd-detect-virt names the runtime, not a
    # hypervisor, and the clock is still the host's
    monkeypatch.setattr(podman_provider, 'control_node_virt',
                        lambda: 'podman')
    monkeypatch.setattr(podman_provider.container_mode, 'in_container',
                        lambda: True)
    prov = PodmanProvider(spec(allow_time_change=True), str(tmp_path))
    with pytest.raises(PodmanError, match='CAP_SYS_TIME'):
        prov._check_time_change()


def test_a_vm_control_node_may_move_its_own_clock(tmp_path, monkeypatch):
    monkeypatch.setattr(podman_provider, 'control_node_virt', lambda: 'kvm')
    monkeypatch.setattr(podman_provider.container_mode, 'in_container',
                        lambda: False)
    PodmanProvider(spec(allow_time_change=True),
                   str(tmp_path))._check_time_change()


def test_the_env_override_accepts_the_clock_change_on_bare_metal(
        tmp_path, monkeypatch):
    monkeypatch.setattr(podman_provider, 'control_node_virt', lambda: 'none')
    monkeypatch.setenv(podman_provider.ALLOW_TIME_CHANGE_ENV, '1')
    PodmanProvider(spec(allow_time_change=True),
                   str(tmp_path))._check_time_change()


def test_the_certfix_preset_carries_the_flag_and_build_into_the_vm():
    """Only the spec travels to the VM, so --ipacta-rpms and
    --add-ipa-package have to be in it, not on the command line."""
    from freeipa_env.nested_provider import NestedProvider
    outer = EnvSpec.from_file(PRESET)
    assert outer.provider == 'nested' and outer.inner == 'podman'
    prov = NestedProvider.__new__(NestedProvider)
    prov.spec, prov.inner_type = outer, 'podman'
    inner = EnvSpec.from_dict(prov._inner_doc())
    assert inner.provider == 'podman'
    assert inner.allow_time_change is True
    assert inner.build['ipa_add'] == ['softhsm']
    # the inner runs from <remote_ci>/env (NestedProvider._remote_cmd), so
    # the path has to resolve from there onto the rsynced tree -- and stay
    # relative, since the control node's home is not the VM's
    rpms = inner.build['ipacta_rpms']
    assert not os.path.isabs(rpms), rpms
    assert os.path.normpath(os.path.join('/remote/ci/env', rpms)) == \
        '/remote/ci/env/generated/ipacta-rpms'


def test_the_plain_certfix_preset_does_not_ask_for_the_cap():
    plain = os.path.join(os.path.dirname(PRESET), 'certfix.yaml')
    assert EnvSpec.from_file(plain).allow_time_change is False
