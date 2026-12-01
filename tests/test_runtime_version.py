"""评测运行指纹包含实际共享Commerce依赖，不混入机器绝对路径。"""
from importlib import metadata
from pathlib import Path
import commerce
import knowledge
from app.infrastructure import runtime_version


def fixture_tree(tmp_path,monkeypatch):
    app=tmp_path/'app';(app/'infrastructure').mkdir(parents=True);(app/'main.py').write_text('value=1\n')
    dependency=tmp_path/'distribution/commerce';(dependency/'sdk').mkdir(parents=True);(dependency/'__init__.py').write_text('__version__="0.1.0"\n');(dependency/'sdk/client.py').write_text('timeout=20\n')
    monkeypatch.setattr(runtime_version,'__file__',str(app/'infrastructure/runtime_version.py'))
    monkeypatch.setattr(commerce,'__file__',str(dependency/'__init__.py'))
    monkeypatch.setattr(metadata,'version',lambda name:'0.1.0')
    return dependency


def test_shared_commerce_source_change_invalidates_runtime_fingerprint(tmp_path,monkeypatch):
    dependency=fixture_tree(tmp_path,monkeypatch);before=runtime_version.app_source_fingerprint()
    (dependency/'sdk/client.py').write_text('timeout=45\n')
    assert runtime_version.app_source_fingerprint()!=before


def test_shared_commerce_distribution_version_is_part_of_runtime_fingerprint(tmp_path,monkeypatch):
    fixture_tree(tmp_path,monkeypatch);before=runtime_version.app_source_fingerprint()
    monkeypatch.setattr(metadata,'version',lambda name:'0.1.1')
    assert runtime_version.app_source_fingerprint()!=before


def test_identical_shared_source_has_same_fingerprint_under_different_machine_paths(tmp_path,monkeypatch):
    fixture_tree(tmp_path/'machine-a',monkeypatch);first=runtime_version.app_source_fingerprint()
    fixture_tree(tmp_path/'machine-b',monkeypatch)
    assert runtime_version.app_source_fingerprint()==first


def test_shared_knowledge_source_change_invalidates_runtime_fingerprint(tmp_path,monkeypatch):
    fixture_tree(tmp_path,monkeypatch)
    package=tmp_path/'distribution/knowledge';package.mkdir()
    (package/'__init__.py').write_text('__version__="0.1.0"\n')
    (package/'sdk.py').write_text('timeout=20\n')
    monkeypatch.setattr(knowledge,'__file__',str(package/'__init__.py'))
    before=runtime_version.app_source_fingerprint()
    (package/'sdk.py').write_text('timeout=30\n')
    assert runtime_version.app_source_fingerprint()!=before
