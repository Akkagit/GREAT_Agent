"""A release key must survive restarts without replacing an existing trust pin."""
import importlib.util
import json
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location('release_key_subject', Path(__file__).resolve().parents[1] / 'connector_release.py')
subject = importlib.util.module_from_spec(spec)
spec.loader.exec_module(subject)


@pytest.fixture
def vault(monkeypatch):
    class MemoryVault:
        values = {}
        def __init__(self, root): self.root = str(root)
        def read(self, name): return self.values.get((self.root, name))
        def write(self, record, name): self.values[self.root, name] = record
    monkeypatch.setattr(subject, 'ConfigStore', MemoryVault)
    return MemoryVault


def test_key_generation_reuses_identity_and_never_exports_private_material(tmp_path, vault):
    root, public = tmp_path/'private', tmp_path/'public.json'
    private, fingerprint = subject.keypair(root, public, 'release-1', create=True)
    again, repeated = subject.keypair(root, public, 'release-1', create=True)
    assert private.private_bytes_raw() == again.private_bytes_raw() and fingerprint == repeated
    assert set(json.loads(public.read_text())) == {'release-1'}
    assert 'private' not in public.read_text().lower()
    assert subject.keypair(root, public, 'release-1')[1] == fingerprint


def test_different_publisher_or_public_key_is_never_silently_replaced(tmp_path, vault):
    root, public = tmp_path/'private', tmp_path/'public.json'
    subject.keypair(root, public, 'release-1', create=True)
    original = public.read_bytes()
    with pytest.raises(ValueError, match='rotation'):
        subject.keypair(root, public, 'release-2', create=True)
    assert public.read_bytes() == original
    public.write_text('{"release-1":"different-key"}')
    with pytest.raises(ValueError, match='differ'):
        subject.keypair(root, public, 'release-1', create=True)
    assert public.read_text() == '{"release-1":"different-key"}'


def test_publication_never_creates_a_missing_private_identity(tmp_path, vault):
    with pytest.raises(ValueError, match='not provisioned'):
        subject.keypair(tmp_path/'missing', tmp_path/'public.json', 'release-1')
    assert not (tmp_path/'public.json').exists() and not vault.values


def test_invalid_key_identity_is_rejected_before_state_creation(tmp_path, vault):
    with pytest.raises(ValueError, match='Invalid'):
        subject.keypair(tmp_path/'private', tmp_path/'public.json', 'invalid/key', create=True)
    assert not vault.values and not (tmp_path/'public.json').exists()
