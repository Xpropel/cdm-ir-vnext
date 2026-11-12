import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import { createIdRewriter, planWireNames } from './catalog.ts'
import {
  capabilitiesUrl,
  fetchCapabilityRows,
  isToolEnvelope,
  renderEnvelope,
  toolTimeoutMs,
  wrapTransportError,
} from './invoke.ts'

function catalogResponse(ids: string[]): Response {
  return new Response(JSON.stringify({ ok: true, result: ids.map((id) => ({ capability_id: id })) }), { status: 200 })
}

describe('cad-tools envelope contract', () => {
  it('does not throw on capability is_error; wraps an envelope', () => {
    const envelope = wrapTransportError(
      'extract.structure_schedule_row_extractor',
      'not_enabled',
      'capability is not enabled: extract.structure_schedule_row_extractor',
    )
    assert.equal(envelope.ok, false)
    assert.equal(envelope.status, 'error')
    assert.equal(envelope.error?.code, 'not_enabled')
    assert.ok(envelope.error?.recovery_hint)
    assert.equal(isToolEnvelope(envelope), true)
  })

  it('renders summary then recovery then slim JSON', () => {
    const text = renderEnvelope(wrapTransportError('ui.show_sheet', 'precondition_missing', '画布未连接'))
    const lines = text.split('\n')
    assert.ok(lines[0].includes('ui.show_sheet'))
    assert.ok(lines[1].length > 0)
    assert.ok(text.includes('"status": "error"'))
    assert.equal(text.includes('"page"'), false)
  })

  it('renders registered ids as wire names', () => {
    const rewrite = createIdRewriter(planWireNames(['ui.show_sheet', 'extract.sheet_census']).wireNames)
    const shown = renderEnvelope(wrapTransportError('ui.show_sheet', 'precondition_missing', '画布未连接'), rewrite)
    assert.ok(shown.startsWith('ui_show_sheet 失败'))
    assert.ok(shown.includes('"capability_id": "ui_show_sheet"'))
    assert.equal(shown.includes('ui.show_sheet'), false)
    const stub = renderEnvelope(wrapTransportError('extract.structure_schedule_row_extractor', 'not_enabled', 'stub'), rewrite)
    assert.ok(stub.includes('extract_sheet_census'))
    assert.equal(stub.includes('extract.sheet_census'), false)
    assert.equal(renderEnvelope({ tool: 'ui.show_sheet' }, rewrite), '{\n  "tool": "ui_show_sheet"\n}')
  })
})

describe('capabilities fetch', () => {
  it('omits project_id when it is not known', () => {
    assert.equal(capabilitiesUrl('http://127.0.0.1:8765/'), 'http://127.0.0.1:8765/api/v1/capabilities')
    assert.equal(
      capabilitiesUrl('http://127.0.0.1:8765', 'p 1'),
      'http://127.0.0.1:8765/api/v1/capabilities?project_id=p%201',
    )
  })

  it('retries once after a network error or 5xx', async () => {
    const urls: string[] = []
    const flaky = (async (url: string) => {
      urls.push(url)
      if (urls.length === 1) throw new TypeError('fetch failed')
      return catalogResponse(['plan.read'])
    }) as typeof fetch
    const rows = await fetchCapabilityRows('http://bridge', '', { fetchImpl: flaky, retryDelayMs: 0 })
    assert.deepEqual(rows.map((row) => row.capability_id), ['plan.read'])
    assert.deepEqual(urls, ['http://bridge/api/v1/capabilities', 'http://bridge/api/v1/capabilities'])

    let calls = 0
    const busy = (async () => {
      calls += 1
      return calls === 1 ? new Response('busy', { status: 503 }) : catalogResponse(['ui.show_sheet'])
    }) as typeof fetch
    const second = await fetchCapabilityRows('http://bridge', 'p1', { fetchImpl: busy, retryDelayMs: 0 })
    assert.deepEqual(second.map((row) => row.capability_id), ['ui.show_sheet'])
    assert.equal(calls, 2)
  })

  it('does not retry a 4xx', async () => {
    let calls = 0
    const missing = (async () => {
      calls += 1
      return new Response('nope', { status: 404 })
    }) as typeof fetch
    await assert.rejects(
      fetchCapabilityRows('http://bridge', '', { fetchImpl: missing, retryDelayMs: 0 }),
      /^Error: capabilities HTTP 404$/,
    )
    assert.equal(calls, 1)
  })

  it('times out a hung bridge and gives up after the retry', async () => {
    let calls = 0
    const hung = ((_url: string, init?: RequestInit) => {
      calls += 1
      return new Promise<Response>((_resolve, reject) => {
        init?.signal?.addEventListener('abort', () => reject(init.signal?.reason), { once: true })
      })
    }) as typeof fetch
    const keepAlive = setInterval(() => {}, 1000)
    try {
      await assert.rejects(
        fetchCapabilityRows('http://bridge', '', { fetchImpl: hung, timeoutMs: 20, retryDelayMs: 0 }),
        /capabilities fetch timed out after 20 ms \(2 attempts\)/,
      )
    } finally {
      clearInterval(keepAlive)
    }
    assert.equal(calls, 2)
  })

  it('stops when the caller aborts', async () => {
    const controller = new AbortController()
    let calls = 0
    const aborted = (async () => {
      calls += 1
      controller.abort()
      throw new DOMException('aborted', 'AbortError')
    }) as typeof fetch
    await assert.rejects(
      fetchCapabilityRows('http://bridge', '', { fetchImpl: aborted, signal: controller.signal, retryDelayMs: 0 }),
      { name: 'AbortError' },
    )
    assert.equal(calls, 1)
  })
})

describe('cad-tools tool timeouts', () => {
  it('gives catalog tools at least 30 s and leaves the other budgets alone', () => {
    assert.equal(toolTimeoutMs('ui.catalog.sheets', 10), 30_000)
    assert.equal(toolTimeoutMs('ui.catalog.regions', 10), 30_000)
    assert.equal(toolTimeoutMs('ui.catalog.documents', 30), 30_000)
    assert.equal(toolTimeoutMs('ui.reveal_findings', 10), 10_000)
    assert.equal(toolTimeoutMs('ui.show_sheet', 5), 5_000)
    assert.equal(toolTimeoutMs('extract.slab_extractor', 30), 30_000)
  })

  it('keeps a catalog budget above the floor and never goes below 1 s', () => {
    assert.equal(toolTimeoutMs('ui.catalog.documents', 45), 45_000)
    assert.equal(toolTimeoutMs('plan.read', 0.2), 1000)
  })
})
