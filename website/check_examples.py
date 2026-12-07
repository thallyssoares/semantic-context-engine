"""Run the documented offline Python examples against the installed package."""
import re
import subprocess
import sys
import tempfile
from importlib.metadata import version
from pathlib import Path

if version('semantic-context-engine') != '0.3.0a1':
    raise SystemExit('Install semantic-context-engine[duckdb]==0.3.0a1 first.')
source = Path(__file__).parent / 'src/content/docs/docs/getting-started.md'
examples = re.findall(r'```python\n(.*?)\n```', source.read_text(encoding='utf-8'), re.S)
if len(examples) != 2:
    raise SystemExit('Expected exactly two Python examples on the getting started page.')
fixture = '''import duckdb
connection = duckdb.connect("analytics.duckdb")
connection.execute("CREATE TABLE sales(order_id INTEGER, revenue DOUBLE)")
connection.execute("INSERT INTO sales VALUES (1, 25.0), (2, 40.0)")
connection.close()
'''
with tempfile.TemporaryDirectory(prefix='sce-website-example-') as directory:
    for label, code in [('fixture', fixture), ('quickstart', examples[0] + '''\nview = load_view(storage, config.namespace)\nassert isinstance(view.index(), list)\ndetail = view.detail(["sales"], columns=["revenue"])\nassert detail["disponivel"] is True\nassert detail["objetos"][0]["chave"] == "sales"\nassert "status" not in detail\nassert view.detail([])["disponivel"] is False\n'''),
                        ('persistent', examples[1] + '\nassert result["status"] == "fresh"\n')]:
        result = subprocess.run([sys.executable, '-c', code], cwd=directory,
                                text=True, capture_output=True, timeout=60)
        if result.returncode:
            raise SystemExit(f'{label} failed:\n{result.stderr}')
        if label == 'quickstart' and result.stdout.strip() != 'published fresh':
            raise SystemExit(f'Unexpected quickstart output: {result.stdout!r}')
        if label == 'persistent' and not (Path(directory) / 'semantic-catalog').is_dir():
            raise SystemExit('Persistent catalog directory was not created.')
        print(f'{label}: passed')
