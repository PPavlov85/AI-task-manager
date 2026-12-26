"""Offline loopback tests for the two calculator service tickets."""

NODE = "node@sha256:115c0283a4266dd3efe6c0cd3841738842d8fd66fb8b4fd2eebbaee2ff7d27b8"

# Run the submitted server in a separate process. The trusted test harness has
# no host network, credentials, package installation or writable source tree.
API = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {spawn} = require('node:child_process');
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
const url = 'http://127.0.0.1:3000';
const server = spawn(process.execPath, ['server.js'], {stdio:'ignore'});
async function verify() {
  const post = data => fetch(url+'/api/sum', {
    method:'POST', headers:{'Content-Type':'application/json'},body:JSON.stringify(data)
  });
  for(let i=0;i<60;i++) {
    if(server.exitCode!==null) throw Error('server exited');
    try { await post({a:0,b:0}); break; } catch {await wait(30);}
  }
  for(const [a,b] of [[2,3],[-1,0],[1.5,2.25]]) {
    const response=await post({a,b});
    assert.equal(response.status,200);
    assert.equal((await response.json()).sum,a+b);
  }
  for(const data of [{a:'x',b:1},{a:1},{a:null,b:2}]) {
    assert.equal((await post(data)).status,400);
  }
  if(process.argv[1]==='integration') {
    const page=fs.readFileSync('index.html','utf8');
    assert.equal(await (await fetch(url)).text(),page);
    const elements={};
    for(const id of ['number1','number2','calculate','result']) {
      assert(page.includes('id="'+id+'"') || page.includes("id='"+id+"'"));
      elements[id]={value:'',textContent:'',get valueAsNumber(){return Number(this.value)},
        addEventListener(event,fn){this[event]=fn}};
    }
    let requests=0;
    const context=require('node:vm').createContext({
      document:{getElementById:id=>elements[id]},
      fetch:async (path,options)=>{
        assert.equal(path,'/api/sum');
        const result=await fetch(url+path,options);
        assert.equal((await result.clone().json()).sum,5.5);
        requests++;
        return result;
      }
    });
    for(const match of page.matchAll(/<script[^>]*>([\s\S]*?)<\/script>/gi))
      require('node:vm').runInContext(match[1],context);
    elements.number1.value='2.5'; elements.number2.value='3';
    await elements.calculate.click();
    for(let i=0;i<50 && !elements.result.textContent.includes('5.5');i++) await wait(20);
    assert.equal(requests,1);
    assert(elements.result.textContent.includes('5.5'));
  }
}
verify().catch(()=>{process.exitCode=1}).finally(()=>server.kill());
"""
