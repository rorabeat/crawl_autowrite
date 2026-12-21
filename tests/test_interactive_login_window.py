import ast
from pathlib import Path
from unittest.mock import patch

def test_general_login_worker_is_interactive():
    tree = ast.parse(Path('source/ui/app.py').read_text(encoding='utf-8'))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'PreloginWorker')
    calls = [n for n in ast.walk(cls) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == 'run_prelogin']
    assert any(k.arg == 'interactive' and isinstance(k.value, ast.Constant) and k.value.value is True for k in calls[0].keywords)

def test_login_cli_uses_common_session():
    text = Path('source/NaverAutoWrite/prelogin.py').read_text(encoding='utf-8')
    assert 'with chrome_session(playwright, profile)' in text
    assert 'require_chrome_auth(context, interactive=' in text
    assert 'context.close()' not in text
