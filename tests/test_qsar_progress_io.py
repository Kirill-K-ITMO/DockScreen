"""Windows sharing violations must affect the indicator, never scientific results."""
import json
import os
import sys

import pytest

from src.qsar import worker


def test_atomic_result_write_retries_transient_sharing_violation(tmp_path,monkeypatch):
    path=tmp_path/'response.json'
    worker.save(path,{'old':True})
    replace=worker.os.replace
    calls=[]
    def locked_then_available(source,destination):
        calls.append(destination)
        if len(calls)<3: raise PermissionError(13,'simulated Windows sharing violation')
        replace(source,destination)
    monkeypatch.setattr(worker.os,'replace',locked_then_available)
    monkeypatch.setattr(worker.time,'sleep',lambda _:None)
    worker.save(path,{'result':42})
    assert len(calls)==3
    assert json.loads(path.read_text(encoding='utf-8'))=={'result':42}
    assert not list(tmp_path.glob('*.tmp'))


def test_critical_write_still_fails_and_preserves_previous_result(tmp_path,monkeypatch):
    path=tmp_path/'response.json';worker.save(path,{'old':True})
    calls=[]
    def locked(*args): calls.append(args);raise PermissionError(13,'locked')
    monkeypatch.setattr(worker.os,'replace',locked)
    monkeypatch.setattr(worker.time,'sleep',lambda _:None)
    with pytest.raises(PermissionError): worker.save(path,{'new':True})
    assert len(calls)==6
    assert json.loads(path.read_text(encoding='utf-8'))=={'old':True}
    assert not list(tmp_path.glob('*.tmp'))


def test_worker_completes_even_when_progress_is_permanently_locked(tmp_path,monkeypatch,capsys):
    request,response=tmp_path/'request.json',tmp_path/'response.json'
    worker.save(request,{'action':'train'})
    replace=worker.os.replace
    def locked_indicator(source,destination):
        if destination.name=='progress.json': raise PermissionError(13,'locked indicator')
        replace(source,destination)
    monkeypatch.setattr(worker.os,'replace',locked_indicator)
    monkeypatch.setattr(worker.time,'sleep',lambda _:None)
    monkeypatch.setattr(sys,'argv',['worker.py',str(request),str(response)])
    def fitted(request,progress):
        for trial in range(3): progress('training',completed=trial+1,total=3,model='KNeighborsClassifier')
        return {'models':[{'model_id':'KNeighborsClassifier','status':'success'}]}
    monkeypatch.setattr(worker,'train',fitted)
    assert worker.main()==0
    assert json.loads(response.read_text(encoding='utf-8'))['models'][0]['status']=='success'
    assert capsys.readouterr().err.count('Warning: progress indicator')==1
    assert not list(tmp_path.glob('*.tmp'))


@pytest.mark.skipif(os.name!='nt',reason='Windows file-sharing API')
def test_real_windows_read_handle_does_not_break_progress_or_corrupt_file(tmp_path):
    import ctypes
    from ctypes import wintypes
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    create=kernel.CreateFileW
    create.argtypes=[wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,ctypes.c_void_p,wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE]
    create.restype=wintypes.HANDLE
    close=kernel.CloseHandle;close.argtypes=[wintypes.HANDLE];close.restype=wintypes.BOOL
    path=tmp_path/'progress.json';worker.save(path,{'completed':0})
    handle=create(str(path),0x80000000,1,None,3,0,None)  # read access + FILE_SHARE_READ; deliberately no SHARE_DELETE.
    if handle==ctypes.c_void_p(-1).value: raise ctypes.WinError(ctypes.get_last_error())
    try:
        assert not worker.report_progress(path,{'completed':1})
        assert json.loads(path.read_text(encoding='utf-8'))=={'completed':0}
        assert not list(tmp_path.glob('*.tmp'))
    finally: close(handle)
    assert worker.report_progress(path,{'completed':2})
    assert json.loads(path.read_text(encoding='utf-8'))=={'completed':2}
