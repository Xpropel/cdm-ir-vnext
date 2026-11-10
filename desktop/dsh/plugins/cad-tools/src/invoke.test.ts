import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import {
  isToolEnvelope,
  renderEnvelope,
  wrapTransportError,
} from './invoke.ts'

describe('cad-tools envelope contract', () => {
  it('does not throw on capability is_error; wraps an envelope', () => {
    const envelope = wrapTransportError(
      'extract.column_extractor',
      'not_enabled',
      'capability is not enabled: extract.column_extractor',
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
})
