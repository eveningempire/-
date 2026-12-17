import test from 'node:test'
import assert from 'node:assert/strict'
import { loadSimulationCatalog, requestSimulation } from './simulationApi.mjs'

const jsonResponse = result => async () => new Response(JSON.stringify(result), { headers: { 'Content-Type': 'application/json' } })

test('offline status comes from proxy even when the archive import backend is unavailable', async () => {
  let url
  const result = await loadSimulationCatalog('offline', async target => {
    url = target
    return jsonResponse({ ok: true, proxy: { available: true }, archive: { available: false } })()
  })
  assert.equal(url, '/api/v1/simulation-demo/sample/?mode=offline')
  assert.equal(result.selectedRuntime.available, true)
  const missingProxy = await loadSimulationCatalog('offline', jsonResponse({ ok: true, proxy: { available: false, error: '缺少基线' }, archive: { available: true } }))
  assert.equal(missingProxy.selectedRuntime.available, false)
  assert.equal(missingProxy.selectedRuntime.error, '缺少基线')
})

test('an older backend without proxy status gets an actionable version error', async () => {
  await assert.rejects(loadSimulationCatalog('offline', jsonResponse({ ok: true, archive: { available: true } })), /同时更新前端/)
})

test('HTML error responses explain where to check instead of exposing a JSON parser error', async () => {
  for (const status of [200, 404, 500]) {
    await assert.rejects(requestSimulation('sample/', undefined, async () => new Response('<html>Error</html>', { status })), error => {
      assert.match(error.message, new RegExp(`HTTP ${status}`))
      assert.match(error.message, /server.err.log/)
      return true
    })
  }
})

test('structured API errors retain the task and server explanation', async () => {
  await assert.rejects(requestSimulation('workflows/1/generate/', {}, async () => new Response(JSON.stringify({ ok: false, error: '请先登录', task: { id: '1' } }), { status: 401 })), error => {
    assert.equal(error.message, '请先登录')
    assert.equal(error.task.id, '1')
    return true
  })
})
