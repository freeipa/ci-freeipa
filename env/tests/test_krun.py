import errno
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import uuid

import pytest

from freeipa_env import krunproc
from freeipa_env.vmbackend import KrunBackend, VMBackendError


def _client(dir_, name, hub):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    s.bind(os.path.join(dir_, name))
    s.connect(hub)
    return s


def _received(s, want):
    s.settimeout(1)
    got = []
    try:
        while want not in got:
            got.append(s.recv(100))
    except socket.timeout:
        pass
    return got


def test_the_hub_floods_each_frame_to_the_other_peers_and_exits_when_the_vms_are_gone(tmp_path):
    # darwin's sun_path is 104 bytes and pytest's numbered per-test dirs can
    # exceed it: the sockets live in a short throwaway dir instead
    short = os.path.join(tempfile.gettempdir(),
                         f'ci-krun-hub-{uuid.uuid4().hex[:8]}')
    os.mkdir(short)
    vm = subprocess.Popen(['sleep', '30'])
    (tmp_path / 'vm.pid').write_text(str(vm.pid))
    hub = os.path.join(short, 'hub.sock')
    t = threading.Thread(target=krunproc.hub, args=(hub, [str(tmp_path / 'vm.pid')]),
                         daemon=True)
    t.start()
    try:
        for _ in range(100):
            if os.path.exists(hub):
                break
            threading.Event().wait(0.05)
        a, b, c = (_client(short, n, hub) for n in 'abc')
        b.send(b'hello')
        c.send(b'hello')
        a.send(b'frame-from-A')
        assert b'frame-from-A' in _received(b, b'frame-from-A')
        assert b'frame-from-A' in _received(c, b'frame-from-A')
        a.settimeout(0.3)
        with pytest.raises(socket.timeout):
            a.recv(100)
    finally:
        vm.kill()
        vm.wait()
    t.join(10)
    assert not t.is_alive()
    shutil.rmtree(short, ignore_errors=True)


def test_the_hub_stays_up_for_vms_that_have_not_started_yet(tmp_path):
    # provision() starts the VMs one after another; a pidfile that already
    # holds a dead pid (a killed qemu, a stale file reused by a run that
    # picked the same segment name) must not end the hub while the other
    # VMs are still coming up — `started` needs a live pid, not merely a
    # readable pidfile.
    short = os.path.join(tempfile.gettempdir(),
                         f'ci-krun-hub-{uuid.uuid4().hex[:8]}')
    os.mkdir(short)
    dead = tmp_path / 'vm1.pid'
    dead.write_text('999999')            # a pid nothing owns
    hub = os.path.join(short, 'hub.sock')
    t = threading.Thread(target=krunproc.hub,
                         args=(hub, [str(dead), str(tmp_path / 'vm2.pid')]),
                         daemon=True)
    t.start()
    try:
        for _ in range(100):
            if os.path.exists(hub):
                break
            threading.Event().wait(0.05)
        # vm2 has not written its pidfile yet: the hub must still be there
        # well past the ~2 s select loop, serving frames. The hub only
        # knows a peer once it has seen a frame from it, so b announces
        # itself before a sends.
        vm = subprocess.Popen(['sleep', '30'])
        (tmp_path / 'vm2.pid').write_text(str(vm.pid))
        a, b = (_client(short, n, hub) for n in 'ab')
        b.send(b'hello')
        a.send(b'frame-from-A')
        assert b'frame-from-A' in _received(b, b'frame-from-A')
    finally:
        vm.kill()
        vm.wait()
    t.join(10)
    assert not t.is_alive()
    shutil.rmtree(short, ignore_errors=True)


@pytest.mark.skipif(not (shutil.which('mkfs.vfat') and shutil.which('mcopy')),
                    reason='needs dosfstools and mtools')
