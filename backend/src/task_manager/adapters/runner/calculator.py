"""Offline loopback tests for the two calculator service tickets."""

NODE = "node@sha256:115c0283a4266dd3efe6c0cd3841738842d8fd66fb8b4fd2eebbaee2ff7d27b8"

# Never forward process output, exceptions or response bodies to a model or owner.
# Only these controller-defined diagnostics can leave the runner.
MESSAGES = {
    "start": "The service did not start on 127.0.0.1:3000.",
    "sum": "POST /api/sum must return HTTP 200 and JSON {sum: a + b} for numeric a and b.",
    "invalid": "POST /api/sum must return HTTP 400 for missing or non-numeric inputs.",
    "page": "GET / must return HTTP 200 and serve the contents of index.html. In server.js read index.html from __dirname with node:fs and send its exact bytes. Do not return hardcoded HTML.",
    "script": "Use an inline script with number1, number2, calculate and result elements.",
    "request": "Calculate must send one POST to /api/sum with JSON numeric fields a and b from the inputs.",
    "display": "Display the sum from the API response in the result element.",
}
CONTRACT = (
    "GET / serves index.html. POST /api/sum accepts numeric JSON fields a and b "
    "and returns JSON with sum. Invalid inputs return HTTP 400."
)


def failure_codes(output: bytes) -> str:
    lines = set(output.splitlines())
    return ",".join(key for key in MESSAGES if b"failed:" + key.encode() in lines)


def describe(profile: str, outcome: str, codes: str) -> str | None:
    if outcome == "timeout":
        return "The check exceeded its time limit."
    if outcome == "infrastructure" and profile in ("web.install", "web.build"):
        return "Check Docker and restore the locked package cache with make web-packages before resuming."
    if outcome == "infrastructure":
        return "The check runner could not complete the test."
    if outcome != "failed":
        return None
    if profile in ("calculator.integration", "calculator.api"):
        details = [msg for key, msg in MESSAGES.items() if key in codes.split(",")]
        return (
            " ".join(details)
            or "No detailed assertion was recorded. Verify the contract. " + CONTRACT
        )
    return {
        "calculator.ui": "Check for two numeric inputs, a Calculate button and a result area.",
        "web.install": "Use root package.json with the exact approved dependencies. Remove scripts, overrides and custom install settings.",
        "web.build": "Check the approved dependencies, relative imports, TypeScript types and component syntax. Every local import must be a direct ticket prerequisite.",
        "web.static": "Check for HTML tags or CSS declarations with balanced delimiters.",
        "node.manifest": "Use a valid package.json with only approved exact dependencies and no scripts.",
        "node.test": "Run at least one passing node:test case with only approved source dependencies.",
        "node.syntax": "Fix JavaScript syntax errors in the selected file.",
        "python.syntax": "Verify that all selected Python files compile.",
        "python.unittest": "Verify that unittest discovers tests and they all pass.",
        "fixture.add": "Check that adding two numbers returns the expected sum.",
    }.get(profile)


# Run the submitted server in a separate process. The trusted test harness has
# no host network, credentials, package installation or writable source tree.
API = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {spawn} = require('node:child_process');
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
const url = 'http://127.0.0.1:3000';
const server = spawn(process.execPath, ['server.js'], {stdio:'ignore'});
function fail(code) {
  console.log('failed:'+code);
  process.exitCode=1;
}
async function verify() {
  const post = data => fetch(url+'/api/sum', {
    method:'POST', headers:{'Content-Type':'application/json'},body:JSON.stringify(data)
  });
  let ready=false;
  for(let i=0;i<60 && server.exitCode===null;i++) {
    try { await post({a:0,b:0}); ready=true; break; } catch {await wait(30);}
  }
  if(!ready) return fail('start');
  try {
    for(const [a,b] of [[2,3],[-1,0],[1.5,2.25]]) {
      const response=await post({a,b});
      assert.equal(response.status,200);
      assert.equal((await response.json()).sum,a+b);
    }
  } catch { fail('sum'); }
  try {
    for(const data of [{a:'x',b:1},{a:1},{a:null,b:2}]) {
      assert.equal((await post(data)).status,400);
    }
  } catch { fail('invalid'); }
  const page=fs.readFileSync('index.html','utf8');
  try {
    const response=await fetch(url);
    assert.equal(response.status,200);
    assert.equal(await response.text(),page);
  } catch { fail('page'); }
  if(process.argv[1]!=='integration') return;
  // Exercise the UI separately so a broken GET cannot mask a bad POST.
  const elements={};
  for(const id of ['number1','number2','calculate','result']) {
    assert(page.includes('id="'+id+'"') || page.includes("id='"+id+"'"));
    elements[id]={value:'',textContent:'',get valueAsNumber(){return Number(this.value)},
      addEventListener(event,fn){this[event]=fn}};
  }
  let requests=0, valid=false, responded=false;
  const context=require('node:vm').createContext({
    document:{getElementById:id=>elements[id]},
    fetch:async (path,options)=>{
      requests++;
      try {
        assert.equal(path,'/api/sum');
        assert.equal(options.method.toUpperCase(),'POST');
        const {a,b}=JSON.parse(options.body);
        assert.equal(a,2.5);
        assert.equal(b,3);
        valid=true;
        const result=await fetch(url+path,options);
        assert.equal(result.status,200);
        assert.equal((await result.clone().json()).sum,5.5);
        responded=true;
        return result;
      } catch {
        fail(valid?'sum':'request');
        return new Response('{}',{status:400});
      }
    }
  });
  for(const match of page.matchAll(/<script[^>]*>([\s\S]*?)<\/script>/gi))
    require('node:vm').runInContext(match[1],context);
  elements.number1.value='2.5'; elements.number2.value='3';
  await elements.calculate.click();
  const displayed=()=>String(elements.result.textContent).includes('5.5');
  for(let i=0;i<50 && (!responded || !displayed());i++) await wait(20);
  if(requests!==1 || !valid) fail('request');
  else if(!responded || !displayed()) fail('display');
}
verify().catch(()=>fail('script')).finally(()=>server.kill());
"""
