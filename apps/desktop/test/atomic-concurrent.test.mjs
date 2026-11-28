import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import {spawn} from 'node:child_process'
import {writeFileAtomic} from '../src/main/services/atomic-write.ts'
test('two processes compare the same revision; only one wins and permissions are private', async () => {
 const dir=fs.mkdtempSync(path.join(os.tmpdir(),'atomic-concurrent-')), file=path.join(dir,'config.json')
 fs.writeFileSync(file,'original')
 const desktop=new URL('../src/main/services/atomic-write.ts',import.meta.url).href
 const run=(module,body)=>new Promise((resolve,reject)=>{
  const p=spawn(process.execPath,['--input-type=module','-e',`import * as m from ${JSON.stringify(module)};try{${body};console.log('ok')}catch(e){console.log(e.code)}`],{stdio:['ignore','pipe','pipe']})
  let out='',err='';p.stdout.on('data',d=>out+=d);p.stderr.on('data',d=>err+=d);p.on('error',reject);p.on('exit',code=>code?reject(new Error(`${code}: ${err}`)):resolve(out.trim()))
 })
 try {
  // 独立插件已删除；两个独立进程竞争当前应用实际使用的同一个 CAS 实现。
  const result=await Promise.all(['writer-a','writer-b'].map(value=>run(desktop,`m.writeFileAtomic(${JSON.stringify(file)},${JSON.stringify(value)},'original')`)))
  assert.equal(result.filter(x=>x==='ok').length,1);assert.equal(result.filter(x=>x==='DEVA_CONCURRENT_WRITE').length,1)
  assert.ok(['writer-a','writer-b'].includes(fs.readFileSync(file,'utf8')))
  if(process.platform!=='win32')assert.equal(fs.statSync(file).mode&0o777,0o600)
  assert.throws(()=>writeFileAtomic(file,'overwrite','original'),{code:'DEVA_CONCURRENT_WRITE'})
 }finally{fs.rmSync(dir,{recursive:true})}
})
