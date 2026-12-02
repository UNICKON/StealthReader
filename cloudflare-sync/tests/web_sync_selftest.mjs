import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import vm from 'node:vm'

// Run the actual client functions with a clock and transport we can interrupt.
const source = readFileSync(new URL('../web/app.js', import.meta.url), 'utf8')
const part = (a, b) => source.slice(source.indexOf(a), source.indexOf(b, source.indexOf(a)))
const storage = new Map(), timers = [], events = {}
let now = 1700000000, state = {}, calls = [], failGet = false, conflict = false, duringPut
const context = vm.createContext({
  console, DEVICE: 'test', ts: () => now, document: { visibilityState: 'visible', body: {dataset: {pane:'reader-pane'}},
    addEventListener: (name, fn) => { events[name] = fn } },
  window: { addEventListener: (name, fn) => { events[name] = fn } },
  Date: class extends Date { static now() { return now * 1000 } },
  localStorage: { getItem: k => storage.get(k), setItem: (k, v) => storage.set(k, v), removeItem: k => storage.delete(k) },
  setInterval: fn => timers.push(fn),
  getJSON: async path => {
    if (failGet) throw Error('offline')
    return state[path] ? { body: structuredClone(state[path]), etag: 'rev' } : null
  },
  req: async (path, opt) => {
    calls.push(path)
    if (duringPut) { const fn = duringPut; duringPut = null; fn() }
    if (conflict) { conflict = false; return { ok: false, status: 412 } }
    state[path] = JSON.parse(opt.body)
    return { ok: true, headers: { get: () => 'rev2' } }
  },
})
vm.runInContext(part('const S =', '/* ── 网络') +
  part('function rowFor(', '/* ── 排版设置') +
  part('const TICK_SEC', 'async function loadStatsLine()') +
  part('function flushProgress()', 'const SYNC =') +
  part('const SYNC =', '/* ── 网页自己传上来的书'), context)
const run = code => vm.runInContext(code, context)

run("S.book={uid:'a',title:'A'}; S.pos=123; S.total=1000; rememberProgress()")
assert.ok(storage.get('sr.pendingprogress.v1').includes('123'))
failGet = true
await assert.rejects(run('pushProgress()'))
assert.equal(calls.length, 0, 'GET failure must not be treated as missing remote state')
assert.ok(run('pendingProgress.a'))
failGet = false; conflict = true
await run('pushProgress()')
assert.equal(state['/v1/state/progress'].books.a.pos, 123)
assert.equal(run('Object.keys(pendingProgress).length'), 0)

run('S.pos=200; rememberProgress()')
duringPut = () => run("S.pos=300; rememberProgress(); S.book={uid:'b',title:'B'}")
await run('pushProgress()')
assert.equal(state['/v1/state/progress'].books.a.pos, 200)
assert.equal(run('pendingProgress.a.pos'), 300, 'in-flight upload cannot erase a newer position')
await run('pushProgress()')
assert.equal(state['/v1/state/progress'].books.a.pos, 300)
assert.equal(state['/v1/state/progress'].books.b, undefined, 'book changes cannot redirect captured progress')

run("statOpen({uid:'a',title:'A'},0); claimTab()")
for (let i = 0; i < 13; i++) { now += 5; timers[0]() }
assert.equal(run('STAT.pending[0].sec'), 65)
assert.ok(storage.get('sr.pendingstats.v1').includes('65'), 'ongoing session is durable before closing the page')
conflict = true
await run('pushStats(false)')
assert.equal(state['/v1/state/stats'].sessions.length, 1)
assert.equal(Object.values(state['/v1/state/stats'].days)[0].sec, 65)
now += 5; timers[0]()
duringPut = () => { now += 5; timers[0]() }
await run('pushStats(false)')
assert.equal(run('STAT.pending[0].sec'), 75, 'new session checkpoint survives an older upload')
await run('pushStats(false)')
assert.equal(state['/v1/state/stats'].sessions.length, 1)
assert.equal(Object.values(state['/v1/state/stats'].days)[0].sec, 75, 'cumulative checkpoints count only their delta')
run('statCommit()')
await run('pushStats(false)')
assert.equal(Object.values(state['/v1/state/stats'].days)[0].sec, 75, 'closing after a checkpoint is idempotent')
assert.equal(run('STAT.pending.length'), 0)
assert.equal(run('S.syncEveryMs'), 300000, 'cloud uploads are batched every five minutes')
const idleCalls = calls.length
await run('syncPending()')
assert.equal(calls.length, idleCalls, 'an idle shelf must not poll or write cloud state')
run("S.book={uid:'a',title:'A'};S.pos=500;rememberProgress()")
failGet = true
await run('syncPending()')
assert.ok(run('SYNC.retryAt') > now * 1000)
failGet = false
await run('syncPending()')
assert.equal(calls.length, idleCalls, 'failed periodic sync backs off instead of hammering the server')
now += 300
await run('syncPending()')
assert.equal(state['/v1/state/progress'].books.a.pos, 500)
let followingProgress
run("S.book={uid:'a',title:'A'};S.pos=600;rememberProgress()")
duringPut = () => {
  run('S.pos=700;rememberProgress()')
  followingProgress = run('pushProgress(true)')
}
await run('pushProgress()')
await followingProgress
assert.equal(state['/v1/state/progress'].books.a.pos, 700, 'back-to-shelf sync waits for an older upload and drains the newest position')
let followingStats
run("STAT.pending=[{k:'a',title:'A',start:ts()-100,end:ts()-35,sec:65,chars:500,gaps:[]}]")
duringPut = () => {
  run('STAT.pending=[{...STAT.pending[0],end:ts()-10,sec:90,chars:700}]')
  followingStats = run('pushStats(false)')
}
await run('pushStats(false)')
await followingStats
assert.equal(state['/v1/state/stats'].sessions.at(-1).sec, 90, 'back-to-shelf sync drains the session created during an older upload')
run("STAT.pending=[{k:'a',title:'A',start:ts()-200,end:ts()-100,sec:100,chars:500,gaps:[]}]")
events.visibilitychange()
await run('pushStats(false)')
assert.equal(run('STAT.uid'), 'a', 'retrying pending statistics on resume must not close the newly opened reading session')
events.pageshow({persisted:true})
await run('pushStats(false)')
assert.equal(run('STAT.uid'), 'a', 'returning from back-forward cache keeps recording the current book')
run('statCommit()')
storage.set('sr.pendingstats.v1', '[{"k":"other-tab"}]')
run('statCommit()')
assert.ok(storage.get('sr.pendingstats.v1').includes('other-tab'), 'an inactive tab cannot erase another saved queue')
run(`{
  const days = {}, books = {}, start = new Date(2026, 11, 1, 23, 59).getTime() / 1000;
  applyStatDelta(days, books, { k:'night', start, end:start+120, sec:120, chars:1200 }, 1);
  if (Object.keys(days).length !== 2 || Object.values(days).some(d => d.sec !== 60)) throw Error('midnight split');
}`)
console.log('Web sync: durable positions, failures, conflicts, in-flight edits, checkpoints and totals passed')
