import pytest
import yaml

from freeipa_env.envspec import EnvSpec, EnvSpecError
from freeipa_env.external_provider import ExternalProvider

DOC = {
    'name': 'two-ipa', 'domain': 'ipa.test', 'trusted_domain': 'b.test',
    'provider': 'external',
    'hosts': [
        {'role': 'master', 'name': 'master1.ipa.test', 'address': '10.0.0.1',
         'ip': '192.168.100.10'},
        {'role': 'client', 'name': 'client1.ipa.test', 'address': '10.0.0.2',
         'ip': '192.168.100.11'},
        {'role': 'trusted_master', 'name': 'master1.b.test',
         'address': '10.0.0.3', 'ip': '192.168.100.12'},
        {'role': 'trusted_client', 'name': 'client1.b.test',
         'address': '10.0.0.4', 'ip': '192.168.100.13'},
    ],
}


def test_trusted_hosts_are_named_in_the_trusted_domain():
    spec = EnvSpec.from_dict(dict(DOC, hosts=[
        {'role': 'master', 'name': 'master1'},
        {'role': 'trusted_master', 'name': 'master1'}]))
    master, trusted = spec.hosts
    assert spec.host_fqdn(master) == 'master1.ipa.test'
    assert spec.host_fqdn(trusted) == 'master1.b.test'
    assert trusted.is_trusted and not master.is_trusted


def test_a_trusted_host_is_sized_like_its_role_in_the_first_deployment():
    spec = EnvSpec.from_dict(DOC)
    assert spec.resource('trusted_master') == spec.resource('master')
    assert spec.resource('trusted_client') == spec.resource('client')


def test_the_config_has_a_trusted_ipa_domain(tmp_path):
    ExternalProvider(EnvSpec.from_dict(DOC), str(tmp_path))._write_config()
    cfg = yaml.safe_load((tmp_path / 'ipa-test-config.yaml').read_text())
    ipa, trusted = cfg['domains']
    assert (ipa['name'], ipa['type']) == ('ipa.test', 'IPA')
    assert [h['role'] for h in ipa['hosts']] == ['master', 'client']
    assert (trusted['name'], trusted['type']) == ('b.test', 'TRUSTED_IPA')
    # the framework's roles of that domain are those of the first one
    assert [h['role'] for h in trusted['hosts']] == ['master', 'client']


def test_trusted_hosts_need_a_trusted_master():
    with pytest.raises(EnvSpecError, match='trusted_master'):
        EnvSpec.from_dict(dict(DOC, hosts=[
            DOC['hosts'][0], DOC['hosts'][3]]))


def test_the_trusted_domain_must_differ():
    with pytest.raises(EnvSpecError, match='differ'):
        EnvSpec.from_dict(dict(DOC, trusted_domain='IPA.test'))
