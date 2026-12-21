import ctypes
import os
import subprocess
import sys
from pathlib import Path
import pytest
from source.core.subprocess_runner import external_popen


@pytest.mark.skipif(os.name != 'nt', reason='Windows DLL search path')
@pytest.mark.parametrize('fails', [False, True])
def test_external_spawn_restores_dll_directory(tmp_path, monkeypatch, fails):
    kernel = ctypes.windll.kernel32
    previous = ctypes.create_unicode_buffer(32768)
    kernel.GetDllDirectoryW(len(previous), previous)
    directory = str(tmp_path)
    kernel.SetDllDirectoryW(directory)
    original = subprocess.Popen
    try:
        if fails:
            def failure(*a, **kw):
                current = ctypes.create_unicode_buffer(32768)
                kernel.GetDllDirectoryW(len(current), current)
                assert current.value == ''
                raise OSError('spawn failed')
            monkeypatch.setattr(subprocess, 'Popen', failure)
            with pytest.raises(OSError):
                external_popen(['unused'])
        else:
            proc = external_popen([sys.executable, '-c', 'import _overlapped, asyncio; from playwright.sync_api import sync_playwright; print("OK")'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            out, err = proc.communicate(timeout=30)
            assert proc.returncode == 0, err
            assert out.strip() == 'OK'
        current = ctypes.create_unicode_buffer(32768)
        kernel.GetDllDirectoryW(len(current), current)
        assert current.value == directory
    finally:
        kernel.SetDllDirectoryW(previous.value or None)
