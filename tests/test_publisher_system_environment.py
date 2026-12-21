import os
import subprocess
import sys
from pathlib import Path
import config


def test_accountless_publisher_preserves_system_environment(monkeypatch):
    monkeypatch.setenv('SystemRoot', 'test-system-root')
    monkeypatch.setenv('NAVER_PW', 'must-not-forward')
    env = config.build_publisher_env(None)
    assert {k.upper(): v for k, v in env.items()}['SYSTEMROOT'] == 'test-system-root'
    assert 'NAVER_PW' not in env


def test_publisher_imports_with_minimal_legacy_environment():
    p = subprocess.run([sys.executable, str(Path(__file__).parents[1]/'source/NaverAutoWrite/main.py'), '--help'],
                       env={'PYTHONIOENCODING': 'utf-8'}, capture_output=True,
                       encoding='utf-8', errors='replace', timeout=30)
    assert p.returncode == 0, p.stderr
    assert '--md' in p.stdout

