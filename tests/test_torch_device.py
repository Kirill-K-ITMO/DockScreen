"""Policy controls with fake CUDA; these tests do not exercise GPU kernels."""
import json
import sys
from types import SimpleNamespace
import pytest
from src.core.torch_device import requested_device,resolve_device,save_device

@pytest.mark.parametrize('mode,cuda,available,expected',[
    ('auto',None,False,'cpu'),('auto','13.2',True,'cuda:0'),
    ('auto','13.2',False,'cpu'),('cpu','13.2',True,'cpu'),
    ('gpu','13.2',True,'cuda:0')])
def test_policy(monkeypatch,mode,cuda,available,expected):
    monkeypatch.setenv('CUDA_VISIBLE_DEVICES','4')
    fake=SimpleNamespace(__version__='2.15.0',version=SimpleNamespace(cuda=cuda,hip=None),
        cuda=SimpleNamespace(is_available=lambda:available,get_device_name=lambda _: 'fake GPU'))
    monkeypatch.setitem(sys.modules,'torch',fake)
    actual=resolve_device(mode)
    assert actual['device']==expected and actual['requested']==mode
    assert actual['cuda_visible_devices']=='4'
    assert __import__('os').environ['CUDA_VISIBLE_DEVICES']=='4'

def test_gpu_requires_cuda_build_and_device(monkeypatch):
    fake=SimpleNamespace(__version__='cpu',version=SimpleNamespace(cuda=None,hip=None))
    monkeypatch.setitem(sys.modules,'torch',fake)
    with pytest.raises(ValueError,match='CPU fallback is disabled'):resolve_device('gpu')

def test_configuration_default_override_and_save(tmp_path,monkeypatch):
    monkeypatch.delenv('DOCKSCREEN_TORCH_DEVICE',raising=False)
    assert requested_device(tmp_path)=='auto'
    (tmp_path/'settings').mkdir()
    path=tmp_path/'settings/app_settings.json'
    path.write_text(json.dumps({'vina_executable':'custom-vina'}))
    save_device(tmp_path,'cpu')
    assert json.loads(path.read_text())=={'vina_executable':'custom-vina','torch_device':'cpu'}
    assert requested_device(tmp_path)=='cpu'
    monkeypatch.setenv('DOCKSCREEN_TORCH_DEVICE','gpu')
    assert requested_device(tmp_path)=='gpu'
    assert requested_device(tmp_path,'cpu')=='cpu'
    with pytest.raises(ValueError):save_device(tmp_path,'cuda')
