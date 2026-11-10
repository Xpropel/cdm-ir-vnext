import { randomUUID } from 'node:crypto'

export function rpcUrl(origin, method) {
  return `${origin.replace(/\/$/, '')}/api/${method}`
}

export async function hostDescribeOk(origin, signal) {
  try {
    const rpcId = randomUUID()
    const response = await fetch(rpcUrl(origin, 'host.describe'), {
      method: 'POST',
      headers: { 'content-type': 'application/json', accept: 'application/json' },
      signal,
      body: JSON.stringify({
        type: 'client-request',
        rpcId,
        method: 'host.describe',
        payload: {},
      }),
    })
    if (!response.ok) return false
    const text = await response.text()
    let body
    try {
      body = JSON.parse(text)
    } catch {
      return false
    }
    const result = body?.result ?? body
    return Boolean(result && result.ok === true)
  } catch {
    return false
  }
}

export async function dshRpc(origin, method, payload = {}, signal) {
  const rpcId = randomUUID()
  const response = await fetch(rpcUrl(origin, method), {
    method: 'POST',
    headers: { 'content-type': 'application/json', accept: 'application/json' },
    signal,
    body: JSON.stringify({
      type: 'client-request',
      rpcId,
      method,
      payload,
    }),
  })
  const text = await response.text()
  let body
  try {
    body = JSON.parse(text)
  } catch {
    throw new Error(`${method} HTTP ${String(response.status)} non-JSON: ${text.slice(0, 200)}`)
  }
  if (!response.ok) {
    throw new Error(`${method} HTTP ${String(response.status)}: ${text.slice(0, 200)}`)
  }
  const result = body?.result
  if (result && result.ok === false) {
    const error = result.error || {}
    throw new Error(`${method} ${error.code || 'error'}: ${error.message || JSON.stringify(error)}`)
  }
  return result?.value
}

export async function waitForHost(origin, timeoutMs = 90000) {
  const started = Date.now()
  let last = 'not started'
  while (Date.now() - started < timeoutMs) {
    try {
      if (await hostDescribeOk(origin)) {
        return await dshRpc(origin, 'host.describe', {})
      }
      last = 'host.describe not ok'
    } catch (error) {
      last = error instanceof Error ? error.message : String(error)
    }
    await new Promise((resolve) => setTimeout(resolve, 1000))
  }
  throw new Error(`dsh host not healthy at ${origin}: ${last}`)
}
