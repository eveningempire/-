const prefix = '/api/v1/simulation-demo/'

export async function requestSimulation(path, body, fetchImpl = globalThis.fetch) {
  const response = await fetchImpl(`${prefix}${path}`, body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  })
  const text = await response.text()
  let result
  try { result = JSON.parse(text) }
  catch {
    throw new Error(`仿真接口返回了网页或无效数据（HTTP ${response.status}）。请确认通过平台启动脚本访问服务、前后端补丁版本一致；若仍失败，请查看 logs/server.err.log。`)
  }
  if (!result || typeof result !== 'object' || Array.isArray(result)) {
    throw new Error('仿真接口数据格式不正确，请确认前后端补丁版本一致')
  }
  if (!response.ok || result.ok === false) {
    const error = new Error(result.error || result.detail || `请求失败（HTTP ${response.status}）`)
    error.task = result.task
    throw error
  }
  return result
}

export async function loadSimulationCatalog(mode, fetchImpl = globalThis.fetch) {
  const result = await requestSimulation(`sample/?mode=${encodeURIComponent(mode)}`, undefined, fetchImpl)
  const runtime = mode === 'offline' ? result.proxy : result.runtime
  if (typeof runtime?.available !== 'boolean') {
    throw new Error('仿真接口缺少运行状态，请同时更新前端和 simulation_demo 后端文件后重启平台')
  }
  return { ...result, selectedRuntime: runtime }
}