def test_the_seed_is_a_fat_image_with_the_files_cloud_init_reads(tmp_path):
    net = {'name': 'vm1', 'ip': '192.168.100.10', 'mac_ssh': '52:54:00:aa:00:01',
           'mac_priv': '52:54:00:bb:00:01',
           'hosts': [{'name': 'vm1', 'ip': '192.168.100.10'}]}
    KrunBackend({'backend': 'krun'})._seed(
        str(tmp_path), 'freeipa-ci-x', ['ssh-ed25519 AAAA test'], net)
    img = str(tmp_path / 'seed.img')

    def mtool(*args):
        return subprocess.run(args, check=True, capture_output=True, text=True).stdout

    user = mtool('mcopy', '-i', img, '::user-data', '-')
    for want in ('ssh-ed25519 AAAA test', '/etc/sysctl.d/50-pid-max.conf',
                 'systemd-sysctl.service'):
        assert want in user
    netcfg = mtool('mcopy', '-i', img, '::network-config', '-')
    assert '52:54:00:aa:00:01' in netcfg and '52:54:00:bb:00:01' in netcfg
    assert 'CIDATA' in mtool('mdir', '-i', img)


def test_unsupported_options_and_limits_are_refused_before_a_vm_starts():
    b = KrunBackend({'backend': 'krun'})
    with pytest.raises(VMBackendError, match='gpu'):
        b._check_krun([{'gpu': 'virgl'}])
    with pytest.raises(VMBackendError, match='usb'):
        b._check_krun([{'usb': ['1d6b:0002']}])
    with pytest.raises(VMBackendError, match='tpm'):
        b._check_krun([{'tpm': True}])
    with pytest.raises(VMBackendError, match=r'1\.\.16'):
        b._check_krun([{'cpus': 17}])
    long = KrunBackend({'backend': 'krun', 'state_dir': '/tmp/' + 'x' * 90})
    with pytest.raises(VMBackendError, match='too long'):
        long._check_krun([{}])
    b._check_krun([{'cpus': 16}])


def _eth(dst: bytes, src: bytes, payload: bytes = b'ok') -> bytes:
    return dst + src + b'\x08\x00' + payload


def test_the_hub_learns_macs_and_forwards_unicast_only_to_destination(tmp_path):
    short = os.path.join(tempfile.gettempdir(),
                         f'ci-krun-hub-{uuid.uuid4().hex[:8]}')
    os.mkdir(short)
    vm = subprocess.Popen(['sleep', '30'])
    (tmp_path / 'vm.pid').write_text(str(vm.pid))
    hub = os.path.join(short, 'hub.sock')
    t = threading.Thread(target=krunproc.hub, args=(hub, [str(tmp_path / 'vm.pid')]),
                         daemon=True)
    t.start()
    try:
        for _ in range(100):
            if os.path.exists(hub):
                break
            threading.Event().wait(0.05)
        a, b, c = (_client(short, n, hub) for n in 'abc')
        mac_a = b'\x52\x54\x00\x00\x00\x01'
        mac_b = b'\x52\x54\x00\x00\x00\x02'
        mac_c = b'\x52\x54\x00\x00\x00\x03'
        bcast = b'\xff' * 6
        # Broadcast announces each peer's MAC to the learning switch.
        ann_a = _eth(bcast, mac_a, b'ann-a')
        ann_b = _eth(bcast, mac_b, b'ann-b')
        ann_c = _eth(bcast, mac_c, b'ann-c')
        a.send(ann_a)
        b.send(ann_b)
        c.send(ann_c)
        assert ann_b in _received(a, ann_b)
        assert ann_c in _received(a, ann_c)
        assert ann_c in _received(b, ann_c)
        uni = _eth(mac_b, mac_a, b'unicast-ab')
        a.send(uni)
        assert uni in _received(b, uni)
        # c must NOT receive a unicast frame addressed to b's learned MAC.
        c.settimeout(0.25)
        with pytest.raises(socket.timeout):
            c.recv(100)
        # Broadcast from a still reaches both b and c.
        bc = _eth(bcast, mac_a, b'bcast-a')
        a.send(bc)
        assert bc in _received(b, bc)
        assert bc in _received(c, bc)
    finally:
        vm.kill()
        vm.wait()
    t.join(10)
    assert not t.is_alive()
    shutil.rmtree(short, ignore_errors=True)


