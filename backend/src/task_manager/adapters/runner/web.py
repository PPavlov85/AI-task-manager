"""Fixed checks for approved web files inside the network-isolated runner."""

NODE_SYNTAX = """
const fs = require('node:fs');
const files = fs.readdirSync('.', {recursive:true}).filter(f => fs.statSync(f).isFile());
if (files.length !== 1) throw Error();
require('node:child_process').execFileSync(process.execPath,['--check','./'+files[0]]);
"""

NODE_TEST = """
const fs = require('node:fs');
const files = fs.readdirSync('.', {recursive:true}).filter(
  f => /[.]test[.](js|mjs|cjs)$/.test(f) && fs.statSync(f).isFile()
);
if (!files.length) throw Error();
// Run via stdin so child tests cannot inherit the harness's -e argument.
require('node:child_process').execFileSync(process.execPath, ['-'], {input: `
  const files = ${JSON.stringify(files)};
  const stream = require('node:test').run({files, concurrency:1});
  process.exitCode = 1;
  let passed = false, failed = false;
  stream.on('test:pass', t => {
    if (!t.skip && !t.todo && !files.includes(t.name) && t.name !== t.file) passed = true;
  });
  stream.on('test:fail', () => failed = true);
  stream.on('end', () => {if (passed && !failed) process.exitCode = 0;});
  stream.resume();
`});
"""

MANIFEST = """
from pathlib import Path
import json
def unique(pairs):
    assert len(pairs) == len(dict(pairs))
    return dict(pairs)
manifest, = Path('.').rglob('package.json')
data = json.loads(manifest.read_text(),object_pairs_hook=unique)
assert isinstance(data,dict) and data
assert data.keys() <= {'name','private','version','type','dependencies'}
assert data.get('type','commonjs') in ('commonjs','module')
assert isinstance(data.get('private',True),bool)
assert all(isinstance(data.get(key,''),str) for key in ('name','version'))
assert data.get('dependencies',{}) == json.loads(Path('approved.json').read_text())
"""

STATIC = r"""
from html.parser import HTMLParser
from pathlib import Path
import re
file, = [f for f in Path('.').rglob('*') if f.is_file()]
source = file.read_text().strip()
assert source and chr(0) not in source
if file.suffix == '.html':
    class Page(HTMLParser):
        tags = 0
        def handle_starttag(self,tag,attrs):
            self.tags += 1
    page = Page()
    page.feed(source)
    page.close()
    assert page.tags
else:
    # A structural smoke test, not a browser rendering check.
    css = re.sub(r'''(?:/\*.*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')''', '', source, flags=re.S)
    stack = []
    pairs = {'}':'{',')':'(',']':'['}
    for char in css:
        if char in pairs:
            assert stack and stack.pop() == pairs[char]
        elif char in pairs.values():
            stack.append(char)
    assert not stack and '{' in css and ':' in css
"""