def test_the_hub_keeps_peer_on_transient_send_error(tmp_path, monkeypatch):
    short = os.path.join(tempfile.gettempdir(),
                         f'ci-krun-hub-{uuid.uuid4().hex[:8]}')
    os.mkdir(short)
    vm = subprocess.Popen(['sleep', '30'])
    (tmp_path / 'vm.pid').write_text(str(vm.pid))
    hub = os.path.join(short, 'hub.sock')

    real_socket = socket.socket
    injected = {'done': False}

    class FlakyDgramSocket(real_socket):
        def sendto(self, data, address):
            if not injected['done'] and b'drop-me' in data:
                injected['done'] = True
                raise BlockingIOError(errno.EAGAIN, 'Resource temporarily unavailable')
            return super().sendto(data, address)

    monkeypatch.setattr(krunproc.socket, 'socket', FlakyDgramSocket)
    t = threading.Thread(target=krunproc.hub, args=(hub, [str(tmp_path / 'vm.pid')]),
                         daemon=True)
    t.start()
    try:
        for _ in range(100):
            if os.path.exists(hub):
                break
            threading.Event().wait(0.05)
        a, b = (_client(short, n, hub) for n in 'ab')
        mac_a = b'\x52\x54\x00\x00\x00\x11'
        mac_b = b'\x52\x54\x00\x00\x00\x22'
        bcast = b'\xff' * 6
        ann_a = _eth(bcast, mac_a, b'hi-a')
        ann_b = _eth(bcast, mac_b, b'hi-b')
        a.send(ann_a)
        b.send(ann_b)
        assert ann_b in _received(a, ann_b)
        # First unicast hits EAGAIN; peer b must NOT be evicted.
        a.send(_eth(mac_b, mac_a, b'drop-me'))
        after = _eth(mac_b, mac_a, b'still-alive')
        a.send(after)
        assert after in _received(b, after)
        assert injected['done'] is True
    finally:
        vm.kill()
        vm.wait()
    t.join(10)
    assert not t.is_alive()
    shutil.rmtree(short, ignore_errors=True)


def test_the_hub_throttles_liveness_checks_while_not_started(tmp_path, monkeypatch):
    short = os.path.join(tempfile.gettempdir(),
                         f'ci-krun-hub-{uuid.uuid4().hex[:8]}')
    os.mkdir(short)
    dead = tmp_path / 'vm1.pid'
    dead.write_text('999999')
    live_pidfile = tmp_path / 'vm2.pid'
    hub = os.path.join(short, 'hub.sock')

    real_alive = krunproc._alive
    calls = []

    def counting_alive(pid):
        calls.append(pid)
        return real_alive(pid)

    monkeypatch.setattr(krunproc, '_alive', counting_alive)
    t = threading.Thread(target=krunproc.hub,
                         args=(hub, [str(dead), str(live_pidfile)]),
                         daemon=True)
    t.start()
    vm = None
    try:
        for _ in range(100):
            if os.path.exists(hub):
                break
            threading.Event().wait(0.05)
        a, b = (_client(short, n, hub) for n in 'ab')
        b.send(b'hi')
        for i in range(30):
            a.send(f'burst-{i}'.encode())
        assert b'burst-29' in _received(b, b'burst-29')
        # 31 frames arrived before any VM started; _alive must be throttled,
        # not invoked once per frame.
        assert len(calls) <= 2
        # Now bring up a live VM long enough for the next 1 s tick to mark
        # `started`, then stop it so the hub exits cleanly.
        vm = subprocess.Popen(['sleep', '30'])
        live_pidfile.write_text(str(vm.pid))
        for _ in range(40):
            if vm.pid in calls:
                break
            threading.Event().wait(0.1)
        assert vm.pid in calls
    finally:
        if vm is not None:
            vm.kill()
            vm.wait()
    t.join(10)
    assert not t.is_alive()
    shutil.rmtree(short, ignore_errors=True)
